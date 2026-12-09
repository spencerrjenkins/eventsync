from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfoNotFoundError

import pytest

from eventsync.domain.models import AllDay, Event, Timed, TimeWindow
from tests.builders import NOW, event, timed


class TestSchedules:
    def test_all_day_rejects_empty_range(self) -> None:
        with pytest.raises(ValueError, match="end_exclusive"):
            AllDay(date(2026, 1, 2), date(2026, 1, 2))

    def test_timed_rejects_naive_datetimes(self) -> None:
        naive = datetime(2026, 1, 1, 10)
        with pytest.raises(ValueError, match="timezone-aware"):
            Timed(naive, naive + timedelta(hours=1), "UTC")

    def test_timed_rejects_end_before_start(self) -> None:
        with pytest.raises(ValueError, match="after start"):
            Timed(NOW, NOW - timedelta(hours=1), "UTC")

    def test_timed_rejects_unknown_zone(self) -> None:
        with pytest.raises(ZoneInfoNotFoundError):
            Timed(NOW, NOW + timedelta(hours=1), "Mars/Olympus_Mons")


class TestEvent:
    @pytest.mark.parametrize("field", ["key", "title"])
    def test_rejects_empty_identity(self, field: str) -> None:
        values = {"key": "1", "title": "T"} | {field: ""}
        with pytest.raises(ValueError, match="must not be empty"):
            Event(source="s", schedule=timed(), key=values["key"], title=values["title"])


class TestFingerprint:
    def test_stable_for_equal_content(self) -> None:
        assert event().fingerprint == event().fingerprint

    @pytest.mark.parametrize(
        "change",
        [
            {"title": "Other"},
            {"schedule": timed(hours_from_now=48)},
            {"description": "new"},
            {"location": "elsewhere"},
            {"url": "https://example.org/x"},
            {"canceled": True},
        ],
    )
    def test_changes_with_anything_user_visible(self, change: dict[str, object]) -> None:
        assert event(**change).fingerprint != event().fingerprint  # type: ignore[arg-type]

    def test_ignores_facets(self) -> None:
        tagged = event(facets={"tag": frozenset({"x"})})
        assert tagged.fingerprint == event().fingerprint

    def test_same_instant_in_different_offsets_is_equal(self) -> None:
        zone_a = timed()
        shifted = Timed(zone_a.start.astimezone(), zone_a.end.astimezone(), zone_a.timezone)
        assert event(schedule=zone_a).fingerprint == event(schedule=shifted).fingerprint


def test_window_rejects_inverted_range() -> None:
    with pytest.raises(ValueError, match="after start"):
        TimeWindow(NOW, NOW)
