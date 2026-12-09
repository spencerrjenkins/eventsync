"""Rules every ``EventSource`` must follow. A new adapter's test subclasses this.

See docs/adding-a-source.md.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from eventsync.domain.models import TimeWindow
from eventsync.domain.ports import EventSource

WINDOW = TimeWindow(
    datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=60)
)


class EventSourceContract:
    def make_source(self) -> EventSource:
        raise NotImplementedError

    def test_snapshot_names_the_source(self) -> None:
        source = self.make_source()
        assert source.fetch(WINDOW).source == source.id

    def test_returns_events_tagged_with_the_source(self) -> None:
        source = self.make_source()
        snapshot = source.fetch(WINDOW)
        assert snapshot.events, "the fixture should produce at least one event"
        assert {event.source for event in snapshot.events} == {source.id}

    def test_keys_are_unique(self) -> None:
        keys = [event.key for event in self.make_source().fetch(WINDOW).events]
        assert len(keys) == len(set(keys))

    def test_fetching_twice_gives_identical_events(self) -> None:
        """Otherwise every cycle would rewrite every event."""
        first = self.make_source().fetch(WINDOW).events
        second = self.make_source().fetch(WINDOW).events
        assert {e.key: e.fingerprint for e in first} == {e.key: e.fingerprint for e in second}

    def test_incomplete_snapshots_explain_themselves(self) -> None:
        snapshot = self.make_source().fetch(WINDOW)
        assert snapshot.complete or snapshot.warnings
