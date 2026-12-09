"""Run each source on its own interval, surviving failures and laptop sleep."""

from __future__ import annotations

import logging
import random
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum

from eventsync.domain.ports import Clock
from eventsync.support.notify import Notifier

logger = logging.getLogger(__name__)

TICK_SECONDS = 30.0
BASE_FAILURE_DELAY = timedelta(minutes=5)
JITTER_FRACTION = 0.1
MAX_BACKOFF_DOUBLINGS = 16


class CycleResult(Enum):
    OK = "ok"
    PARTIAL = "partial"  # Stopped early, e.g. on a quota. Resume soon; not a failure.
    BUSY = "busy"  # Another process is syncing. Try again next tick.
    INTERRUPTED = "interrupted"  # Paused partway. Carry on as soon as it is resumed.
    FAILED = "failed"


@dataclass(slots=True)
class Job:
    """One source's schedule. ``run`` returns the result along with any failure message."""

    source_id: str
    interval: timedelta
    run: Callable[[], tuple[CycleResult, str | None]]
    next_due: datetime | None = None
    consecutive_failures: int = field(default=0)
    # The latest success by anyone, so a sync run from the app delays the next scheduled one.
    last_success: Callable[[], datetime | None] = lambda: None
    seen_success: datetime | None = field(init=False, default=None)
    last_error: str | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.seen_success = self.latest_success()

    def latest_success(self) -> datetime | None:
        """As far as can be told. A database problem must never take down the scheduler."""
        try:
            return self.last_success()
        except Exception:
            logger.exception("last_success_unavailable source=%s", self.source_id)
            return None


class Scheduler:
    def __init__(
        self,
        jobs: Sequence[Job],
        clock: Clock,
        notifier: Notifier,
        stop: threading.Event,
        *,
        rng: Callable[[], float] = random.random,
        is_paused: Callable[[], bool] = lambda: False,
        should_exit: Callable[[], bool] = lambda: False,
        on_change: Callable[[Sequence[Job]], None] = lambda _jobs: None,
    ) -> None:
        self._jobs = list(jobs)
        self._clock = clock
        self._notifier = notifier
        self._stop = stop
        self._rng = rng
        self._is_paused = is_paused
        self._should_exit = should_exit
        self._on_change = on_change

    def run_forever(self) -> None:
        """Run until stopped, or until ``should_exit`` asks for a rebuild with new settings."""
        logger.info("daemon_started sources=%s", [job.source_id for job in self._jobs])
        self._on_change(self._jobs)
        while not self._stop.is_set() and not self._should_exit():
            self.tick()
            # Short waits on the wall clock, not one long sleep: a sleeping laptop pauses
            # timers, and a machine that wakes hours later should sync straight away.
            self._stop.wait(TICK_SECONDS)
        logger.info("daemon_stopped")

    def tick(self) -> None:
        """Run every job that is due, unless paused."""
        for job in self._jobs:
            if self._stop.is_set() or self._is_paused():
                return
            if job.next_due is None or self._clock.now() >= job.next_due:
                if not self._ran_elsewhere(job):
                    self._run_job(job)
                self._on_change(self._jobs)

    def _ran_elsewhere(self, job: Job) -> bool:
        """Reschedule, without polling the site, if the app has synced this source since.

        Only a success newer than any this job knows about counts. Otherwise the retry after a
        failure or an unfinished run would be mistaken for one, and silently put off.
        """
        last = job.latest_success()
        if last is None or last + job.interval <= self._clock.now():
            return False
        if job.seen_success is not None and last <= job.seen_success:
            return False
        job.seen_success = last
        job.next_due = last + job.interval
        job.consecutive_failures = 0
        logger.info("cycle_skipped source=%s next_due=%s", job.source_id, job.next_due)
        return True

    def _run_job(self, job: Job) -> None:
        try:
            result, message = job.run()
        except Exception as exc:
            # The last line of defense. Exiting would only crash-loop under launchd.
            logger.exception("unexpected_error source=%s", job.source_id)
            result, message = CycleResult.FAILED, f"{type(exc).__name__}: {exc}"

        job.seen_success = job.latest_success()
        now = self._clock.now()
        if result is CycleResult.BUSY:
            return
        if result is CycleResult.INTERRUPTED:
            # Ticks do nothing while paused, so this means "as soon as it is resumed".
            job.next_due = now
            logger.info("cycle_interrupted source=%s", job.source_id)
            return
        if result is CycleResult.FAILED:
            if job.consecutive_failures == 0:
                self._notifier.notify(
                    f"eventsync: {job.source_id} is failing", message or "see the log"
                )
            job.consecutive_failures += 1
            job.last_error = message
            job.next_due = now + self._failure_delay(job)
            logger.warning(
                "cycle_failed source=%s failures=%d next_due=%s error=%r",
                job.source_id, job.consecutive_failures, job.next_due, message,
            )  # fmt: skip
            return

        if job.consecutive_failures:
            self._notifier.notify(f"eventsync: {job.source_id} recovered", "Syncing again.")
        job.consecutive_failures = 0
        job.last_error = None
        delay = self._jittered(job.interval)
        if result is CycleResult.PARTIAL:
            delay = min(delay, timedelta(hours=1))
        job.next_due = now + delay
        logger.info("cycle_done source=%s result=%s next_due=%s",
                    job.source_id, result.value, job.next_due)  # fmt: skip

    def _failure_delay(self, job: Job) -> timedelta:
        # Capping the exponent matters: timedelta overflows after about 40 doublings.
        exponent = min(job.consecutive_failures - 1, MAX_BACKOFF_DOUBLINGS)
        delay: timedelta = BASE_FAILURE_DELAY * 2**exponent
        return min(delay, job.interval)

    def _jittered(self, interval: timedelta) -> timedelta:
        spread = (self._rng() * 2 - 1) * JITTER_FRACTION
        return interval * (1 + spread)


def initial_due(last_success: datetime | None, interval: timedelta) -> datetime | None:
    """Resume the schedule after a restart instead of re-polling. None means due now."""
    return last_success + interval if last_success else None
