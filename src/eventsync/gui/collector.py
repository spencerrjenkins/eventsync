"""Keep Python's garbage collector on the interface thread.

The collector normally runs on whichever thread happens to allocate. If that is a sync's worker
thread, and the garbage includes a closed window held in a reference cycle, the Qt objects are
destroyed on the wrong thread and Qt aborts the process. So automatic collection is turned off
while the app runs, and a timer on the interface thread does the same work instead.
"""

from __future__ import annotations

import gc

from PySide6.QtCore import QObject, QTimer

_INTERVAL_MS = 1000


class MainThreadCollector(QObject):
    """Create and start this on the interface thread, once."""

    def __init__(self, parent: QObject | None = None, interval_ms: int = _INTERVAL_MS) -> None:
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.collect_if_due)

    def start(self) -> None:
        gc.disable()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        gc.collect()
        gc.enable()

    def collect_if_due(self) -> None:
        """Do what automatic collection would have done by now, oldest generation first."""
        counts = gc.get_count()
        thresholds = gc.get_threshold()
        for generation in (2, 1, 0):
            if thresholds[generation] and counts[generation] > thresholds[generation]:
                gc.collect(generation)
                return
