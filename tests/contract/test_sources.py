"""Run the source contract, and prove a new source needs no change to the core."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from eventsync.domain.errors import ConfigError
from eventsync.domain.models import Event, SourceSnapshot, Timed, TimeWindow
from eventsync.domain.ports import EventSource
from eventsync.sinks.google.sink import CalendarTarget, GoogleCalendarSink
from eventsync.sources import registry
from eventsync.sources.livewhale.plugin import PLUGIN, LiveWhaleOptions
from eventsync.sources.registry import SourceContext, SourcePlugin
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support.http import HttpClient
from eventsync.support.retry import Backoff
from eventsync.sync.filters import EventFilter
from eventsync.sync.planner import Policy
from eventsync.sync.service import SyncService
from tests.contract.source_contract import EventSourceContract
from tests.fakes import FakeClock, FakeGoogleCalendar

FIXTURE = Path(__file__).parent.parent / "fixtures" / "livewhale_rows.json"


class TestLiveWhaleContract(EventSourceContract):
    def make_source(self) -> EventSource:
        rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
        served: list[bool] = []

        def handler(_request: httpx.Request) -> httpx.Response:
            # All the fixture rows arrive on the first slice, as if the rest were empty.
            data = rows if not served else []
            served.append(True)
            return httpx.Response(200, json={"meta": {"total_pages": 1}, "data": data})

        clock = FakeClock()
        http = HttpClient(clock, transport=httpx.MockTransport(handler), min_interval=0)
        context = SourceContext("berkeley", http, clock)
        options = LiveWhaleOptions(base_url="https://events.example.edu")  # type: ignore[arg-type]
        return PLUGIN.build(options, context)


class TestLiveWhaleEmptyFeed:
    def test_empty_feed_is_reported_incomplete(self) -> None:
        """Nothing at all on a busy site must never read as 'everything was removed'."""
        clock = FakeClock()
        handler = httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"meta": {"total_pages": 1}, "data": []})
        )
        http = HttpClient(clock, transport=handler, min_interval=0)
        options = LiveWhaleOptions(base_url="https://events.example.edu")  # type: ignore[arg-type]
        source = PLUGIN.build(options, SourceContext("b", http, clock))
        now = datetime(2026, 12, 9, tzinfo=UTC)
        snapshot = source.fetch(TimeWindow(now, now + timedelta(days=1)))
        assert not snapshot.complete


class TestLiveWhaleBadEvent:
    def test_one_unmappable_event_does_not_lose_the_others(self) -> None:
        good = {"id": 1, "title": "Good", "date_ts": 1796860800, "timezone": "UTC"}
        bad = {"id": 2, "title": "Bad", "date_ts": 1796860800, "timezone": "Mars/Olympus"}
        served: list[bool] = []

        def handler(_request: httpx.Request) -> httpx.Response:
            data = [good, bad] if not served else []
            served.append(True)
            return httpx.Response(200, json={"meta": {"total_pages": 1}, "data": data})

        clock = FakeClock()
        http = HttpClient(clock, transport=httpx.MockTransport(handler), min_interval=0)
        options = LiveWhaleOptions(base_url="https://events.example.edu")  # type: ignore[arg-type]
        source = PLUGIN.build(options, SourceContext("b", http, clock))
        now = datetime(2026, 12, 9, tzinfo=UTC)
        snapshot = source.fetch(TimeWindow(now, now + timedelta(days=1)))
        assert [e.key for e in snapshot.events] == ["1"]
        assert not snapshot.complete
        assert "event 2 skipped" in snapshot.warnings[0]


class ToyOptions(BaseModel):
    title: str


class ToySource:
    """A complete source in a few lines: what a new website adapter amounts to."""

    def __init__(self, source_id: str, title: str) -> None:
        self._id = source_id
        self._title = title

    @property
    def id(self) -> str:
        return self._id

    def fetch(self, window: TimeWindow) -> SourceSnapshot:
        start = window.start + timedelta(days=14)
        schedule = Timed(start, start + timedelta(hours=1), "UTC")
        event = Event(self._id, "only", self._title, schedule)
        return SourceSnapshot(self._id, (event,))


TOY_PLUGIN = SourcePlugin(
    options_model=ToyOptions,
    build=lambda options, context: ToySource(context.source_id, options.title),
)


class TestToyContract(EventSourceContract):
    def make_source(self) -> EventSource:
        return ToySource("toy", "Hello")


def test_new_source_syncs_end_to_end_without_touching_the_core(tmp_path: Path) -> None:
    clock = FakeClock()
    google = FakeGoogleCalendar()
    store = SqliteStateStore(tmp_path / "s.sqlite3")
    target = CalendarTarget(name="Toy")
    service = SyncService(
        ToySource("toy", "Hello"),
        lambda: GoogleCalendarSink(
            google.service(), target, sleep=clock.sleep, backoff=Backoff(attempts=1)
        ),
        store,
        clock,
        horizon=timedelta(days=30),
        policy=Policy(),
        event_filter=EventFilter.build(),
    )
    assert service.run().created == 1
    assert service.run().created == 0
    calendar_id = next(iter(google.calendars))
    assert [e["summary"] for e in google.live_events(calendar_id).values()] == ["Hello"]
    store.close()


class _FakeEntryPoint:
    def __init__(self, name: str, value: Any) -> None:
        self.name = name
        self._value = value

    def load(self) -> Any:
        return self._value


class TestRegistry:
    def patch(self, monkeypatch: pytest.MonkeyPatch, points: Sequence[_FakeEntryPoint]) -> None:
        def fake(*, group: str, name: str | None = None) -> list[_FakeEntryPoint]:
            assert group == registry.ENTRY_POINT_GROUP
            return [p for p in points if name is None or p.name == name]

        monkeypatch.setattr(registry, "entry_points", fake)

    def test_livewhale_is_registered_through_package_metadata(self) -> None:
        assert "livewhale" in registry.available_types()
        assert registry.load_plugin("livewhale") is PLUGIN

    def test_new_type_is_found_by_entry_point_alone(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.patch(monkeypatch, [_FakeEntryPoint("toy", TOY_PLUGIN)])
        assert registry.load_plugin("toy") is TOY_PLUGIN

    def test_unknown_type_lists_the_alternatives(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.patch(monkeypatch, [_FakeEntryPoint("toy", TOY_PLUGIN)])
        with pytest.raises(ConfigError, match=r"unknown source type 'nope' \(available: toy\)"):
            registry.load_plugin("nope")

    def test_wrong_object_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.patch(monkeypatch, [_FakeEntryPoint("bad", object())])
        with pytest.raises(ConfigError, match="not a SourcePlugin"):
            registry.load_plugin("bad")
