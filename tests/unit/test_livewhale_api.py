"""The workarounds for the feed's observed behavior (DESIGN section 2)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any

import httpx
import pytest

from eventsync.domain.errors import SourceError
from eventsync.sources.livewhale.api import _TRUNCATION_RISK, LiveWhaleApi
from eventsync.support.http import HttpClient
from tests.fakes import FakeClock

BASE = "https://events.example.edu"
Handler = Callable[[httpx.Request], httpx.Response]


def row(event_id: int, ts: int = 1796860800, **extra: Any) -> dict[str, Any]:
    return {
        "id": event_id,
        "title": f"E{event_id}",
        "date_ts": ts,
        "timezone": "America/Los_Angeles",
    } | extra


def page(
    rows: list[dict[str, Any]], total_pages: int = 1, headers: dict[str, str] | None = None
) -> httpx.Response:
    body = {"meta": {"total_pages": total_pages}, "links": {}, "data": rows}
    return httpx.Response(200, content=json.dumps(body), headers=headers)


@pytest.fixture
def make_api(clock: FakeClock) -> Iterator[Callable[..., LiveWhaleApi]]:
    clients: list[HttpClient] = []

    def factory(handler: Handler, **kwargs: Any) -> LiveWhaleApi:
        http = HttpClient(clock, transport=httpx.MockTransport(handler), min_interval=0)
        clients.append(http)
        return LiveWhaleApi(http, clock, BASE, **kwargs)

    yield factory
    for client in clients:
        client.close()


def query_dates(request: httpx.Request) -> tuple[date, date]:
    match = re.search(r"start_date/([\d-]+)/end_date/([\d-]+)", request.url.path)
    assert match
    return date.fromisoformat(match[1]), date.fromisoformat(match[2])


class TestSlicing:
    def test_covers_the_range_with_overlapping_slices(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        seen: list[tuple[date, date]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(query_dates(request))
            return page([])

        make_api(handler, slice_days=10).fetch_rows(date(2027, 1, 1), date(2027, 1, 25))
        assert seen == [
            (date(2027, 1, 1), date(2027, 1, 11)),
            (date(2027, 1, 11), date(2027, 1, 21)),
            (date(2027, 1, 21), date(2027, 1, 26)),
        ]

    def test_end_date_overlaps_because_the_feed_undercounts_it(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        """The feed returned 4 rows for 12-31 when asked to end on it, 19 otherwise."""
        seen: list[tuple[date, date]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(query_dates(request))
            return page([])

        make_api(handler).fetch_rows(date(2026, 12, 31), date(2026, 12, 31))
        assert seen == [(date(2026, 12, 31), date(2027, 1, 1))]

    def test_rows_in_overlapping_slices_are_deduplicated(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return page([row(1)])

        result = make_api(handler, slice_days=5).fetch_rows(date(2027, 1, 1), date(2027, 1, 10))
        assert [r.id for r in result.rows] == [1]

    def test_rows_of_one_event_on_different_days_are_kept(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        result = make_api(lambda _r: page([row(1, ts=100), row(1, ts=200)])).fetch_rows(
            date(2027, 1, 1), date(2027, 1, 1)
        )
        assert len(result.rows) == 2

    def test_slice_near_the_cap_is_split(self, make_api: Callable[..., LiveWhaleApi]) -> None:
        """The feed silently truncates at about 1,000 events per query."""
        requests: list[tuple[date, date]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            start, end = query_dates(request)
            requests.append((start, end))
            days = (end - start).days
            if days > 3:
                return page([row(i) for i in range(_TRUNCATION_RISK)])
            return page([row(int(start.strftime("%Y%m%d")))])

        result = make_api(handler, slice_days=8).fetch_rows(date(2027, 1, 1), date(2027, 1, 8))
        assert len(requests) > 1
        assert result.problems == []
        assert len(result.rows) >= 2
        assert {r.id for r in result.rows}.isdisjoint(range(_TRUNCATION_RISK))

    def test_one_day_at_the_cap_is_reported_as_incomplete(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        rows = [row(i) for i in range(_TRUNCATION_RISK)]
        result = make_api(lambda _r: page(rows)).fetch_rows(date(2027, 1, 1), date(2027, 1, 1))
        assert any("truncated" in p for p in result.problems)
        assert len(result.rows) == _TRUNCATION_RISK


class TestPagination:
    def test_follows_all_pages(self, make_api: Callable[..., LiveWhaleApi]) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            number = int(request.url.params["page"])
            return page([row(number)], total_pages=3)

        result = make_api(handler).fetch_rows(date(2027, 1, 1), date(2027, 1, 1))
        assert [r.id for r in result.rows] == [1, 2, 3]

    def test_stops_at_page_limit_and_reports_it(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return page([row(int(request.url.params["page"]))], total_pages=9999)

        result = make_api(handler).fetch_rows(date(2027, 1, 1), date(2027, 1, 1))
        assert any("stopped after" in p for p in result.problems)


class TestStaleCache:
    """The site's cache was observed serving copies that were months old."""

    def test_fresh_uncached_response_is_used_directly(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        calls: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url)
            return page([row(1)], headers={"X-Smart-Cache": "no-cache"})

        result = make_api(handler).fetch_rows(date(2027, 1, 1), date(2027, 1, 1))
        assert len(calls) == 1
        assert result.problems == []

    def test_recent_cached_response_is_accepted(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        headers = {"X-Smart-Cache": "cached", "Last-Modified": "Wed, 09 Dec 2026 11:00:00 GMT"}
        result = make_api(lambda _r: page([row(1)], headers=headers)).fetch_rows(
            date(2027, 1, 1), date(2027, 1, 1)
        )
        assert result.problems == []

    def test_stale_response_is_retried_uncached(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if "nocache" in request.url.params:
                return page([row(2)], headers={"X-Smart-Cache": "no-cache"})
            return page(
                [row(1)],
                headers={
                    "X-Smart-Cache": "cached",
                    "Last-Modified": "Sat, 19 Sep 2026 01:01:54 GMT",
                },
            )

        result = make_api(handler).fetch_rows(date(2027, 1, 1), date(2027, 1, 1))
        assert [r.id for r in result.rows] == [2]
        assert result.problems == []

    def test_persistently_stale_response_is_reported(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        headers = {"X-Smart-Cache": "cached", "Last-Modified": "Sat, 19 Sep 2026 01:01:54 GMT"}
        result = make_api(lambda _r: page([row(1)], headers=headers)).fetch_rows(
            date(2027, 1, 1), date(2027, 1, 1)
        )
        assert any("stale" in p for p in result.problems)
        assert result.rows == [], "old data must not overwrite newer calendar entries"

    def test_cached_response_with_bad_date_counts_as_stale(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        headers = {"X-Smart-Cache": "cached", "Last-Modified": "not a date"}
        result = make_api(lambda _r: page([], headers=headers)).fetch_rows(
            date(2027, 1, 1), date(2027, 1, 1)
        )
        assert any("stale" in p for p in result.problems)


class TestBadData:
    def test_malformed_row_is_skipped_and_reported(
        self, make_api: Callable[..., LiveWhaleApi]
    ) -> None:
        rows = [row(1), {"id": 2, "title": "no date"}]
        result = make_api(lambda _r: page(rows)).fetch_rows(date(2027, 1, 1), date(2027, 1, 1))
        assert [r.id for r in result.rows] == [1]
        assert any("id=2" in p for p in result.problems)

    def test_error_response_raises(self, make_api: Callable[..., LiveWhaleApi]) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=json.dumps({"errors": ["nope"]}))

        with pytest.raises(SourceError, match="errors"):
            make_api(handler).fetch_rows(date(2027, 1, 1), date(2027, 1, 1))

    def test_non_json_response_raises(self, make_api: Callable[..., LiveWhaleApi]) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"<html>maintenance</html>")

        with pytest.raises(SourceError, match="unexpected response"):
            make_api(handler).fetch_rows(date(2027, 1, 1), date(2027, 1, 1))


def test_requests_only_the_fields_it_needs(make_api: Callable[..., LiveWhaleApi]) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return page([])

    make_api(handler).fetch_rows(date(2027, 1, 1), date(2027, 1, 1))
    assert "/response_fields/" in seen[0]
    assert "response_fields/all" not in seen[0]


def test_window_delta_matches_slice_size(make_api: Callable[..., LiveWhaleApi]) -> None:
    seen: list[tuple[date, date]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(query_dates(request))
        return page([])

    make_api(handler, slice_days=30).fetch_rows(date(2027, 1, 1), date(2027, 1, 30))
    assert seen[0][1] - seen[0][0] == timedelta(days=30)
