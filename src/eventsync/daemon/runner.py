"""The ``eventsync run`` process: wires signals, locks and the scheduler together."""

from __future__ import annotations

import logging
import signal
import sqlite3
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from types import FrameType
from typing import TypeVar

from eventsync.app import build_service
from eventsync.config import AppConfig, AppPaths, SourceConfig
from eventsync.daemon.lock import FileLock, LockBusyError
from eventsync.daemon.runtime import (
    ControlFile,
    JobStatus,
    StatusFile,
    StatusPublisher,
)
from eventsync.daemon.scheduler import CycleResult, Job, Scheduler, initial_due
from eventsync.domain.errors import ConfigError, EventSyncError
from eventsync.domain.ports import Clock
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support.http import HttpClient
from eventsync.support.notify import Notifier, NullNotifier
from eventsync.sync.service import PARTIAL, STOPPED_ON_REQUEST

logger = logging.getLogger(__name__)

STARTUP_RETRY_SECONDS = 60.0
_STARTUP_ERRORS = (ConfigError, OSError, sqlite3.Error, RuntimeError)
T = TypeVar("T")


def wait_until_ready(
    load: Callable[[], T],
    notifier: Notifier,
    stop: threading.Event,
    *,
    retry_seconds: float = STARTUP_RETRY_SECONDS,
    publisher: StatusPublisher | None = None,
) -> T | None:
    """Return what ``load`` produces, waiting for the user to fix any problem. None if stopped.

    Exiting instead would make launchd restart the process and repeat the notification
    every minute until the problem is fixed.
    """
    notified = False
    while not stop.is_set():
        try:
            result = load()
        except _STARTUP_ERRORS as exc:
            if publisher is not None:
                publisher.set_config_error(str(exc))
            if not notified:
                logger.error("cannot_start error=%r", str(exc))
                notifier.notify("eventsync cannot start", str(exc))
                notified = True
        else:
            if publisher is not None:
                publisher.set_config_error(None)
            return result
        stop.wait(retry_seconds)
    return None


class ConfigWatch:
    """Notice when the config file changes, and act only on a change that is valid.

    A bad edit leaves the current settings running. It is reported once, rather than on
    every tick, until the file changes again.
    """

    def __init__(
        self,
        path: Path,
        load: Callable[[], AppConfig],
        notifier: Notifier,
        publisher: StatusPublisher,
    ) -> None:
        self._path = path
        self._load = load
        self._notifier = notifier
        self._publisher = publisher
        self._seen = self._signature()

    def _signature(self) -> tuple[int, int] | None:
        try:
            info = self._path.stat()
        except OSError:
            return None
        return info.st_mtime_ns, info.st_size

    def valid_change(self) -> bool:
        current = self._signature()
        if current == self._seen:
            return False
        self._seen = current
        try:
            self._load()
        except _STARTUP_ERRORS as exc:
            logger.error("config_rejected error=%r", str(exc))
            self._publisher.set_config_error(str(exc))
            self._notifier.notify("eventsync kept its previous settings", str(exc))
            return False
        logger.info("config_changed")
        self._publisher.set_config_error(None)
        return True


def run_daemon(
    load: Callable[[], AppConfig], paths: AppPaths, clock: Clock, notifier: Notifier
) -> None:
    """Run until SIGTERM or SIGINT, applying config changes as they appear.

    Raises:
        LockBusyError: another daemon is already running.
    """
    stop = threading.Event()

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        logger.info("signal_received signum=%d", signum)
        # On another thread: a handler interrupts the main thread, which may hold the
        # Event's internal lock, and that lock is not reentrant.
        threading.Thread(target=stop.set, daemon=True).start()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    def open_everything() -> tuple[AppConfig, SqliteStateStore]:
        return load(), SqliteStateStore(paths.state_db)

    with FileLock(paths.daemon_lock):
        publisher = StatusPublisher(StatusFile(paths.status_file), clock)
        publisher.publish()
        try:
            while not stop.is_set():
                # Taken before loading, so that an edit made during the load is still noticed.
                watch = ConfigWatch(paths.config_file, load, notifier, publisher)
                ready = wait_until_ready(open_everything, notifier, stop, publisher=publisher)
                if ready is None:
                    return
                _run_until_reload(ready, watch, paths, clock, notifier, stop, publisher)
        finally:
            publisher.clear()


def _run_until_reload(
    ready: tuple[AppConfig, SqliteStateStore],
    watch: ConfigWatch,
    paths: AppPaths,
    clock: Clock,
    notifier: Notifier,
    stop: threading.Event,
    publisher: StatusPublisher,
) -> None:
    config, store = ready
    logging.getLogger().setLevel(config.logging.level)
    control = ControlFile(paths.control_file)
    http = HttpClient(clock)
    try:
        jobs = [
            _build_job(config, source, paths, store, http, clock, stop, control, publisher)
            for source in config.enabled_sources
        ]
        Scheduler(
            jobs,
            clock,
            notifier if config.notifications.on_failure else NullNotifier(),
            stop,
            is_paused=lambda: control.read().is_paused(clock.now()),
            should_exit=watch.valid_change,
            on_change=lambda current: _publish_jobs(publisher, current),
        ).run_forever()
    finally:
        http.close()
        store.close()


def _publish_jobs(publisher: StatusPublisher, jobs: Sequence[Job]) -> None:
    publisher.set_jobs(
        [
            JobStatus(
                source_id=job.source_id,
                next_due=job.next_due,
                consecutive_failures=job.consecutive_failures,
                last_error=job.last_error,
            )
            for job in jobs
        ]
    )


def _build_job(
    config: AppConfig,
    source: SourceConfig,
    paths: AppPaths,
    store: SqliteStateStore,
    http: HttpClient,
    clock: Clock,
    stop: threading.Event,
    control: ControlFile,
    publisher: StatusPublisher,
) -> Job:
    def run_cycle() -> tuple[CycleResult, str | None]:
        started = clock.now()

        def should_stop() -> bool:
            if stop.is_set():
                return True
            requested = control.read()
            return requested.is_paused(clock.now()) or (
                requested.stop_requested_at is not None and requested.stop_requested_at >= started
            )

        http.should_cancel = should_stop
        try:
            with FileLock(paths.sync_lock):
                publisher.begin(source.id)
                try:
                    # Rebuilt each cycle so a re-authorization takes effect with no restart.
                    service = build_service(
                        config, source, paths, store, http, clock,
                        should_stop=should_stop, on_progress=publisher.progress,
                    )  # fmt: skip
                    report = service.run()
                finally:
                    publisher.end()
        except LockBusyError:
            return CycleResult.BUSY, None
        except EventSyncError as exc:
            return CycleResult.FAILED, f"{type(exc).__name__}: {exc}"
        if report.detail == STOPPED_ON_REQUEST and control.read().is_paused(clock.now()):
            return CycleResult.INTERRUPTED, report.detail
        result = CycleResult.PARTIAL if report.outcome == PARTIAL else CycleResult.OK
        return result, report.detail

    return Job(
        source_id=source.id,
        interval=source.interval,
        run=run_cycle,
        next_due=initial_due(store.last_success(source.id), source.interval),
        last_success=lambda: store.last_success(source.id),
    )
