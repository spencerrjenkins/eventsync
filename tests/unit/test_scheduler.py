from __future__ import annotations

import threading
from datetime import timedelta

from eventsync.daemon.scheduler import (
    BASE_FAILURE_DELAY,
    CycleResult,
    Job,
    Scheduler,
    initial_due,
)
from tests.fakes import FakeClock, RecordingNotifier

INTERVAL = timedelta(hours=6)


class Script:
    """A job body that returns a scripted series of results."""

    def __init__(self, *results: CycleResult | Exception) -> None:
        self.results = list(results)
        self.calls = 0

    def __call__(self) -> tuple[CycleResult, str | None]:
        self.calls += 1
        result = self.results.pop(0) if self.results else CycleResult.OK
        if isinstance(result, Exception):
            raise result
        return result, "details" if result is CycleResult.FAILED else None


def harness(script: Script, clock: FakeClock) -> tuple[Scheduler, Job, RecordingNotifier]:
    notifier = RecordingNotifier()
    job = Job("src", INTERVAL, script)
    scheduler = Scheduler([job], clock, notifier, threading.Event(), rng=lambda: 0.5)
    return scheduler, job, notifier


def test_runs_immediately_when_never_run(clock: FakeClock) -> None:
    script = Script()
    scheduler, _, _ = harness(script, clock)
    scheduler.tick()
    assert script.calls == 1


def test_waits_for_the_interval_between_runs(clock: FakeClock) -> None:
    script = Script()
    scheduler, _, _ = harness(script, clock)
    scheduler.tick()
    clock.current += INTERVAL - timedelta(seconds=1)
    scheduler.tick()
    assert script.calls == 1
    clock.current += timedelta(seconds=2)
    scheduler.tick()
    assert script.calls == 2


def test_wall_clock_jump_after_sleep_runs_once(clock: FakeClock) -> None:
    script = Script()
    scheduler, _, _ = harness(script, clock)
    scheduler.tick()
    clock.current += timedelta(days=3)  # The laptop was closed.
    scheduler.tick()
    scheduler.tick()
    assert script.calls == 2


def test_interval_is_jittered_within_ten_percent(clock: FakeClock) -> None:
    notifier = RecordingNotifier()
    for rng, factor in ((lambda: 0.0, 0.9), (lambda: 1.0, 1.1)):
        job = Job("src", INTERVAL, Script())
        Scheduler([job], clock, notifier, threading.Event(), rng=rng).tick()
        assert job.next_due == clock.current + INTERVAL * factor


def test_failures_back_off_exponentially_up_to_the_interval(clock: FakeClock) -> None:
    script = Script(*[CycleResult.FAILED] * 10)
    scheduler, job, _ = harness(script, clock)
    delays = []
    for _ in range(8):
        scheduler.tick()
        assert job.next_due is not None
        delays.append(job.next_due - clock.current)
        clock.current = job.next_due
    assert delays[0] == BASE_FAILURE_DELAY
    assert delays[1] == BASE_FAILURE_DELAY * 2
    assert delays[-1] == INTERVAL


def test_months_of_failures_do_not_overflow(clock: FakeClock) -> None:
    """The delay used to overflow after 40 failures, crashing the daemon."""
    scheduler, job, notifier = harness(Script(*[CycleResult.FAILED] * 200), clock)
    for _ in range(200):
        scheduler.tick()
        assert job.next_due is not None
        clock.current = job.next_due
    assert job.consecutive_failures == 200
    assert len(notifier.messages) == 1


def test_notifies_once_on_failure_and_once_on_recovery(clock: FakeClock) -> None:
    script = Script(CycleResult.FAILED, CycleResult.FAILED, CycleResult.FAILED, CycleResult.OK)
    scheduler, job, notifier = harness(script, clock)
    for _ in range(4):
        scheduler.tick()
        assert job.next_due is not None
        clock.current = job.next_due
    titles = [title for title, _ in notifier.messages]
    assert titles == ["eventsync: src is failing", "eventsync: src recovered"]


def test_unexpected_exception_does_not_kill_the_daemon(clock: FakeClock) -> None:
    scheduler, job, notifier = harness(Script(ZeroDivisionError("bug")), clock)
    scheduler.tick()
    assert job.consecutive_failures == 1
    assert "ZeroDivisionError" in notifier.messages[0][1]


def test_partial_resumes_within_an_hour_without_alarming(clock: FakeClock) -> None:
    scheduler, job, notifier = harness(Script(CycleResult.PARTIAL), clock)
    scheduler.tick()
    assert job.next_due == clock.current + timedelta(hours=1)
    assert notifier.messages == []


def test_busy_retries_next_tick(clock: FakeClock) -> None:
    script = Script(CycleResult.BUSY)
    scheduler, job, _ = harness(script, clock)
    scheduler.tick()
    assert job.next_due is None
    scheduler.tick()
    assert script.calls == 2


def test_stop_prevents_further_jobs(clock: FakeClock) -> None:
    stop = threading.Event()
    first = Script()
    second = Script()

    def stopping() -> tuple[CycleResult, str | None]:
        stop.set()
        return first()

    jobs = [Job("a", INTERVAL, stopping), Job("b", INTERVAL, second)]
    Scheduler(jobs, clock, RecordingNotifier(), stop).tick()
    assert (first.calls, second.calls) == (1, 0)


def test_run_forever_exits_when_stopped(clock: FakeClock) -> None:
    stop = threading.Event()
    stop.set()
    Scheduler([Job("a", INTERVAL, Script())], clock, RecordingNotifier(), stop).run_forever()


def test_run_forever_ticks_until_stopped(clock: FakeClock) -> None:
    stop = threading.Event()
    script = Script()

    def stopping() -> tuple[CycleResult, str | None]:
        stop.set()
        return script()

    Scheduler([Job("a", INTERVAL, stopping)], clock, RecordingNotifier(), stop).run_forever()
    assert script.calls == 1


def test_one_failing_source_does_not_affect_another(clock: FakeClock) -> None:
    good = Script()
    jobs = [Job("bad", INTERVAL, Script(RuntimeError("x"))), Job("good", INTERVAL, good)]
    Scheduler(jobs, clock, RecordingNotifier(), threading.Event()).tick()
    assert good.calls == 1


class TestInitialDue:
    def test_never_succeeded_is_due_now(self) -> None:
        assert initial_due(None, INTERVAL) is None

    def test_resumes_from_last_success(self, clock: FakeClock) -> None:
        assert initial_due(clock.current, INTERVAL) == clock.current + INTERVAL
