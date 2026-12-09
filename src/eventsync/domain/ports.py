"""Interfaces the sync core depends on. Adapters implement these."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from eventsync.domain.models import (
    Event,
    EventRecord,
    RemoteEvent,
    SourceSnapshot,
    TimeWindow,
)


class Clock(Protocol):
    def now(self) -> datetime:
        """Return the current time as an aware datetime."""
        ...

    def sleep(self, seconds: float) -> None: ...


class EventSource(Protocol):
    """A website or feed that lists events. See docs/adding-a-source.md."""

    @property
    def id(self) -> str: ...

    def fetch(self, window: TimeWindow) -> SourceSnapshot:
        """Return the events overlapping ``window``.

        Raises:
            SourceError: nothing usable could be read. Partial data should instead
                be returned in a snapshot with ``complete=False``.
        """
        ...


class CalendarSink(Protocol):
    """A calendar that events are written to."""

    def remote_id_for(self, source: str, key: str) -> str:
        """Return the deterministic remote ID for an event."""
        ...

    def resolve_calendar(self, known_id: str | None) -> str:
        """Return the target calendar's ID, creating it on first use if configured to."""
        ...

    def create(self, calendar_id: str, remote_id: str, event: Event) -> None:
        """Insert an event. Raises ConflictError if the ID already exists."""
        ...

    def update(self, calendar_id: str, remote_id: str, event: Event) -> None:
        """Overwrite the fields this program manages, leaving the rest alone."""
        ...

    def restore(self, calendar_id: str, remote_id: str, event: Event) -> None:
        """Bring back an event this program previously deleted."""
        ...

    def delete(self, calendar_id: str, remote_id: str) -> None:
        """Delete an event. Succeeds if it is already gone."""
        ...

    def get(self, calendar_id: str, remote_id: str) -> RemoteEvent | None:
        """Return the remote event, or None if it does not exist.

        Raises:
            CalendarGoneError: the calendar itself is missing, which says nothing about
                what the user did to this event.
        """
        ...


@dataclass(frozen=True, slots=True)
class RunSummary:
    """Counts for one finished sync cycle."""

    outcome: str
    created: int = 0
    updated: int = 0
    deleted: int = 0
    failed: int = 0
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class SourceStatus:
    """Health of one source, as reported by ``eventsync status``."""

    source: str
    calendar_id: str | None
    last_attempt: datetime | None
    last_success: datetime | None
    last_error: str | None
    counts: Mapping[str, int]
    last_outcome: str | None = None
    refused: int = 0  # Events the calendar has refused, and which are still unresolved.


@dataclass(frozen=True, slots=True)
class RunRow:
    """One line of run history. ``outcome`` is None while running, or after a crash."""

    id: int
    source: str
    started_at: datetime
    finished_at: datetime | None
    outcome: str | None
    created: int = 0
    updated: int = 0
    deleted: int = 0
    failed: int = 0
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class EventRow:
    """A remembered event with what is needed to display it."""

    record: EventRecord
    title: str | None = None
    location: str | None = None
    url: str | None = None
    last_synced: datetime | None = None


class StateStore(Protocol):
    """Durable memory of what has been done. Every mutator commits before returning."""

    def records(self, source: str) -> dict[str, EventRecord]: ...

    def mark_synced(
        self, event: Event, remote_id: str, calendar_id: str, now: datetime
    ) -> None: ...

    def mark_user_deleted(
        self, event: Event, remote_id: str, calendar_id: str, now: datetime
    ) -> None: ...

    def mark_removed(self, source: str, key: str, now: datetime) -> None: ...

    def mark_deleted_remotely(self, source: str, key: str, now: datetime) -> None: ...

    def mark_duplicate(self, event: Event, duplicate_of: str, now: datetime) -> None: ...

    def record_failure(
        self,
        event: Event,
        remote_id: str,
        calendar_id: str | None,
        error: str,
        now: datetime,
    ) -> None: ...

    def touch_seen(self, source: str, keys: Iterable[str], now: datetime) -> None: ...

    def remember_details(self, events: Iterable[Event]) -> None: ...

    def calendar_id(self, source: str) -> str | None: ...

    def set_calendar_id(self, source: str, calendar_id: str) -> None: ...

    def begin_run(self, source: str, now: datetime) -> int: ...

    def finish_run(self, run_id: int, summary: RunSummary, now: datetime) -> None: ...

    def last_success(self, source: str) -> datetime | None: ...

    def status(self, source: str) -> SourceStatus: ...

    def reset(self, source: str) -> None: ...
