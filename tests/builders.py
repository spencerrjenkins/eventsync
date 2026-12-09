"""Concise constructors for test data."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from eventsync.domain.models import (
    AllDay,
    Event,
    EventRecord,
    RecordState,
    Schedule,
    SourceSnapshot,
    Timed,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
SOURCE = "test"


def timed(hours_from_now: float = 24.0, duration_hours: float = 1.0) -> Timed:
    start = NOW + timedelta(hours=hours_from_now)
    return Timed(start, start + timedelta(hours=duration_hours), "America/Los_Angeles")


def event(
    key: str = "1",
    *,
    title: str | None = None,
    schedule: Schedule | None = None,
    **kwargs: Any,
) -> Event:
    return Event(
        source=SOURCE,
        key=key,
        title=title or f"Event {key}",
        schedule=schedule or timed(),
        **kwargs,
    )


def all_day(start: date = date(2026, 12, 20), days: int = 1) -> AllDay:
    return AllDay(start, start + timedelta(days=days))


def snapshot(*events: Event, complete: bool = True) -> SourceSnapshot:
    return SourceSnapshot(SOURCE, tuple(events), complete=complete)


def record(
    source_event: Event,
    state: RecordState = RecordState.SYNCED,
    *,
    fingerprint: str | None = None,
    ends_at: datetime | None = None,
    failure_count: int = 0,
    failed_fingerprint: str | None = None,
) -> EventRecord:
    return EventRecord(
        source=SOURCE,
        key=source_event.key,
        state=state,
        remote_id=f"remote{source_event.key}",
        calendar_id="calendar",
        fingerprint=fingerprint if fingerprint is not None else source_event.fingerprint,
        starts_at=source_event.starts_at,
        ends_at=ends_at or source_event.ends_at,
        failure_count=failure_count,
        failed_fingerprint=failed_fingerprint,
    )


def records_for(events: Sequence[Event]) -> dict[str, EventRecord]:
    return {e.key: record(e) for e in events}
