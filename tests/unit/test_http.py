from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from eventsync.domain.errors import SourceError, SourceUnavailableError
from eventsync.support.http import USER_AGENT, HttpClient
from eventsync.support.retry import Backoff
from tests.fakes import FakeClock

URL = "https://example.org/feed"
Handler = Callable[[httpx.Request], httpx.Response]


def client(handler: Handler, clock: FakeClock, **kwargs: object) -> HttpClient:
    return HttpClient(
        clock,
        transport=httpx.MockTransport(handler),
        backoff=Backoff(attempts=3, base_seconds=1, jitter_seconds=0),
        **kwargs,  # type: ignore[arg-type]
    )


def test_sends_identifying_user_agent(clock: FakeClock) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["user-agent"])
        return httpx.Response(200)

    client(handler, clock).get(URL)
    assert seen == [USER_AGENT]


def test_paces_consecutive_requests(clock: FakeClock) -> None:
    http = client(lambda _r: httpx.Response(200), clock, min_interval=1.0)
    http.get(URL)
    http.get(URL)
    assert clock.sleeps == [1.0]


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retries_then_gives_up_on_transient_status(clock: FakeClock, status: int) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status)

    with pytest.raises(SourceUnavailableError):
        client(handler, clock, min_interval=0).get(URL)
    assert calls == 3


def test_recovers_from_network_error(clock: FakeClock) -> None:
    responses: list[httpx.Response | Exception] = [httpx.ConnectError("down"), httpx.Response(200)]

    def handler(_request: httpx.Request) -> httpx.Response:
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    assert client(handler, clock, min_interval=0).get(URL).status_code == 200


def test_redirect_loop_is_a_source_failure(clock: FakeClock) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": URL})

    with pytest.raises(SourceUnavailableError):
        client(handler, clock, min_interval=0).get(URL)


def test_client_errors_fail_without_retry(clock: FakeClock) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404)

    with pytest.raises(SourceError) as info:
        client(handler, clock).get(URL)
    assert not isinstance(info.value, SourceUnavailableError)
    assert calls == 1


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("7", 7.0),
        ("Wed, 09 Dec 2026 12:00:30 GMT", 30.0),
        ("99999", 300.0),
        ("-5", 0.0),
        ("garbage", 1.0),
    ],
)
def test_honors_retry_after_in_both_forms(clock: FakeClock, header: str, expected: float) -> None:
    responses = [httpx.Response(429, headers={"Retry-After": header}), httpx.Response(200)]
    client(lambda _r: responses.pop(0), clock, min_interval=0).get(URL)
    assert clock.sleeps == [expected]
