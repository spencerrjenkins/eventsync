"""Fetch every row in a window, working around the feed's documented and observed limits.

See DESIGN section 2 for the measurements behind each rule here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from eventsync.domain.errors import SourceError
from eventsync.domain.ports import Clock
from eventsync.sources.livewhale.schema import Envelope, Row
from eventsync.support.http import HttpClient

logger = logging.getLogger(__name__)

_RESPONSE_FIELDS = "location,event_types,tags,last_modified,group_title,summary,description,status"
_PAGE_SIZE = 1000
_MAX_PAGES = 50
# The feed quietly stops at about 1,000 distinct events per query. Split well before that.
_TRUNCATION_RISK = 900
_CACHE_HEADER = "X-Smart-Cache"


@dataclass(slots=True)
class FetchResult:
    rows: list[Row] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


class LiveWhaleApi:
    def __init__(
        self,
        http: HttpClient,
        clock: Clock,
        base_url: str,
        *,
        slice_days: int = 30,
        max_cache_age: timedelta = timedelta(hours=6),
    ) -> None:
        self._http = http
        self._clock = clock
        self._base_url = base_url.rstrip("/")
        self._slice_days = slice_days
        self._max_cache_age = max_cache_age

    def fetch_rows(self, start: date, end: date) -> FetchResult:
        """Return every distinct row between two dates, inclusive."""
        result = FetchResult()
        seen: set[tuple[int, int]] = set()
        cursor = start
        while cursor <= end:
            slice_end = min(cursor + timedelta(days=self._slice_days - 1), end)
            self._fetch_slice(cursor, slice_end, seen, result)
            cursor = slice_end + timedelta(days=1)
        return result

    def _fetch_slice(
        self, start: date, end: date, seen: set[tuple[int, int]], result: FetchResult
    ) -> None:
        rows, problems = self._fetch_pages(start, end)
        distinct_events = len({row.id for row in rows})
        if distinct_events >= _TRUNCATION_RISK:
            if start < end:
                middle = start + (end - start) // 2
                logger.info("splitting slice %s..%s events=%d", start, end, distinct_events)
                self._fetch_slice(start, middle, seen, result)
                self._fetch_slice(middle + timedelta(days=1), end, seen, result)
                return
            problems.append(f"{start}: {distinct_events} events in one day, may be truncated")

        result.problems.extend(problems)
        for row in rows:
            identity = (row.id, row.date_ts)
            if identity not in seen:
                seen.add(identity)
                result.rows.append(row)

    def _fetch_pages(self, start: date, end: date) -> tuple[list[Row], list[str]]:
        # The feed under-reports rows on its end date, so overlap into the next slice.
        # Overlapping rows are removed by the caller.
        path = (
            f"{self._base_url}/live/json/events"
            f"/start_date/{start.isoformat()}"
            f"/end_date/{(end + timedelta(days=1)).isoformat()}"
            f"/paginate/{_PAGE_SIZE}/response_fields/{quote(_RESPONSE_FIELDS, safe=',')}"
        )
        rows: list[Row] = []
        problems: list[str] = []
        page = 1
        while True:
            envelope, stale = self._get_page(path, page)
            if envelope.errors:
                raise SourceError(f"feed reported errors: {envelope.errors!r}")
            if stale:
                # Old data could overwrite newer calendar entries, so it is not used at all.
                problems.append(f"{start}..{end} page {page}: discarded stale data from site cache")
            for raw in () if stale else envelope.data or ():
                try:
                    rows.append(Row.model_validate(raw))
                except ValidationError as exc:
                    problems.append(f"skipped malformed row id={raw.get('id')}: {exc.errors()[0]}")
            total_pages = envelope.meta.total_pages or 1
            if page >= total_pages:
                return rows, problems
            if page >= _MAX_PAGES:
                problems.append(f"{start}..{end}: stopped after {_MAX_PAGES} pages")
                return rows, problems
            page += 1

    def _get_page(self, path: str, page: int) -> tuple[Envelope, bool]:
        """Fetch one page, returning it and whether it is stale even after a cache-bust."""
        params = {"page": str(page)}
        response = self._http.get(path, params)
        stale = self._is_stale(response)
        if stale:
            logger.info("stale cached response, retrying uncached url=%s", path)
            params["nocache"] = str(int(self._clock.now().timestamp()))
            response = self._http.get(path, params)
            stale = self._is_stale(response)
        return _parse_envelope(response, path), stale

    def _is_stale(self, response: httpx.Response) -> bool:
        """Check for the site's cache serving an old copy (observed up to months old)."""
        if response.headers.get(_CACHE_HEADER, "").lower() != "cached":
            return False
        modified = _parse_http_date(response.headers.get("Last-Modified"))
        if modified is None:
            return True
        return self._clock.now() - modified > self._max_cache_age


def _parse_envelope(response: httpx.Response, url: str) -> Envelope:
    try:
        return Envelope.model_validate_json(response.content)
    except ValidationError as exc:
        raise SourceError(f"unexpected response shape from {url}: {exc.errors()[0]}") from exc


def _parse_http_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
