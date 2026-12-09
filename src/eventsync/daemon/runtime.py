"""Files shared between the app and the background agent. See ADR 0007.

Each file has one writer and is replaced atomically. A missing or corrupt file means "no
information" and is never an error: either process may be absent or an older version.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from eventsync.domain.ports import Clock
from eventsync.support.files import write_atomically
from eventsync.sync.service import SyncProgress

logger = logging.getLogger(__name__)

_PROGRESS_INTERVAL = timedelta(seconds=1)


class Control(BaseModel):
    """What the app has asked the agent to do."""

    model_config = ConfigDict(frozen=True)

    paused_until: datetime | None = None
    paused_indefinitely: bool = False
    stop_requested_at: datetime | None = None

    def is_paused(self, now: datetime) -> bool:
        return self.paused_indefinitely or (
            self.paused_until is not None and now < self.paused_until
        )


class ControlFile:
    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> Control:
        try:
            return Control.model_validate_json(self._path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValidationError):
            return Control()

    def _write(self, control: Control) -> None:
        write_atomically(self._path, control.model_dump_json())

    def pause(self, until: datetime | None) -> None:
        """Pause until a time, or until resumed if ``until`` is None."""
        self._write(
            self.read().model_copy(
                update={"paused_until": until, "paused_indefinitely": until is None}
            )
        )

    def resume(self) -> None:
        self._write(
            self.read().model_copy(update={"paused_until": None, "paused_indefinitely": False})
        )

    def request_stop(self, now: datetime) -> None:
        """Ask the agent to end the sync it is running. Later syncs are unaffected."""
        self._write(self.read().model_copy(update={"stop_requested_at": now}))


class JobStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    source_id: str
    next_due: datetime | None = None
    consecutive_failures: int = 0
    last_error: str | None = None


class ActiveSync(BaseModel):
    """The sync the agent is running at this moment."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    started_at: datetime
    phase: str = "reading"
    done: int = 0
    total: int = 0
    title: str | None = None


class AgentStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    pid: int
    started_at: datetime
    updated_at: datetime
    jobs: tuple[JobStatus, ...] = ()
    active: ActiveSync | None = None
    config_error: str | None = None


def process_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # It exists, and belongs to someone else.
    except OverflowError:
        return False
    return True


class StatusFile:
    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> AgentStatus | None:
        try:
            return AgentStatus.model_validate_json(self._path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValidationError):
            return None

    def read_live(self) -> AgentStatus | None:
        """Return the status, unless the process that wrote it has gone."""
        status = self.read()
        return status if status is not None and process_is_alive(status.pid) else None

    def write(self, status: AgentStatus) -> None:
        write_atomically(self._path, status.model_dump_json())

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)


class StatusPublisher:
    """The agent's side of ``StatusFile``. A failure to publish never affects syncing."""

    def __init__(self, status_file: StatusFile, clock: Clock, pid: int | None = None) -> None:
        self._file = status_file
        self._clock = clock
        self._pid = os.getpid() if pid is None else pid
        self._started_at = clock.now()
        self._jobs: tuple[JobStatus, ...] = ()
        self._active: ActiveSync | None = None
        self._config_error: str | None = None
        self._last_progress: datetime | None = None

    def set_jobs(self, jobs: Sequence[JobStatus]) -> None:
        jobs = tuple(jobs)
        if jobs != self._jobs:
            self._jobs = jobs
            self._publish()

    def set_config_error(self, message: str | None) -> None:
        if message != self._config_error:
            self._config_error = message
            self._publish()

    def begin(self, source_id: str) -> None:
        self._active = ActiveSync(source_id=source_id, started_at=self._clock.now())
        self._last_progress = None
        self._publish()

    def progress(self, progress: SyncProgress) -> None:
        if self._active is None:
            return
        now = self._clock.now()
        changed_phase = progress.phase != self._active.phase
        self._active = self._active.model_copy(
            update={
                "phase": str(progress.phase),
                "done": progress.done,
                "total": progress.total,
                "title": progress.title,
            }
        )
        # A status write per calendar write would be wasted effort, as nobody may be looking.
        if (
            changed_phase
            or self._last_progress is None
            or now - self._last_progress >= _PROGRESS_INTERVAL
        ):
            self._last_progress = now
            self._publish()

    def end(self) -> None:
        self._active = None
        self._publish()

    def publish(self) -> None:
        self._publish()

    def clear(self) -> None:
        try:
            self._file.clear()
        except OSError as exc:
            logger.warning("status_clear_failed error=%r", str(exc))

    def _publish(self) -> None:
        try:
            self._file.write(
                AgentStatus(
                    pid=self._pid,
                    started_at=self._started_at,
                    updated_at=self._clock.now(),
                    jobs=self._jobs,
                    active=self._active,
                    config_error=self._config_error,
                )
            )
        except OSError as exc:
            logger.warning("status_publish_failed error=%r", str(exc))
