"""The app's live state: one place that polls, runs syncs, and tells the windows."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from eventsync.control.console import BusyError, CancelledError, Console
from eventsync.control.format import plural, write_estimate
from eventsync.control.preferences import Preferences, PreferencesFile
from eventsync.control.status import Level, Overview
from eventsync.domain.errors import EventSyncError
from eventsync.gui.tasks import Task
from eventsync.sync.planner import Plan
from eventsync.sync.service import SyncProgress, SyncReport

logger = logging.getLogger(__name__)

FOREGROUND_POLL_MS = 2_000
BACKGROUND_POLL_MS = 30_000
# More new entries than this could fill someone's calendar, so a run asks first.
CONFIRM_ABOVE = 50
TRY_A_FEW_LIMIT = 5


class RunKind(Enum):
    SYNC = "sync"
    PREVIEW = "preview"


@dataclass(frozen=True, slots=True)
class RunState:
    """A sync or preview started from this app."""

    kind: RunKind
    source_id: str
    limit: int | None = None
    progress: SyncProgress | None = None
    stopping: bool = False


@dataclass(frozen=True, slots=True)
class RunResult:
    kind: RunKind
    source_id: str
    limit: int | None = None
    report: SyncReport | None = None
    error: str | None = None
    declined: bool = False
    busy: bool = False
    details: dict[str, Any] = field(default_factory=dict)


class AppController(QObject):
    overview_changed = Signal(object)  # Overview
    run_changed = Signal(object)  # RunState | None
    run_finished = Signal(object)  # RunResult
    data_changed = Signal()  # Stored events or history may differ now.
    settings_changed = Signal()
    approval_needed = Signal(object)  # Plan, source id: see ``approver``.

    def __init__(self, console: Console, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.console = console
        self._preferences_file = PreferencesFile(console.paths.preferences_file)
        self.preferences = self._preferences_file.load()
        try:
            self.overview: Overview = console.overview()
        except Exception as exc:
            # Whatever happened, the window must open: it is where this gets diagnosed.
            logger.exception("first_overview_failed")
            self.overview = Overview(Level.ATTENTION, "eventsync can't read its status", str(exc))
        self.run_state: RunState | None = None
        self._run_task: Task | None = None
        self._last_active = self.overview.active is not None
        self._queue: list[str] = []
        # Answers "go ahead with this many changes?". Windows replace it with a real dialog.
        self.approver: Any = lambda _source_id, _plan: True
        self._timer = QTimer(self)
        self._timer.setInterval(FOREGROUND_POLL_MS)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()

    # Polling.

    def set_foreground(self, foreground: bool) -> None:
        self._timer.setInterval(FOREGROUND_POLL_MS if foreground else BACKGROUND_POLL_MS)
        if foreground:
            self.refresh()

    def refresh(self) -> None:
        try:
            self.overview = self.console.overview()
        except Exception:
            # A display refresh must never take the app down; the next one tries again.
            logger.exception("overview_failed")
            return
        active = self.overview.active is not None
        if self._last_active and not active:
            self.data_changed.emit()  # The agent has finished something.
        self._last_active = active
        self.overview_changed.emit(self.overview)

    # Running.

    @property
    def is_running(self) -> bool:
        return self.run_state is not None

    def start_sync(self, source_id: str, *, limit: int | None = None) -> bool:
        return self._start(RunKind.SYNC, source_id, limit)

    def start_sync_all(self) -> bool:
        """Sync every site that is turned on, one after another."""
        cards = [card.source_id for card in self.overview.sources if card.enabled]
        if not cards or self.run_state is not None:
            return False
        self._queue = cards[1:]
        return self.start_sync(cards[0])

    def start_preview(self, source_id: str) -> bool:
        return self._start(RunKind.PREVIEW, source_id, None)

    def _start(self, kind: RunKind, source_id: str, limit: int | None) -> bool:
        if self.run_state is not None:
            return False
        self.run_state = RunState(kind, source_id, limit)
        declined = {"value": False}

        def work(task: Task) -> SyncReport:
            if kind is RunKind.PREVIEW:
                return self.console.preview(
                    source_id, on_progress=task.progress, should_stop=task.should_stop
                )

            def on_plan(plan: Plan) -> None:
                if limit is None and not task.ask(plan):
                    declined["value"] = True
                    task.stop()

            return self.console.sync(
                source_id,
                limit=limit,
                on_progress=task.progress,
                should_stop=task.should_stop,
                on_plan=on_plan,
            )

        def on_progress(update: SyncProgress) -> None:
            if self.run_state is not None:
                self.run_state = _with_progress(self.run_state, update)
                self.run_changed.emit(self.run_state)

        def on_done(report: SyncReport) -> None:
            self._finish(
                RunResult(kind, source_id, limit, report=report, declined=declined["value"])
            )

        def on_error(error: Exception) -> None:
            if isinstance(error, BusyError):
                self._finish(RunResult(kind, source_id, limit, busy=True))
            elif isinstance(error, EventSyncError | OSError | RuntimeError):
                self._finish(RunResult(kind, source_id, limit, error=_describe(error)))
            else:
                logger.error("run_failed error=%r", error)
                self._finish(RunResult(kind, source_id, limit, error=_describe(error)))

        def on_question(plan: Plan) -> bool:
            return bool(self.approver(source_id, plan))

        self._run_task = Task(
            work,
            on_done=on_done,
            on_error=on_error,
            on_progress=on_progress,
            on_question=on_question,
            parent=self,
        )
        self.run_changed.emit(self.run_state)
        self._run_task.start()
        self.refresh()
        return True

    def stop_run(self) -> None:
        """Stop this app's run, or else ask the background agent to stop its own."""
        if self._run_task is not None and self.run_state is not None:
            self._queue.clear()
            self._run_task.stop()
            self.run_state = _stopping(self.run_state)
            self.run_changed.emit(self.run_state)
        elif self.overview.active is not None:
            self.console.stop_agent_sync()

    def _finish(self, result: RunResult) -> None:
        self.run_state = None
        task, self._run_task = self._run_task, None
        if task is not None:
            task.deleteLater()
        self.run_changed.emit(None)
        self.run_finished.emit(result)
        self.data_changed.emit()
        self.refresh()
        if self._queue:
            if result.declined or result.busy:
                self._queue.clear()
            else:
                self.start_sync(self._queue.pop(0))

    # Pausing and the agent.

    def pause(self, until: Any) -> None:
        self.console.pause(until)
        self.refresh()

    def resume(self) -> None:
        self.console.resume()
        self.refresh()

    # Preferences.

    def update_preferences(self, **changes: Any) -> Preferences:
        self.preferences = self.preferences.model_copy(update=changes)
        self._preferences_file.save(self.preferences)
        return self.preferences

    # Shutdown.

    def shutdown(self, *, wait_seconds: float = 5.0) -> None:
        """Stop polling, and give a running sync a moment to finish its current write."""
        self._timer.stop()
        if self._run_task is not None:
            self._run_task.stop()
            if not self._run_task.wait(wait_seconds):
                logger.warning("task_still_running_at_exit")


def describe_plan(plan: Plan, writes_per_second: float) -> tuple[int, str]:
    """How many changes a plan makes, and how long they will take to apply."""
    count = len(plan.actions)
    return count, write_estimate(count, writes_per_second)


def needs_approval(plan: Plan) -> bool:
    return len(plan.actions) > CONFIRM_ABOVE


def approval_text(plan: Plan, writes_per_second: float) -> tuple[str, str]:
    count, duration = describe_plan(plan, writes_per_second)
    title = f"Make {plural(count, 'change')} on your calendar?"
    text = (
        f"This takes about {duration}. It keeps going if you close this window, "
        "as long as the app stays open. You can stop it at any time, and what has been "
        "added stays on your calendar.\n\n"
        "To see the list first, use Preview. To trim it, change the site's filters."
    )
    return title, text


def _with_progress(state: RunState, progress: SyncProgress) -> RunState:
    return RunState(state.kind, state.source_id, state.limit, progress, state.stopping)


def _stopping(state: RunState) -> RunState:
    return RunState(state.kind, state.source_id, state.limit, state.progress, True)


def _describe(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


__all__ = [
    "BACKGROUND_POLL_MS",
    "CONFIRM_ABOVE",
    "FOREGROUND_POLL_MS",
    "TRY_A_FEW_LIMIT",
    "AppController",
    "CancelledError",
    "RunKind",
    "RunResult",
    "RunState",
    "approval_text",
    "needs_approval",
]
