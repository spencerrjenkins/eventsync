"""Everything the interface can ask for or do, as ordinary blocking calls.

The interface decides which thread to call these on. Long operations take ``on_progress``
and ``should_stop``. Reads never raise for a bad config or database: they report it, because
the interface has to keep working in order to help fix it.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from eventsync.app import build_service
from eventsync.config import AppConfig, AppPaths, SourceConfig, load_config
from eventsync.control.diagnostics import Check, run_checks
from eventsync.control.filter_preview import FilterPreview, evaluate
from eventsync.control.problems import FixAction, Problem, Severity
from eventsync.control.settings import LoadedConfig, SettingsEditor
from eventsync.control.setup import SetupState
from eventsync.control.status import Inputs, Overview, assess
from eventsync.daemon.launchd import LaunchdService
from eventsync.daemon.lock import FileLock, LockBusyError
from eventsync.daemon.runtime import ActiveSync, ControlFile, StatusFile
from eventsync.domain.errors import AuthError, ConfigError, EventSyncError
from eventsync.domain.models import RecordState, SourceSnapshot
from eventsync.domain.ports import Clock, EventRow, RunRow, SourceStatus
from eventsync.sinks.google.auth import (
    SCOPE_APP_CALENDARS,
    TokenState,
    check_client_secrets,
    inspect_token,
    install_client_secrets,
    obtain_credentials,
    save_credentials,
)
from eventsync.sources.registry import available_types, load_plugin
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support.clock import SystemClock
from eventsync.support.http import HttpClient
from eventsync.support.logging import configure_logging
from eventsync.sync.planner import Plan
from eventsync.sync.service import SyncProgress, SyncReport

logger = logging.getLogger(__name__)

GOOGLE_CALENDAR_URL = "https://calendar.google.com/calendar/u/0/r"
GOOGLE_PERMISSIONS_URL = "https://myaccount.google.com/connections"
_CONSENT_TIMEOUT_SECONDS = 300
_LOG_TAIL_BYTES = 128_000
_POLL_SECONDS = 0.1

ProgressCallback = Callable[[SyncProgress], None]
StopCheck = Callable[[], bool]


class BusyError(EventSyncError):
    """Another sync is running."""


class CancelledError(EventSyncError):
    """The person cancelled."""


@dataclass(frozen=True, slots=True)
class SiteType:
    name: str
    title: str
    options_schema: dict[str, Any]


class Console:
    def __init__(
        self,
        paths: AppPaths,
        *,
        clock: Clock | None = None,
        launchd: LaunchdService | None = None,
        http_factory: Callable[[Clock], HttpClient] = HttpClient,
        obtain: Callable[..., Any] = obtain_credentials,
    ) -> None:
        self.paths = paths
        self.clock: Clock = clock or SystemClock()
        self.launchd = launchd or LaunchdService()
        self.settings = SettingsEditor(paths.config_file)
        self._control = ControlFile(paths.control_file)
        self._status = StatusFile(paths.status_file)
        self._http_factory = http_factory
        self._obtain = obtain
        self._local_active: ActiveSync | None = None

    # Reading.

    def overview(self) -> Overview:
        """Assess everything. Never raises for a problem the person could fix."""
        config, config_error = self._try_config()
        statuses: dict[str, SourceStatus] = {}
        state_error: str | None = None
        if config is not None and config.sources:
            try:
                with self._store() as store:
                    statuses = {s.id: store.status(s.id) for s in config.sources}
            except (sqlite3.Error, OSError, RuntimeError) as exc:
                state_error = str(exc)
        return assess(
            Inputs(
                now=self.clock.now(),
                config=config,
                config_error=config_error,
                has_config_file=self.settings.exists,
                has_backup=self.settings.backup_path.is_file(),
                agent_installed=self.launchd.is_installed,
                agent=self._status.read_live(),
                control=self._control.read(),
                source_status=statuses,
                google_problem=self._google_problem(config),
                state_error=state_error,
                local_active=self._local_active,
            )
        )

    def _try_config(self) -> tuple[AppConfig | None, str | None]:
        if not self.settings.exists:
            return None, None
        try:
            return self.settings.load().config, None
        except ConfigError as exc:
            return None, str(exc)

    def _google_problem(self, config: AppConfig | None) -> Problem | None:
        if config is None or not config.enabled_sources:
            return None
        state = inspect_token(self.paths.token_file, config.required_scopes())
        if state is TokenState.PRESENT:
            return None
        if state is TokenState.MISSING and not config.google.client_secrets_file.is_file():
            return Problem(
                Severity.ERROR,
                "Google Calendar isn't connected yet",
                "Google asks you to create your own credentials first. The Setup Assistant "
                "walks you through it.",
                FixAction.OPEN_ASSISTANT,
            )
        explanation = {
            TokenState.MISSING: "Sign in with Google to let eventsync add events.",
            TokenState.UNREADABLE: "The saved sign-in can't be read. Sign in with Google again.",
            TokenState.INSUFFICIENT: (
                "Your settings now need more access than you granted before. Sign in with "
                "Google again to approve it."
            ),
        }[state]
        return Problem(
            Severity.ERROR,
            "Google Calendar isn't connected"
            if state is TokenState.MISSING
            else "Google needs you to sign in again",
            explanation,
            FixAction.RECONNECT_GOOGLE,
        )

    def setup_state(self) -> SetupState:
        config, _ = self._try_config()
        if config is None:
            return SetupState(
                has_config=False,
                has_credentials=False,
                token=TokenState.MISSING,
                has_synced=False,
                agent_installed=self.launchd.is_installed,
            )
        has_synced = False
        try:
            with self._store() as store:
                # Trying a few events counts: it stops at its limit, so it is not a "success".
                has_synced = any(
                    store.status(s.id).counts.get(RecordState.SYNCED.value, 0) > 0
                    or store.last_success(s.id)
                    for s in config.sources
                )
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            logger.warning("setup_state_store_error error=%r", str(exc))
        return SetupState(
            has_config=True,
            has_credentials=check_client_secrets(config.google.client_secrets_file) is None,
            token=inspect_token(
                self.paths.token_file, config.required_scopes() or [SCOPE_APP_CALENDARS]
            ),
            has_synced=has_synced,
            agent_installed=self.launchd.is_installed,
        )

    def load_settings(self) -> LoadedConfig:
        return self.settings.load()

    def client_secrets_path(self) -> Path:
        """Where the credentials file belongs, whether or not there is a valid config yet."""
        config, _ = self._try_config()
        if config is not None:
            return config.google.client_secrets_file
        return self.paths.config_file.parent / "client_secret.json"

    def runs(self, source_id: str | None = None, limit: int = 200) -> list[RunRow]:
        with self._store() as store:
            return store.recent_runs(source_id, limit)

    def events(self, source_id: str | None = None) -> list[EventRow]:
        with self._store() as store:
            return store.event_rows(source_id)

    def log_tail(self) -> str:
        """The end of the log, starting at a whole line. Empty if there is no log yet."""
        try:
            with self.paths.log_file.open("rb") as handle:
                size = handle.seek(0, 2)
                handle.seek(max(0, size - _LOG_TAIL_BYTES))
                data = handle.read()
        except OSError:
            return ""
        if size > _LOG_TAIL_BYTES:
            data = data.partition(b"\n")[2]
        return data.decode("utf-8", errors="replace")

    def site_types(self) -> list[SiteType]:
        types: list[SiteType] = []
        for name in available_types():
            try:
                plugin = load_plugin(name)
            except (ConfigError, ImportError) as exc:
                logger.warning("plugin_unavailable type=%s error=%r", name, str(exc))
                continue
            types.append(
                SiteType(
                    name, plugin.display_name or name, plugin.options_model.model_json_schema()
                )
            )
        return types

    def validate_site_options(self, source: SourceConfig) -> str | None:
        """Explain what is wrong with a site's type-specific options, or return None."""
        try:
            plugin = load_plugin(source.type)
        except ConfigError as exc:
            return str(exc)
        try:
            plugin.options_model.model_validate(source.options)
        except ValueError as exc:
            errors = getattr(exc, "errors", None)
            return str(errors()[0]["msg"]) if errors else str(exc)
        return None

    # Running a sync.

    def preview(
        self,
        source_id: str,
        *,
        on_progress: ProgressCallback = lambda _progress: None,
        should_stop: StopCheck = lambda: False,
    ) -> SyncReport:
        """Work out what a sync would do. Writes nothing, and needs no Google sign-in."""
        config = self.settings.load().config
        source = _find(config, source_id)
        with self._store() as store, self._http() as http:
            http.should_cancel = should_stop
            service = build_service(
                config, source, self.paths, store, http, self.clock,
                should_stop=should_stop, on_progress=on_progress,
            )  # fmt: skip
            return service.preview()

    def sync(
        self,
        source_id: str,
        *,
        limit: int | None = None,
        on_progress: ProgressCallback = lambda _progress: None,
        should_stop: StopCheck = lambda: False,
        on_plan: Callable[[Plan], None] = lambda _plan: None,
    ) -> SyncReport:
        """Run one sync now.

        ``on_plan`` sees the plan before anything is written. To decline it, make
        ``should_stop`` return True before returning.

        Raises:
            BusyError: another sync is running, probably the background agent's.
            EventSyncError: the sync failed. It has been recorded in the history.
        """
        loaded = self.settings.load()
        source = _find(loaded.config, source_id)
        if not source.enabled:
            raise ConfigError(f"{source.calendar_name or source.id} is turned off")
        logging.getLogger().setLevel(loaded.config.logging.level)
        try:
            with FileLock(self.paths.sync_lock), self._store() as store, self._http() as http:
                http.should_cancel = should_stop
                self._local_active = ActiveSync(source_id=source_id, started_at=self.clock.now())

                def progress(update: SyncProgress) -> None:
                    assert self._local_active is not None  # noqa: S101 - set just above.
                    self._local_active = self._local_active.model_copy(
                        update={
                            "phase": str(update.phase),
                            "done": update.done,
                            "total": update.total,
                            "title": update.title,
                        }
                    )
                    on_progress(update)

                try:
                    service = build_service(
                        loaded.config, source, self.paths, store, http, self.clock,
                        should_stop=should_stop, on_progress=progress, on_plan=on_plan,
                    )  # fmt: skip
                    return service.run(limit=limit)
                finally:
                    self._local_active = None
        except LockBusyError as exc:
            raise BusyError("another sync is running") from exc

    def agent_sync_active(self) -> bool:
        status = self._status.read_live()
        return status is not None and status.active is not None

    def stop_agent_sync(self) -> None:
        self._control.request_stop(self.clock.now())

    def records_for_preview(self, source_id: str) -> dict[str, Any]:
        with self._store() as store:
            return store.records(source_id)

    def filter_preview(
        self, snapshot: SourceSnapshot, source: SourceConfig, records: dict[str, Any]
    ) -> FilterPreview:
        return evaluate(snapshot, records, source.filter, source, self.clock.now())

    # Background agent.

    def pause(self, until: datetime | None) -> None:
        self._control.pause(until)

    def resume(self) -> None:
        self._control.resume()

    def start_agent(self) -> None:
        """Install and start the agent. Raises ConfigError or RuntimeError if it cannot."""
        self.settings.load()  # Refuse to install something that cannot start.
        self.launchd.install(self.paths.config_file.resolve(), self.paths.log_file.parent)

    def stop_agent(self) -> None:
        self.launchd.uninstall()
        self._status.clear()

    def agent_is_running(self) -> bool:
        return self.launchd.is_running()

    def set_open_at_login(self, enabled: bool, command: list[str] | None = None) -> None:
        self.launchd.set_login_item(command if enabled else None)

    def open_at_login(self) -> bool:
        return self.launchd.login_item_enabled

    # Google.

    def credentials_problem(self) -> str | None:
        """Why the installed credentials file can't be used, or None if it can."""
        path = self.client_secrets_path()
        if not path.is_file():
            return "No credentials file yet."
        return check_client_secrets(path)

    def install_credentials(self, path: Path) -> None:
        """Copy a credentials file into place. Raises ConfigError if it is unusable."""
        install_client_secrets(path, self.client_secrets_path())

    def has_google_token(self) -> bool:
        return self.paths.token_file.is_file()

    def connect_google(self, *, should_stop: StopCheck = lambda: False) -> None:
        """Run the browser sign-in and save the result.

        The sign-in can only be abandoned, not interrupted, so it runs on a thread of its own.
        If cancelled, whatever it later returns is discarded.

        Raises:
            CancelledError: the person cancelled.
            AuthError: the sign-in failed or timed out.
            ConfigError: the credentials file is missing.
        """
        config = self.settings.load().config
        scopes = config.required_scopes() or [SCOPE_APP_CALENDARS]
        outcome: dict[str, Any] = {}

        def sign_in() -> None:
            try:
                outcome["credentials"] = self._obtain(
                    config.google.client_secrets_file,
                    scopes,
                    timeout_seconds=_CONSENT_TIMEOUT_SECONDS,
                )
            except ConfigError as exc:
                outcome["error"] = exc
            except Exception as exc:
                # oauthlib raises many types, and an AttributeError on timeout.
                logger.warning("consent_failed error=%r", str(exc))
                outcome["error"] = AuthError(
                    "Sign-in didn't finish. Try again, and approve the request in your browser."
                )

        thread = threading.Thread(target=sign_in, name="google-sign-in", daemon=True)
        thread.start()
        while thread.is_alive():
            if should_stop():
                raise CancelledError("sign-in cancelled")
            thread.join(_POLL_SECONDS)
        if "error" in outcome:
            raise outcome["error"]
        if should_stop():
            raise CancelledError("sign-in cancelled")
        save_credentials(outcome["credentials"], self.paths.token_file)

    def disconnect_google(self) -> None:
        """Forget the saved sign-in on this Mac. Access on Google's side is revoked separately."""
        self.paths.token_file.unlink(missing_ok=True)

    # Maintenance.

    def checks(self) -> Iterator[Check]:
        with self._http() as http:
            yield from run_checks(
                lambda: load_config(self.paths.config_file),
                self.paths,
                http,
                self.clock,
                agent_running=self.launchd.is_running,
            )

    def retry_event(self, source_id: str, key: str) -> bool:
        with self._store() as store:
            return store.retry_event(source_id, key)

    def allow_back(self, source_id: str, key: str) -> bool:
        with self._store() as store:
            return store.allow_back(source_id, key)

    def save_site(self, source: SourceConfig, *, stamp: str) -> LoadedConfig:
        """Save a site's settings.

        Raises:
            ConfigConflictError: the file changed since ``stamp`` was read.
            ConfigError: the result would be invalid.
        """
        before = {s.id: s for s in self.settings.load().config.sources}.get(source.id)
        loaded = self.settings.save_source(source, stamp=stamp)
        if before is not None and before.calendar_id and not source.calendar_id:
            # The remembered calendar is the one just left. Make a new one, as asked.
            try:
                with self._store() as store:
                    store.forget_calendar(source.id)
            except (sqlite3.Error, OSError, RuntimeError) as exc:
                logger.warning("calendar_not_forgotten error=%r", str(exc))
        return loaded

    def forget_source(self, source_id: str) -> None:
        """Forget what has been done for a site. Calendar entries are left alone.

        Raises:
            BusyError: a sync is running.
        """
        try:
            with FileLock(self.paths.sync_lock), self._store() as store:
                store.reset(source_id)
        except LockBusyError as exc:
            raise BusyError("a sync is running") from exc

    def configure_app_logging(self) -> None:
        level = "INFO"
        config, _ = self._try_config()
        if config is not None:
            level = config.logging.level
        configure_logging(level, self.paths.log_file, to_stderr=sys.stderr.isatty())

    # Plumbing.

    @contextmanager
    def _store(self) -> Iterator[SqliteStateStore]:
        store = SqliteStateStore(self.paths.state_db)
        try:
            yield store
        finally:
            store.close()

    @contextmanager
    def _http(self) -> Iterator[HttpClient]:
        http = self._http_factory(self.clock)
        try:
            yield http
        finally:
            http.close()


def _find(config: AppConfig, source_id: str) -> SourceConfig:
    for source in config.sources:
        if source.id == source_id:
            return source
    raise ConfigError(f"no site named {source_id!r}")
