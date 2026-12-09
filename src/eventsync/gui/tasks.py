"""Run blocking work on a background thread and hand results back to the interface thread.

Results are delivered through a queued connection to a slot on this object, so callbacks
always run on the interface thread, whatever thread did the work. Python threads are used
rather than ``QThread`` because they may be abandoned at exit: a Google sign-in, for
example, cannot be interrupted while it waits for a browser.

A running task keeps itself alive. Qt objects must be destroyed on the thread that owns them,
so if an owner dropped its reference while the work ran, the worker thread would hold the last
one and a crash would follow. The reference is released on the interface thread, once the
worker has ended.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable
from typing import Any, ClassVar

from PySide6.QtCore import QObject, Qt, Signal, Slot

logger = logging.getLogger(__name__)

_JOIN_SECONDS = 1.0


class Task(QObject):
    """One piece of work. Create it, connect what you need, then call ``start``."""

    _alive: ClassVar[set[Task]] = set()

    _deliver_result = Signal(object)
    _deliver_error = Signal(object)
    _deliver_progress = Signal(object)
    _deliver_question = Signal(object)

    def __init__(
        self,
        work: Callable[[Task], Any],
        *,
        on_done: Callable[[Any], None] = lambda _result: None,
        on_error: Callable[[Exception], None] = lambda _error: None,
        on_progress: Callable[[Any], None] = lambda _update: None,
        on_finished: Callable[[], None] = lambda: None,
        on_question: Callable[[Any], bool] = lambda _question: True,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._work = work
        self._on_done = on_done
        self._on_error = on_error
        self._on_progress = on_progress
        self._on_finished = on_finished
        self._on_question = on_question
        self._stop = threading.Event()
        self._answer = threading.Event()
        self._answer_value = False
        self._thread: threading.Thread | None = None
        queued = Qt.ConnectionType.QueuedConnection
        self._deliver_result.connect(self._handle_result, queued)
        self._deliver_error.connect(self._handle_error, queued)
        self._deliver_progress.connect(self._handle_progress, queued)
        self._deliver_question.connect(self._handle_question, queued)

    # For the worker thread.

    def should_stop(self) -> bool:
        return self._stop.is_set()

    def progress(self, update: Any) -> None:
        with contextlib.suppress(RuntimeError):  # Nobody is left to tell.
            self._deliver_progress.emit(update)

    def ask(self, question: Any) -> bool:
        """Block until the interface thread answers. False if stopped first."""
        if self._stop.is_set():
            return False  # Stopped already, so there is nothing left to ask about.
        self._answer.clear()
        try:
            self._deliver_question.emit(question)
        except RuntimeError:
            return False
        while not self._answer.wait(0.05):
            if self._stop.is_set():
                return False
        return self._answer_value

    # For the interface thread.

    def start(self) -> None:
        Task._alive.add(self)
        self._thread = threading.Thread(target=self._run, name="eventsync-task", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def wait(self, seconds: float) -> bool:
        """Wait for the work to end. True if it has."""
        if self._thread is None:
            return True
        self._thread.join(seconds)
        return not self._thread.is_alive()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        try:
            result = self._work(self)
        except Exception as exc:
            self._deliver(self._deliver_error, exc)
        else:
            self._deliver(self._deliver_result, result)

    def _deliver(self, signal: Any, value: Any) -> None:
        try:
            signal.emit(value)
        except RuntimeError:
            # The window that owned this work has closed, so nobody is waiting for the result.
            logger.debug("task_owner_gone")
            Task._alive.discard(self)

    @Slot(object)
    def _handle_result(self, result: Any) -> None:
        try:
            self._on_done(result)
        finally:
            self._finish()

    @Slot(object)
    def _handle_error(self, error: Exception) -> None:
        try:
            self._on_error(error)
        finally:
            self._finish()

    def _finish(self) -> None:
        try:
            self._on_finished()
        finally:
            # Delivering the result was the worker's last act, so this wait is momentary.
            if self._thread is not None:
                self._thread.join(_JOIN_SECONDS)
            Task._alive.discard(self)

    @Slot(object)
    def _handle_progress(self, update: Any) -> None:
        self._on_progress(update)

    @Slot(object)
    def _handle_question(self, question: Any) -> None:
        self._answer_value = bool(self._on_question(question))
        self._answer.set()
