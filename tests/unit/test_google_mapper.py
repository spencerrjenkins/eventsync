from __future__ import annotations

import re

from hypothesis import given
from hypothesis import strategies as st

from eventsync.sinks.google import mapper
from tests.builders import all_day, event, timed


class TestRemoteId:
    def test_is_deterministic(self) -> None:
        assert mapper.remote_id("s", "k") == mapper.remote_id("s", "k")

    def test_differs_by_source_and_key(self) -> None:
        assert mapper.remote_id("a", "k") != mapper.remote_id("b", "k")
        assert mapper.remote_id("s", "a") != mapper.remote_id("s", "b")

    def test_known_value_never_changes(self) -> None:
        """Changing this would orphan every event on every existing calendar."""
        assert mapper.remote_id("berkeley", "338945") == "6c36f23f098850718f0a63b2411a755e"

    @given(source=st.text(min_size=1), key=st.text(min_size=1))
    def test_always_meets_google_id_rules(self, source: str, key: str) -> None:
        assert re.fullmatch(r"[a-v0-9]{5,1024}", mapper.remote_id(source, key))


class TestCreateBody:
    def test_cannot_disturb_the_rest_of_the_calendar(self) -> None:
        body = mapper.create_body(event(), "abcde")
        assert body["transparency"] == "transparent"
        assert body["reminders"] == {"useDefault": False, "overrides": []}
        assert "attendees" not in body

    def test_omits_empty_fields(self) -> None:
        assert "location" not in mapper.create_body(event(location=None), "abcde")

    def test_timed_event_uses_local_time_with_zone(self) -> None:
        body = mapper.create_body(event(schedule=timed()), "abcde")
        assert body["start"]["timeZone"] == "America/Los_Angeles"
        assert body["start"]["dateTime"].endswith("-08:00")

    def test_all_day_event_uses_dates(self) -> None:
        body = mapper.create_body(event(schedule=all_day(days=3)), "abcde")
        assert body["start"] == {"date": "2026-12-20"}
        assert body["end"] == {"date": "2026-12-23"}

    def test_records_where_the_event_came_from(self) -> None:
        e = event("k")
        private = mapper.create_body(e, "abcde")["extendedProperties"]["private"]
        assert private[mapper.PROP_KEY] == "k"
        assert private[mapper.PROP_FINGERPRINT] == e.fingerprint

    def test_only_web_urls_become_a_source_link(self) -> None:
        good = mapper.create_body(event(url="https://e.org/a"), "abcde")
        bad = mapper.create_body(event(url="javascript:alert(1)"), "abcde")
        assert good["source"]["url"] == "https://e.org/a"
        assert "source" not in bad


class TestPatchBody:
    def test_leaves_user_controlled_fields_alone(self) -> None:
        body = mapper.patch_body(event())
        assert not {"reminders", "transparency", "id", "colorId"} & body.keys()

    def test_clears_stale_fields_when_changing_to_all_day(self) -> None:
        """PATCH merges objects, so a leftover dateTime would conflict with date."""
        body = mapper.patch_body(event(schedule=all_day()))
        assert body["start"]["dateTime"] is None
        assert body["start"]["timeZone"] is None

    def test_clears_stale_fields_when_changing_to_timed(self) -> None:
        assert mapper.patch_body(event(schedule=timed()))["start"]["date"] is None


class TestDescription:
    def test_includes_event_page(self) -> None:
        body = mapper.create_body(event(description="Hi", url="https://e.org/a"), "abcde")
        assert body["description"] == "Hi\n\nEvent page: https://e.org/a"

    def test_long_text_is_truncated_but_keeps_the_link(self) -> None:
        body = mapper.create_body(event(description="x" * 20000, url="https://e.org/a"), "abcde")
        text = body["description"]
        assert len(text) <= mapper.MAX_DESCRIPTION_CHARS
        assert text.endswith("https://e.org/a")
        assert "…" in text


def test_fingerprint_of_handles_foreign_events() -> None:
    assert mapper.fingerprint_of({}) is None
    assert mapper.fingerprint_of({"extendedProperties": {"private": {}}}) is None
