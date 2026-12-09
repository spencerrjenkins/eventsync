"""Truncated exponential backoff with jitter, as Google's API guidance recommends."""

from __future__ import annotations

import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Backoff:
    attempts: int = 5
    base_seconds: float = 1.0
    max_seconds: float = 32.0
    jitter_seconds: float = 1.0

    def delay(self, retry_number: int, rng: Callable[[], float] = random.random) -> float:
        """Seconds to wait before retry ``retry_number``, counting from 0."""
        exponential = min(self.base_seconds * 2.0**retry_number, self.max_seconds)
        return exponential + rng() * self.jitter_seconds


def retry_call(
    func: Callable[[], T],
    *,
    retry_on: tuple[type[Exception], ...],
    backoff: Backoff,
    sleep: Callable[[float], None],
    delay_hint: Callable[[Exception], float | None] = lambda _exc: None,
) -> T:
    """Call ``func``, retrying listed exceptions. Re-raises the last one when out of attempts."""
    for retry_number in range(backoff.attempts - 1):
        try:
            return func()
        except retry_on as exc:
            delay = delay_hint(exc)
            if delay is None:
                delay = backoff.delay(retry_number)
            logger.info("retrying in %.1fs after %s: %s", delay, type(exc).__name__, exc)
            sleep(delay)
    return func()
