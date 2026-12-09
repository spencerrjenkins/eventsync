from __future__ import annotations

import pytest

from eventsync.support.retry import Backoff, retry_call


class Flaky:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        if self.calls <= self.failures:
            raise ValueError("boom")
        return "ok"


def test_succeeds_after_retries_with_growing_delays() -> None:
    sleeps: list[float] = []
    func = Flaky(2)
    backoff = Backoff(attempts=5, base_seconds=1, jitter_seconds=0)
    assert retry_call(func, retry_on=(ValueError,), backoff=backoff, sleep=sleeps.append) == "ok"
    assert sleeps == [1.0, 2.0]


def test_raises_last_error_when_attempts_run_out() -> None:
    func = Flaky(10)
    with pytest.raises(ValueError, match="boom"):
        retry_call(func, retry_on=(ValueError,), backoff=Backoff(attempts=3), sleep=lambda _: None)
    assert func.calls == 3


def test_other_errors_propagate_immediately() -> None:
    func = Flaky(10)
    with pytest.raises(ValueError, match="boom"):
        retry_call(func, retry_on=(KeyError,), backoff=Backoff(), sleep=lambda _: None)
    assert func.calls == 1


def test_delay_hint_overrides_backoff() -> None:
    sleeps: list[float] = []
    retry_call(
        Flaky(1),
        retry_on=(ValueError,),
        backoff=Backoff(),
        sleep=sleeps.append,
        delay_hint=lambda _exc: 42.0,
    )
    assert sleeps == [42.0]


def test_delay_is_capped_and_jittered() -> None:
    backoff = Backoff(base_seconds=1, max_seconds=32, jitter_seconds=1)
    assert backoff.delay(20, rng=lambda: 0.5) == 32.5
