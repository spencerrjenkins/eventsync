"""Polite HTTP GET for source adapters: pacing, retries, identifying User-Agent."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from email.utils import parsedate_to_datetime

import httpx

from eventsync import __version__
from eventsync.domain.errors import SourceError, SourceUnavailableError, StoppedError
from eventsync.domain.ports import Clock
from eventsync.support.retry import Backoff, retry_call

USER_AGENT = f"eventsync/{__version__} (personal calendar sync)"
MAX_RETRY_AFTER_SECONDS = 300.0
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class _RetryableHTTPError(Exception):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class HttpClient:
    """Sequential GET client that leaves at least ``min_interval`` between requests."""

    def __init__(
        self,
        clock: Clock,
        *,
        transport: httpx.BaseTransport | None = None,
        min_interval: float = 1.0,
        timeout: float = 60.0,
        backoff: Backoff | None = None,
    ) -> None:
        self._clock = clock
        self._min_interval = min_interval
        self._backoff = backoff or Backoff(attempts=4, base_seconds=2.0)
        self._last_request: float | None = None
        self.should_cancel: Callable[[], bool] = lambda: False  # Checked before each request.
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )

    def get(self, url: str, params: Mapping[str, str] | None = None) -> httpx.Response:
        """GET ``url``.

        Raises:
            SourceUnavailableError: network failure or a server error that persisted.
            SourceError: the server refused the request (other 4xx).
        """
        try:
            return retry_call(
                lambda: self._attempt(url, params),
                retry_on=(_RetryableHTTPError,),
                backoff=self._backoff,
                sleep=self._clock.sleep,
                delay_hint=_retry_after_hint,
            )
        except _RetryableHTTPError as exc:
            raise SourceUnavailableError(f"GET {url}: {exc}") from exc

    def close(self) -> None:
        self._client.close()

    def _attempt(self, url: str, params: Mapping[str, str] | None) -> httpx.Response:
        self._pace()
        if self.should_cancel():
            raise StoppedError(f"stopped before GET {url}")
        try:
            response = self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise _RetryableHTTPError(f"{type(exc).__name__}: {exc}") from exc
        if response.status_code in _RETRYABLE_STATUS:
            raise _RetryableHTTPError(
                f"HTTP {response.status_code}",
                retry_after=_parse_retry_after(response, self._clock),
            )
        if response.is_error:
            raise SourceError(f"GET {url}: HTTP {response.status_code}")
        return response

    def _pace(self) -> None:
        now = self._clock.now().timestamp()
        if self._last_request is not None:
            remaining = self._min_interval - (now - self._last_request)
            if remaining > 0:
                self._clock.sleep(remaining)
                now += remaining
        self._last_request = now


def _retry_after_hint(exc: Exception) -> float | None:
    return exc.retry_after if isinstance(exc, _RetryableHTTPError) else None


def _parse_retry_after(response: httpx.Response, clock: Clock) -> float | None:
    """Read Retry-After in either of its two forms, capped so a bad value cannot stall us."""
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value) - clock.now()).total_seconds()
        except (TypeError, ValueError):
            return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_SECONDS)
