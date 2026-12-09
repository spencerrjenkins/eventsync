"""Immutable value types shared by sources, the sync core and sinks."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

FINGERPRINT_VERSION = "v1"
LOOKBACK = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class AllDay:
    """Whole-day schedule. ``end_exclusive`` follows the iCalendar convention."""

    start: date
    end_exclusive: date

    def __post_init__(self) -> None:
        if self.end_exclusive <= self.start:
            raise ValueError("end_exclusive must be after start")

    def starts_at(self) -> datetime:
        return datetime.combine(self.start, time.min, tzinfo=UTC)

    def ends_at(self) -> datetime:
        return datetime.combine(self.end_exclusive, time.min, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Timed:
    """Schedule with clock times and the zone they should be displayed in."""

    start: datetime
    end: datetime
    timezone: str

    def __post_init__(self) -> None:
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("start and end must be timezone-aware")
        if self.end <= self.start:
            raise ValueError("end must be after start")
        ZoneInfo(self.timezone)  # Raises for an unknown zone.

    def starts_at(self) -> datetime:
        return self.start.astimezone(UTC)

    def ends_at(self) -> datetime:
        return self.end.astimezone(UTC)


Schedule = AllDay | Timed


@dataclass(frozen=True, slots=True)
class Event:
    """One calendar entry as a source describes it.

    ``key`` must stay stable across edits to the event and must be unique within
    its source. ``facets`` carry source-specific classification for filtering, for
    example ``{"group": frozenset({"Library"})}``. They do not affect the calendar
    entry, so they are excluded from the fingerprint.
    """

    source: str
    key: str
    title: str
    schedule: Schedule
    description: str = ""
    location: str | None = None
    url: str | None = None
    canceled: bool = False
    facets: Mapping[str, frozenset[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.key:
            raise ValueError("key must not be empty")
        if not self.title:
            raise ValueError("title must not be empty")

    @property
    def starts_at(self) -> datetime:
        return self.schedule.starts_at()

    @property
    def ends_at(self) -> datetime:
        return self.schedule.ends_at()

    @property
    def fingerprint(self) -> str:
        """Hash of everything a user can see, used to detect source changes."""
        match self.schedule:
            case AllDay(start=start, end_exclusive=end):
                when: list[str] = ["all-day", start.isoformat(), end.isoformat()]
            case Timed(start=start_dt, end=end_dt, timezone=tz):
                when = [
                    "timed",
                    start_dt.astimezone(UTC).isoformat(),
                    end_dt.astimezone(UTC).isoformat(),
                    tz,
                ]
        payload = [
            self.title, when, self.description, self.location,
            self.url, self.canceled,
        ]  # fmt: skip
        canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        return f"{FINGERPRINT_VERSION}:{digest}"


@dataclass(frozen=True, slots=True)
class TimeWindow:
    """The period a source is asked to cover."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if self.end <= self.start:
            raise ValueError("window end must be after start")

    @classmethod
    def around(cls, now: datetime, horizon: timedelta) -> TimeWindow:
        """Cover the horizon, plus enough past to still see events now in progress.

        An event spanning midnight has one row per day. If its first row fell out of the
        window, it would appear to start at midnight on a later day.
        """
        return cls(start=now - LOOKBACK, end=now + horizon)


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    """What a source reported.

    ``complete`` is a promise that an event missing from ``events`` really is gone
    from the source. Adapters must set it to False whenever they skipped data, saw
    stale data, or otherwise cannot make that promise: it is what makes deleting
    calendar entries safe.
    """

    source: str
    events: tuple[Event, ...]
    complete: bool = True
    warnings: tuple[str, ...] = ()


class RecordState(StrEnum):
    PENDING = "pending"  # Not yet on the calendar; creation has failed so far.
    SYNCED = "synced"  # On the calendar.
    REMOVED = "removed"  # We deleted it because it left the source.
    USER_DELETED = "user_deleted"  # Deleted remotely by the user: never re-add.
    DUPLICATE = "duplicate"  # A cross-posted copy of another event: not added separately.


@dataclass(frozen=True, slots=True)
class EventRecord:
    """What the state store remembers about one event."""

    source: str
    key: str
    state: RecordState
    remote_id: str
    calendar_id: str | None
    fingerprint: str | None
    starts_at: datetime
    ends_at: datetime
    failure_count: int = 0
    failed_fingerprint: str | None = None
    last_error: str | None = None
    duplicate_of: str | None = None


@dataclass(frozen=True, slots=True)
class RemoteEvent:
    """The parts of a remote calendar entry the sync core needs."""

    deleted: bool
    fingerprint: str | None
