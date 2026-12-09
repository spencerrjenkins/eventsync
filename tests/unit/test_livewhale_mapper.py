"""Mapper behavior on rows captured from the real feed."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from eventsync.domain.models import AllDay, Event, Timed
from eventsync.sources.livewhale.mapper import NO_END_NOTE, MapOptions, map_rows
from eventsync.sources.livewhale.schema import Row

OPTIONS = MapOptions(source="berkeley")
PACIFIC = ZoneInfo("America/Los_Angeles")


def rows_for(feed_rows: list[dict[str, Any]], event_id: int) -> list[Row]:
    return [Row.model_validate(r) for r in feed_rows if r["id"] == event_id]


def base_row(**overrides: Any) -> Row:
    values = {
        "id": 1,
        "title": "Talk",
        "date_ts": 1796860800,  # 2026-12-09 08:00 PST.
        "timezone": "America/Los_Angeles",
    } | overrides
    return Row.model_validate(values)


class TestRealRows:
    def test_all_day_multi_day_rows_coalesce_into_one_span(
        self, feed_rows: list[dict[str, Any]]
    ) -> None:
        rows = rows_for(feed_rows, 338945)
        assert len(rows) == 5
        event = map_rows(rows, OPTIONS)
        assert event.schedule == AllDay(date(2026, 12, 14), date(2026, 12, 19))
        assert event.key == "338945"

    def test_span_is_stable_as_daily_rows_fall_away(self, feed_rows: list[dict[str, Any]]) -> None:
        """The feed drops past days. The event must not appear to change."""
        rows = rows_for(feed_rows, 338945)
        assert map_rows(rows, OPTIONS).fingerprint == map_rows(rows[2:], OPTIONS).fingerprint

    def test_timed_span_crossing_midnight_keeps_true_times(
        self, feed_rows: list[dict[str, Any]]
    ) -> None:
        event = map_rows(rows_for(feed_rows, 339477), OPTIONS)
        assert isinstance(event.schedule, Timed)
        assert event.schedule.start.astimezone(PACIFIC).strftime("%m-%d %H:%M") == "12-15 12:00"
        assert event.schedule.end.astimezone(PACIFIC).strftime("%m-%d %H:%M") == "12-16 13:15"

    def test_series_occurrence_uses_its_own_date_not_series_start(
        self, feed_rows: list[dict[str, Any]]
    ) -> None:
        row = next(r for r in feed_rows if r["repeats"])
        event = map_rows([Row.model_validate(row)], OPTIONS)
        assert event.key == str(row["id"])
        assert isinstance(event.schedule, Timed)
        assert int(event.schedule.start.timestamp()) == row["date_ts"]
        assert int(event.schedule.end.timestamp()) == row["date2_ts"]

    def test_doubled_canceled_prefix_is_normalized(self, feed_rows: list[dict[str, Any]]) -> None:
        row = next(r for r in feed_rows if r["title"].startswith("CANCELED: CANCELED"))
        event = map_rows([Row.model_validate(row)], OPTIONS)
        assert event.canceled
        assert event.title.startswith("CANCELED: ")
        assert not event.title.startswith("CANCELED: CANCELED")

    def test_timed_event_without_end_gets_default_duration_and_a_note(
        self, feed_rows: list[dict[str, Any]]
    ) -> None:
        row = next(
            r for r in feed_rows
            if not r["is_all_day"] and not r["date2_ts"] and not r["repeats"]
        )  # fmt: skip
        event = map_rows([Row.model_validate(row)], OPTIONS)
        assert isinstance(event.schedule, Timed)
        assert event.schedule.end - event.schedule.start == timedelta(hours=1)
        assert NO_END_NOTE in event.description

    def test_markup_in_location_and_title_is_cleaned(self, feed_rows: list[dict[str, Any]]) -> None:
        for raw in feed_rows:
            event = map_rows([Row.model_validate(raw)], OPTIONS)
            for text in (event.title, event.location or "", event.url or ""):
                assert "<" not in text
                assert "&amp;" not in text

    def test_literal_null_event_type_is_dropped(self, feed_rows: list[dict[str, Any]]) -> None:
        raw = next(r for r in feed_rows if "NULL" in (r["event_types"] or []))
        event = map_rows([Row.model_validate(raw)], OPTIONS)
        assert "NULL" not in event.facets.get("event_type", frozenset())

    def test_every_fixture_row_maps(self, feed_rows: list[dict[str, Any]]) -> None:
        for raw in feed_rows:
            assert isinstance(map_rows([Row.model_validate(raw)], OPTIONS), Event)


class TestRowParsing:
    @pytest.mark.parametrize(("raw", "expected"), [(1, True), (None, False), (False, False)])
    def test_loose_booleans(self, raw: Any, expected: bool) -> None:
        assert base_row(is_all_day=raw).is_all_day is expected

    def test_numeric_cost_is_accepted(self) -> None:
        """Found by a live dry run: prices arrive as integers, 'Free' as a string."""
        assert base_row(cost=80).cost == "80"

    def test_null_lists_become_empty(self) -> None:
        assert base_row(tags=None).tags == []


class TestEdgeCases:
    def test_end_not_after_start_is_treated_as_missing(self) -> None:
        event = map_rows([base_row(date2_ts=1796860800)], OPTIONS)
        assert isinstance(event.schedule, Timed)
        assert event.schedule.end - event.schedule.start == timedelta(hours=1)

    def test_all_day_without_span_is_one_day(self) -> None:
        event = map_rows([base_row(is_all_day=1)], OPTIONS)
        assert event.schedule == AllDay(date(2026, 12, 9), date(2026, 12, 10))

    def test_any_all_day_row_makes_the_event_all_day(self) -> None:
        rows = [base_row(), base_row(date_ts=1796947200, is_all_day=1)]
        assert isinstance(map_rows(rows, OPTIONS).schedule, AllDay)

    def test_missing_title_gets_a_placeholder(self) -> None:
        assert map_rows([base_row(title="<br/>")], OPTIONS).title == "(untitled event)"

    def test_online_link_is_used_when_no_location(self) -> None:
        event = map_rows(
            [base_row(online_url="https://zoom.us/j/1?a=1&amp;b=2", online_type="Online only")],
            OPTIONS,
        )
        assert event.location == "https://zoom.us/j/1?a=1&b=2"

    def test_online_type_is_used_when_no_link(self) -> None:
        assert map_rows([base_row(online_type="Online only")], OPTIONS).location == "Online only"

    def test_description_collects_details(self) -> None:
        event = map_rows(
            [
                base_row(
                    description="<p>About</p>",
                    date2_ts=1796864400,
                    cost="Free",
                    group_title="R&amp;D",
                    online_url="https://zoom.us/j/1",
                    online_button_label="Join",
                    online_instructions="<p>Use the code</p>",
                )
            ],
            OPTIONS,
        )
        assert event.description == (
            "About\n\nCost: Free\nHosted by: R&D\nJoin: https://zoom.us/j/1\nUse the code"
        )

    def test_summary_is_used_when_no_description(self) -> None:
        event = map_rows([base_row(summary="<p>Short</p>", date2_ts=1796864400)], OPTIONS)
        assert event.description == "Short"

    def test_facets_are_cleaned_and_only_present_when_set(self) -> None:
        event = map_rows([base_row(group_title="A &amp; B", tags=["x"])], OPTIONS)
        assert event.facets == {"group": frozenset({"A & B"}), "tag": frozenset({"x"})}

    def test_timezone_from_the_feed_is_respected(self) -> None:
        event = map_rows([base_row(is_all_day=1, timezone="America/New_York")], OPTIONS)
        # 08:00 PST is 11:00 EST, which is the same date.
        assert event.schedule == AllDay(date(2026, 12, 9), date(2026, 12, 10))
