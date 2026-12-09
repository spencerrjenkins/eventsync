from __future__ import annotations

from datetime import timedelta

from eventsync.config import FilterConfig, SourceConfig
from eventsync.control.filter_preview import Decision, evaluate, facet_values
from eventsync.domain.models import EventRecord, RecordState, SourceSnapshot
from tests.builders import NOW, SOURCE, event, timed

CONFIG = SourceConfig(id=SOURCE, type="livewhale", calendar_name="Events", options={})


def record(key: str, state: RecordState, **changes: object) -> EventRecord:
    values: dict[str, object] = {
        "source": SOURCE,
        "key": key,
        "state": state,
        "remote_id": f"r{key}",
        "calendar_id": "cal",
        "fingerprint": None,
        "starts_at": NOW,
        "ends_at": NOW + timedelta(hours=1),
    }
    values.update(changes)
    return EventRecord(**values)  # type: ignore[arg-type]


def lecture(key: str, **kwargs: object) -> object:
    return event(key, facets={"event_type": frozenset({"Lecture"})}, **kwargs)  # type: ignore[arg-type]


def test_facet_values_are_counted_most_common_first() -> None:
    snapshot = SourceSnapshot(
        SOURCE,
        (
            event("1", facets={"group": frozenset({"Library", "Music"})}),
            event("2", facets={"group": frozenset({"Music"})}),
        ),
    )
    assert facet_values(snapshot) == {"group": [("Music", 2), ("Library", 1)]}


def test_rules_change_what_would_be_added() -> None:
    snapshot = SourceSnapshot(
        SOURCE,
        (lecture("1"), event("2", facets={"event_type": frozenset({"Sport"})})),  # type: ignore[arg-type]
    )
    everything = evaluate(snapshot, {}, FilterConfig(), CONFIG, NOW)
    assert everything.count(Decision.ADD) == 2
    only = evaluate(snapshot, {}, FilterConfig(include={"event_type": ["Lecture"]}), CONFIG, NOW)
    assert only.count(Decision.ADD) == 1
    assert only.count(Decision.HIDDEN) == 1


def test_every_event_gets_exactly_one_decision() -> None:
    fresh = event("new")
    synced = event("synced")
    deleted = event("deleted")
    snapshot = SourceSnapshot(SOURCE, (fresh, synced, deleted))
    records = {
        "synced": record("synced", RecordState.SYNCED, fingerprint=synced.fingerprint),
        "deleted": record("deleted", RecordState.USER_DELETED),
    }
    preview = evaluate(snapshot, records, FilterConfig(), CONFIG, NOW)
    assert sum(preview.counts.values()) == 3
    decisions = {row.event.key: row.decision for row in preview.rows}
    assert decisions == {
        "new": Decision.ADD,
        "synced": Decision.ON_CALENDAR,
        "deleted": Decision.DELETED,
    }


def test_says_when_a_filter_would_not_remove_what_is_already_there() -> None:
    synced = event("synced", facets={"event_type": frozenset({"Sport"})})
    snapshot = SourceSnapshot(SOURCE, (synced,))
    records = {"synced": record("synced", RecordState.SYNCED, fingerprint=synced.fingerprint)}
    preview = evaluate(
        snapshot, records, FilterConfig(exclude={"event_type": ["Sport"]}), CONFIG, NOW
    )
    assert preview.count(Decision.ON_CALENDAR) == 1
    assert preview.kept_though_filtered == 1


def test_agrees_with_the_planner_about_cross_posted_copies() -> None:
    one = event("a", title="Same talk", location="Hall")
    two = event("b", title="Same talk", location="Hall")
    preview = evaluate(SourceSnapshot(SOURCE, (one, two)), {}, FilterConfig(), CONFIG, NOW)
    assert preview.count(Decision.ADD) == 1
    assert preview.count(Decision.COPY) == 1


def test_past_events_and_repeatedly_refused_events_are_identified() -> None:
    over = event("over", schedule=timed(-48))
    refused = event("refused")
    records = {
        "refused": record(
            "refused",
            RecordState.PENDING,
            failure_count=5,
            failed_fingerprint=refused.fingerprint,
        )
    }
    preview = evaluate(
        SourceSnapshot(SOURCE, (over, refused)), records, FilterConfig(), CONFIG, NOW
    )
    decisions = {row.event.key: row.decision for row in preview.rows}
    assert decisions == {"over": Decision.OVER, "refused": Decision.REFUSED}
