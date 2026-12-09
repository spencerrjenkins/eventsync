"""Checks against the real site. Run with ``pytest -m live``. They need no credentials.

These detect the site changing underneath the observations in DESIGN section 2.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest

from eventsync.domain.models import SourceSnapshot, TimeWindow
from eventsync.sinks.google import mapper
from eventsync.sources.livewhale.plugin import PLUGIN, LiveWhaleOptions
from eventsync.sources.registry import SourceContext
from eventsync.support.clock import SystemClock
from eventsync.support.http import HttpClient
from eventsync.sync.filters import EventFilter
from eventsync.sync.planner import Policy, build_plan

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def snapshot() -> Iterator[SourceSnapshot]:
    clock = SystemClock()
    http = HttpClient(clock)
    options = LiveWhaleOptions(base_url="https://events.berkeley.edu")  # type: ignore[arg-type]
    source = PLUGIN.build(options, SourceContext("berkeley", http, clock))
    yield source.fetch(TimeWindow.around(clock.now(), timedelta(days=365)))
    http.close()


def test_feed_is_complete_and_parses_cleanly(snapshot: SourceSnapshot) -> None:
    assert snapshot.complete, snapshot.warnings[:5]


def test_feed_has_a_plausible_number_of_events(snapshot: SourceSnapshot) -> None:
    assert len(snapshot.events) > 200


def test_slicing_beats_the_default_truncation(snapshot: SourceSnapshot) -> None:
    """If this fails, the default query may have stopped truncating."""
    assert len(snapshot.events) > 1000


def test_every_event_maps_to_a_valid_google_body(snapshot: SourceSnapshot) -> None:
    for event in snapshot.events:
        body = mapper.create_body(event, mapper.remote_id("berkeley", event.key))
        assert body["summary"]
        assert body["start"]
        assert body["end"]
        assert len(body["description"]) <= mapper.MAX_DESCRIPTION_CHARS


def test_events_contain_no_stray_markup(snapshot: SourceSnapshot) -> None:
    for event in snapshot.events:
        assert "<" not in event.title
        assert "&amp;" not in event.title


def test_multi_day_events_coalesce_into_single_entries(snapshot: SourceSnapshot) -> None:
    """Without coalescing, one exhibit would appear as about 180 calendar entries."""
    keys = [event.key for event in snapshot.events]
    assert len(keys) == len(set(keys))
    longest = max(snapshot.events, key=lambda e: e.ends_at - e.starts_at)
    assert longest.ends_at - longest.starts_at > timedelta(days=30)


def test_planning_against_empty_state_creates_events(snapshot: SourceSnapshot) -> None:
    plan = build_plan(snapshot, {}, EventFilter.build(), Policy(), SystemClock().now())
    assert len(plan.actions) > 1000
