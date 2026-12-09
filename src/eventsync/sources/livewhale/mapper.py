"""Convert feed rows into domain events. All feed quirks are normalized here."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from eventsync.domain.models import AllDay, Event, Schedule, Timed
from eventsync.domain.urls import is_web_url
from eventsync.sources.livewhale.schema import Row
from eventsync.support.text import clean_inline, html_to_text

_CANCELED_PREFIX = re.compile(r"^(?:canceled:\s*)+", re.IGNORECASE)
NO_END_NOTE = "End time not listed by the organizer."


@dataclass(frozen=True, slots=True)
class MapOptions:
    source: str
    default_duration: timedelta = timedelta(hours=1)


def _parse_utc(value: str | None) -> datetime | None:
    """Parse the feed's ``2026-12-09 08:00:00`` UTC format."""
    if not value:
        return None
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def _from_ts(timestamp: int) -> datetime:
    return datetime.fromtimestamp(timestamp, UTC)


def _local_date(moment: datetime, timezone: str) -> date:
    return moment.astimezone(ZoneInfo(timezone)).date()


def map_rows(rows: Sequence[Row], options: MapOptions) -> Event:
    """Convert all the rows sharing one event ID into one event.

    Each occurrence of a repeating series has its own ID, so its rows simply describe that
    occurrence. A non-repeating multi-day event has one row per remaining day, which shrink as
    days pass, so its true span comes from ``repeats_start`` and ``repeats_end``.
    """
    row = min(rows, key=lambda r: r.date_ts)
    row_end = _from_ts(row.date2_ts) if row.date2_ts else None
    if row.repeats:
        start, end = _from_ts(row.date_ts), row_end
    else:
        start = _parse_utc(row.repeats_start) or _from_ts(row.date_ts)
        end = _parse_utc(row.repeats_end) or row_end
    all_day = any(r.is_all_day for r in rows)
    schedule, end_missing = _build_schedule(row, start, end, all_day, options)
    return Event(
        source=options.source,
        key=str(row.id),
        title=_title(row),
        schedule=schedule,
        description=_description(row, end_missing=end_missing),
        location=_location(row),
        url=_web_url(row.url),
        canceled=row.is_canceled,
        facets=_facets(row),
    )


def _web_url(url: str | None) -> str | None:
    cleaned = clean_inline(url)
    return cleaned if is_web_url(cleaned) else None


def _build_schedule(
    row: Row, start: datetime, end: datetime | None, all_day: bool, options: MapOptions
) -> tuple[Schedule, bool]:
    """Return the schedule and whether the end time had to be assumed."""
    if all_day:
        first = _local_date(start, row.timezone)
        last = _local_date(end, row.timezone) if end else first
        return AllDay(first, max(last, first) + timedelta(days=1)), False
    if end is None or end <= start:
        return Timed(start, start + options.default_duration, row.timezone), True
    return Timed(start, end, row.timezone), False


def _title(row: Row) -> str:
    title = clean_inline(row.title, line_separator=" ") or "(untitled event)"
    if row.is_canceled:
        return f"CANCELED: {_CANCELED_PREFIX.sub('', title)}"
    return title


def _location(row: Row) -> str | None:
    location = clean_inline(row.location)
    if location:
        return location
    # A bare link gives a calendar user a one-click way to join.
    return clean_inline(row.online_url) or clean_inline(row.online_type)


def _description(row: Row, *, end_missing: bool) -> str:
    sections = [html_to_text(row.description) or html_to_text(row.summary)]
    details: list[str] = []
    if end_missing:
        details.append(NO_END_NOTE)
    if row.cost:
        details.append(f"Cost: {clean_inline(row.cost)}")
    if row.group_title:
        details.append(f"Hosted by: {clean_inline(row.group_title)}")
    if row.online_url:
        label = clean_inline(row.online_button_label) or "Online"
        details.append(f"{label}: {clean_inline(row.online_url)}")
    if row.online_instructions:
        details.append(html_to_text(row.online_instructions))
    sections.append("\n".join(details))
    return "\n\n".join(section for section in sections if section)


def _facets(row: Row) -> dict[str, frozenset[str]]:
    groups = [row.group_title] if row.group_title else []
    online = [row.online_type] if row.online_type else []
    raw = {
        "group": groups,
        "event_type": row.event_types,
        "audience": row.event_types_audience,
        "tag": row.tags,
        "online": online,
    }
    return {
        name: frozenset(text for value in values if (text := clean_inline(value)))
        for name, values in raw.items()
        if values
    }
