from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from eventsync.domain.models import Event, EventRecord, RecordState, SourceSnapshot
from eventsync.sync.filters import EventFilter
from eventsync.sync.planner import ActionKind, Plan, Policy, build_plan
from tests.builders import NOW, SOURCE, event, record, records_for, snapshot, timed

NO_FILTER = EventFilter.build()
DELETING = Policy(on_removed="delete")


def duplicate_record(copy: Event, canonical: str) -> EventRecord:
    return replace(record(copy, RecordState.DUPLICATE, fingerprint=""), duplicate_of=canonical)


def plan(
    snap: SourceSnapshot,
    records: dict[str, EventRecord] | None = None,
    *,
    policy: Policy | None = None,
    event_filter: EventFilter = NO_FILTER,
) -> Plan:
    return build_plan(snap, records or {}, event_filter, policy or Policy(), NOW)


def kinds(result: Plan) -> list[tuple[ActionKind, str]]:
    return [(a.kind, a.key) for a in result.actions]


class TestCreation:
    def test_new_event_is_created(self) -> None:
        assert kinds(plan(snapshot(event("a")))) == [(ActionKind.CREATE, "a")]

    def test_unchanged_event_needs_nothing(self) -> None:
        e = event("a")
        assert plan(snapshot(e), records_for([e])).actions == ()

    def test_pending_event_is_retried(self) -> None:
        e = event("a")
        records = {"a": record(e, RecordState.PENDING, failure_count=1)}
        assert kinds(plan(snapshot(e), records)) == [(ActionKind.CREATE, "a")]

    def test_filtered_event_is_counted_and_skipped(self) -> None:
        rule = EventFilter.build(title_exclude=["skip"])
        result = plan(snapshot(event("a", title="skip me")), event_filter=rule)
        assert result.actions == ()
        assert result.filtered_out == 1


class TestChanges:
    def test_changed_event_is_updated(self) -> None:
        old = event("a", title="Old")
        new = event("a", title="New")
        assert kinds(plan(snapshot(new), records_for([old]))) == [(ActionKind.UPDATE, "a")]

    def test_filter_does_not_stop_updates_to_existing_events(self) -> None:
        old = event("a", title="skip old")
        new = event("a", title="skip new")
        rule = EventFilter.build(title_exclude=["skip"])
        assert kinds(plan(snapshot(new), records_for([old]), event_filter=rule)) == [
            (ActionKind.UPDATE, "a")
        ]

    def test_user_deleted_event_is_never_touched(self) -> None:
        old = event("a", title="Old")
        records = {"a": record(old, RecordState.USER_DELETED)}
        assert plan(snapshot(event("a", title="New")), records).actions == ()

    def test_removed_event_that_returns_is_restored(self) -> None:
        e = event("a")
        records = {"a": record(e, RecordState.REMOVED)}
        assert kinds(plan(snapshot(e), records)) == [(ActionKind.RESTORE, "a")]


class TestRetryLimit:
    def test_gives_up_after_max_attempts_on_same_content(self) -> None:
        e = event("a")
        records = {
            "a": record(e, RecordState.PENDING, failure_count=5, failed_fingerprint=e.fingerprint)
        }
        result = plan(snapshot(e), records)
        assert result.actions == ()
        assert result.gave_up == 1

    def test_retries_again_once_the_event_changes(self) -> None:
        e = event("a")
        records = {"a": record(e, RecordState.PENDING, failure_count=5, failed_fingerprint="old")}
        assert kinds(plan(snapshot(e), records)) == [(ActionKind.CREATE, "a")]


class TestRemovals:
    def future_records(self, count: int) -> dict[str, EventRecord]:
        return records_for([event(str(i)) for i in range(count)])

    def test_keep_policy_never_deletes(self) -> None:
        assert plan(snapshot(), self.future_records(1)).actions == ()

    def test_missing_future_event_is_deleted_under_delete_policy(self) -> None:
        records = self.future_records(10)
        present = [event(str(i)) for i in range(9)]
        assert kinds(plan(snapshot(*present), records, policy=DELETING)) == [
            (ActionKind.DELETE, "9")
        ]

    def test_past_events_are_never_deleted(self) -> None:
        # Enough present events that the mass-removal guard is not what prevents the delete.
        present = [event(str(i)) for i in range(9)]
        past = event("old", schedule=timed(hours_from_now=-48))
        result = plan(snapshot(*present), records_for([*present, past]), policy=DELETING)
        assert result.actions == ()
        assert result.removals_blocked == 0

    def test_incomplete_snapshot_never_deletes(self) -> None:
        records = self.future_records(10)
        present = [event(str(i)) for i in range(9)]
        snap = snapshot(*present, complete=False)
        assert plan(snap, records, policy=DELETING).actions == ()

    def test_mass_disappearance_is_blocked(self) -> None:
        result = plan(snapshot(event("0")), self.future_records(10), policy=DELETING)
        assert result.actions == ()
        assert result.removals_blocked == 9

    def test_removal_exactly_at_threshold_is_allowed(self) -> None:
        records = self.future_records(10)
        present = [event(str(i)) for i in range(8)]
        assert len(plan(snapshot(*present), records, policy=DELETING).actions) == 2

    def test_filtered_event_still_in_source_is_not_deleted(self) -> None:
        """Narrowing a filter must not remove anything already added."""
        e = event("a")
        rule = EventFilter.build(title_exclude=["Event"])
        result = plan(snapshot(e), records_for([e]), policy=DELETING, event_filter=rule)
        assert result.actions == ()

    def test_collapsed_copy_still_counts_as_present(self) -> None:
        tracked = event("b", title="Same", location="Hall")
        copy = event("a", title="Same", location="Hall")
        result = plan(snapshot(copy, tracked), records_for([tracked]), policy=DELETING)
        assert result.actions == ()


class TestCollapse:
    def test_keeps_lowest_key_of_identical_copies(self) -> None:
        copies = [event(k, title="Talk", location="Hall") for k in ("9", "3", "5")]
        result = plan(snapshot(*copies))
        assert kinds(result) == [(ActionKind.CREATE, "3")]
        assert result.collapsed == 2

    @pytest.mark.parametrize(
        "other",
        [
            {"title": "Different", "location": "Hall"},
            {"title": "Talk", "location": "Other Room"},
            {"title": "Talk", "location": "Hall", "schedule": timed(hours_from_now=50)},
        ],
    )
    def test_any_difference_keeps_both(self, other: dict[str, object]) -> None:
        first = event("1", title="Talk", location="Hall")
        second = event("2", **other)  # type: ignore[arg-type]
        assert len(plan(snapshot(first, second)).actions) == 2

    def test_events_without_location_are_not_collapsed(self) -> None:
        assert len(plan(snapshot(event("1", title="T"), event("2", title="T"))).actions) == 2

    def test_tracked_copy_wins_so_a_new_duplicate_adds_nothing(self) -> None:
        tracked = event("9", title="Talk", location="Hall")
        new_lower_key = event("1", title="Talk", location="Hall")
        assert plan(snapshot(new_lower_key, tracked), records_for([tracked])).actions == ()

    def test_prefers_a_copy_the_filter_accepts(self) -> None:
        """Cross-posted by two groups, with a filter wanting only one: must not be lost."""
        rejected = event("1", title="Talk", location="Hall", facets={"group": frozenset({"A"})})
        wanted = event("2", title="Talk", location="Hall", facets={"group": frozenset({"B"})})
        rule = EventFilter.build(include={"group": ["B"]})
        result = plan(snapshot(rejected, wanted), event_filter=rule)
        assert kinds(result) == [(ActionKind.CREATE, "2")]

    def test_all_copies_filtered_counts_one_filtered_event(self) -> None:
        copies = [event(k, title="Talk", location="Hall") for k in ("1", "2")]
        rule = EventFilter.build(title_exclude=["Talk"])
        result = plan(snapshot(*copies), event_filter=rule)
        assert (result.actions, result.filtered_out, result.collapsed) == ((), 1, 1)

    def test_can_be_disabled(self) -> None:
        copies = [event(k, title="Talk", location="Hall") for k in ("1", "2")]
        policy = Policy(collapse_duplicates=False)
        assert len(plan(snapshot(*copies), policy=policy).actions) == 2


class TestDurableCollapse:
    """A suppressed copy is remembered, so differing for one cycle cannot split the pair."""

    def test_plan_reports_which_copy_to_remember(self) -> None:
        copies = [event(k, title="Talk", location="Hall") for k in ("1", "2")]
        result = plan(snapshot(*copies))
        assert [(e.key, canonical) for e, canonical in result.duplicates] == [("2", "1")]

    def test_remembered_copy_stays_suppressed_when_it_stops_matching(self) -> None:
        original = event("1", title="Edited", location="Hall")
        copy = event("2", title="Talk", location="Hall")
        records = {
            "1": record(event("1", title="Talk", location="Hall")),
            "2": duplicate_record(copy, "1"),
        }
        assert kinds(plan(snapshot(original, copy), records)) == [(ActionKind.UPDATE, "1")]

    def test_copy_is_promoted_once_the_original_is_really_gone(self) -> None:
        copy = event("2", title="Talk", location="Hall")
        records = {"2": duplicate_record(copy, "1")}
        assert kinds(plan(snapshot(copy), records)) == [(ActionKind.CREATE, "2")]

    def test_copy_is_not_promoted_on_an_incomplete_snapshot(self) -> None:
        copy = event("2", title="Talk", location="Hall")
        records = {"2": duplicate_record(copy, "1")}
        assert plan(snapshot(copy, complete=False), records).actions == ()

    def test_deleting_the_original_also_keeps_the_copy_away(self) -> None:
        original = event("1", title="Talk", location="Hall")
        copy = event("2", title="Talk", location="Hall")
        records = {
            "1": record(original, RecordState.USER_DELETED),
            "2": duplicate_record(copy, "1"),
        }
        assert plan(snapshot(original, copy), records).actions == ()

    def test_all_filtered_copies_are_not_remembered(self) -> None:
        """Nothing was added, so loosening the filter later must still be able to add one."""
        copies = [event(k, title="Talk", location="Hall") for k in ("1", "2")]
        rule = EventFilter.build(title_exclude=["Talk"])
        assert plan(snapshot(*copies), event_filter=rule).duplicates == ()


class TestPastEvents:
    def test_events_already_over_are_not_added(self) -> None:
        over = event("a", schedule=timed(hours_from_now=-48))
        result = plan(snapshot(over))
        assert (result.actions, result.past) == ((), 1)

    def test_events_already_over_are_not_rewritten(self) -> None:
        old = event("a", title="Old", schedule=timed(hours_from_now=-48))
        new = event("a", title="New", schedule=timed(hours_from_now=-48))
        assert plan(snapshot(new), records_for([old])).actions == ()

    def test_event_in_progress_is_still_added(self) -> None:
        running = event("a", schedule=timed(hours_from_now=-1, duration_hours=2))
        assert kinds(plan(snapshot(running))) == [(ActionKind.CREATE, "a")]


class TestCoverage:
    def test_events_beyond_the_covered_window_are_not_treated_as_removed(self) -> None:
        """Lowering horizon_days must not delete everything past the new horizon."""
        near = [event(str(i)) for i in range(9)]
        far = event("far", schedule=timed(hours_from_now=24 * 300))
        records = records_for([*near, far])
        result = build_plan(
            snapshot(*near), records, NO_FILTER, DELETING, NOW,
            covered_until=NOW + timedelta(days=30),
        )  # fmt: skip
        assert result.actions == ()


class TestOrdering:
    def test_deletes_then_updates_then_creates_soonest_first(self) -> None:
        keep = [event(f"keep{i}") for i in range(9)]
        gone = event("gone")
        changed_old = event("chg", title="Old")
        changed_new = event("chg", title="New")
        later = event("later", schedule=timed(hours_from_now=100))
        sooner = event("sooner", schedule=timed(hours_from_now=2))
        records = records_for([*keep, gone, changed_old])
        policy = replace(DELETING, max_removal_fraction=0.5)
        result = plan(snapshot(*keep, changed_new, later, sooner), records, policy=policy)
        assert kinds(result) == [
            (ActionKind.DELETE, "gone"),
            (ActionKind.UPDATE, "chg"),
            (ActionKind.CREATE, "sooner"),
            (ActionKind.CREATE, "later"),
        ]


def apply_plan(result: Plan, records: dict[str, EventRecord]) -> None:
    """Do what a successful run would do to the records."""
    for action in result.actions:
        if action.kind is ActionKind.DELETE:
            assert action.record is not None
            records[action.key] = replace(action.record, state=RecordState.REMOVED)
        else:
            assert action.event is not None
            records[action.key] = record(action.event)


_feed = st.lists(
    st.builds(
        lambda key, title, hours, location: event(
            str(key),
            title=f"T{title}",
            schedule=timed(hours_from_now=hours),
            location=location,
        ),
        key=st.integers(0, 30),
        title=st.integers(0, 3),
        hours=st.integers(-72, 72),
        location=st.sampled_from([None, "Hall"]),
    ),
    max_size=25,
    unique_by=lambda e: e.key,
)


class TestProperties:
    @given(feed=_feed, on_removed=st.sampled_from(["keep", "delete"]))
    @settings(max_examples=150)
    def test_applying_a_plan_converges_immediately(
        self, feed: list[Event], on_removed: str
    ) -> None:
        """After a successful run, the same feed must require no further work."""
        policy = Policy(on_removed=on_removed)  # type: ignore[arg-type]
        records: dict[str, EventRecord] = {}
        snap = SourceSnapshot(SOURCE, tuple(feed))
        apply_plan(build_plan(snap, records, NO_FILTER, policy, NOW), records)
        assert build_plan(snap, records, NO_FILTER, policy, NOW).actions == ()

    @given(
        sequence=st.lists(_feed, min_size=1, max_size=5),
        on_removed=st.sampled_from(["keep", "delete"]),
    )
    @settings(max_examples=100)
    def test_any_feed_sequence_converges_and_never_breaks_invariants(
        self, sequence: list[list[Event]], on_removed: str
    ) -> None:
        policy = Policy(
            on_removed=on_removed,  # type: ignore[arg-type]
            max_removal_fraction=1.0,
        )
        records: dict[str, EventRecord] = {}
        for feed in sequence:
            snap = SourceSnapshot(SOURCE, tuple(feed))
            result = build_plan(snap, records, NO_FILTER, policy, NOW)
            present = {e.key for e in feed}
            for action in result.actions:
                if action.kind is ActionKind.DELETE:
                    assert action.key not in present
                    assert action.record is not None
                    assert action.record.ends_at > NOW
            apply_plan(result, records)
            assert build_plan(snap, records, NO_FILTER, policy, NOW).actions == ()

    @given(feed=_feed)
    def test_user_deleted_events_are_never_acted_on(self, feed: list[Event]) -> None:
        records = {e.key: record(e, RecordState.USER_DELETED) for e in feed}
        snap = SourceSnapshot(SOURCE, tuple(feed))
        assert build_plan(snap, records, NO_FILTER, DELETING, NOW).actions == ()


def test_removal_window_uses_end_time_not_start() -> None:
    running = event("a", schedule=timed(hours_from_now=-1, duration_hours=2))
    others = [event(str(i)) for i in range(9)]
    records = records_for([running, *others])
    result = plan(snapshot(*others), records, policy=DELETING)
    assert kinds(result) == [(ActionKind.DELETE, "a")]
    assert running.ends_at - NOW == timedelta(hours=1)
