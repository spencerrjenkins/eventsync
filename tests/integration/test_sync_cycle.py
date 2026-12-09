"""Real SQLite, the real sink and Google client, and a fake server: DESIGN section 11."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from eventsync.domain.errors import (
    AuthError,
    CalendarGoneError,
    ConflictError,
    RateLimitedError,
    SinkUnavailableError,
    SourceUnavailableError,
)
from eventsync.domain.models import Event, RecordState, SourceSnapshot, TimeWindow
from eventsync.sinks.google.mapper import remote_id
from eventsync.sinks.google.sink import CalendarTarget, GoogleCalendarSink
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support.retry import Backoff
from eventsync.sync.filters import EventFilter
from eventsync.sync.planner import Policy
from eventsync.sync.service import PARTIAL, SUCCESS, SyncReport, SyncService
from tests.builders import SOURCE, event, timed
from tests.fakes import FakeClock, FakeGoogleCalendar


class ScriptedSource:
    def __init__(self, *events: Event) -> None:
        self.events = list(events)
        self.complete = True
        self.error: Exception | None = None

    @property
    def id(self) -> str:
        return SOURCE

    def fetch(self, window: TimeWindow) -> SourceSnapshot:
        if self.error:
            raise self.error
        warnings = () if self.complete else ("partial data",)
        return SourceSnapshot(SOURCE, tuple(self.events), self.complete, warnings)


@dataclass
class World:
    google: FakeGoogleCalendar
    store: SqliteStateStore
    clock: FakeClock
    source: ScriptedSource
    make: Callable[..., SyncService]

    def run(self, *, limit: int | None = None) -> SyncReport:
        return self.make().run(limit=limit)

    @property
    def calendar(self) -> str:
        calendar_id = self.store.calendar_id(SOURCE)
        assert calendar_id
        return calendar_id

    @property
    def live(self) -> dict[str, dict[str, object]]:
        return self.google.live_events(self.calendar)

    def state_of(self, key: str) -> RecordState:
        return self.store.records(SOURCE)[key].state


@pytest.fixture
def world(
    google: FakeGoogleCalendar, store: SqliteStateStore, clock: FakeClock, tmp_path: Path
) -> World:
    source = ScriptedSource()

    def make(
        *,
        policy: Policy | None = None,
        target: CalendarTarget | None = None,
        sync_store: SqliteStateStore | None = None,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> SyncService:
        return SyncService(
            source,
            lambda: GoogleCalendarSink(
                google.service(),
                target or CalendarTarget(name="Events"),
                sleep=clock.sleep,
                backoff=Backoff(attempts=2, jitter_seconds=0),
            ),
            sync_store or store,
            clock,
            horizon=timedelta(days=30),
            policy=policy or Policy(),
            event_filter=EventFilter.build(title_exclude=["^filtered"]),
            should_stop=should_stop,
        )

    return World(google, store, clock, source, make)


class TestAdding:
    def test_first_run_adds_everything_to_a_new_calendar(self, world: World) -> None:
        world.source.events = [event("a"), event("b")]
        report = world.run()
        assert (report.outcome, report.created) == (SUCCESS, 2)
        assert len(world.live) == 2
        assert world.google.calendars[world.calendar]["summary"] == "Events"

    def test_second_run_adds_nothing_and_writes_nothing(self, world: World) -> None:
        world.source.events = [event("a")]
        world.run()
        before = list(world.google.requests)
        report = world.run()
        assert report.created == 0
        assert world.google.requests == before

    def test_only_the_new_event_is_added_later(self, world: World) -> None:
        world.source.events = [event("a")]
        world.run()
        world.source.events.append(event("b"))
        assert world.run().created == 1
        assert len(world.live) == 2

    def test_calendar_is_not_created_when_there_is_nothing_to_do(self, world: World) -> None:
        world.source.events = [event("a", title="filtered out")]
        world.run()
        assert world.google.calendars == {}

    def test_writes_are_throttled(self, world: World) -> None:
        world.source.events = [event(str(i)) for i in range(4)]
        world.run()
        assert world.clock.sleeps == [0.5, 0.5, 0.5]

    def test_limit_applies_soonest_first_and_is_resumable(self, world: World) -> None:
        late = event("late", schedule=timed(hours_from_now=100))
        soon = event("soon", schedule=timed(hours_from_now=1))
        world.source.events = [late, soon]
        report = world.run(limit=1)
        assert (report.outcome, report.created) == (PARTIAL, 1)
        assert set(world.store.records(SOURCE)) == {"soon"}
        assert world.run().created == 1


class TestUpdates:
    def test_source_change_updates_the_same_entry(self, world: World) -> None:
        world.source.events = [event("a", title="Old")]
        world.run()
        world.source.events = [event("a", title="New")]
        report = world.run()
        assert report.updated == 1
        assert [e["summary"] for e in world.live.values()] == ["New"]

    def test_user_customizations_survive_an_update(self, world: World) -> None:
        world.source.events = [event("a", title="Old")]
        world.run()
        rid = remote_id(SOURCE, "a")
        world.google.events[world.calendar][rid]["colorId"] = "7"
        world.source.events = [event("a", title="New")]
        world.run()
        assert world.live[rid]["colorId"] == "7"

    def test_canceled_event_stays_visible_and_marked(self, world: World) -> None:
        world.source.events = [event("a", title="Talk")]
        world.run()
        world.source.events = [event("a", title="CANCELED: Talk", canceled=True)]
        world.run()
        assert [e["summary"] for e in world.live.values()] == ["CANCELED: Talk"]


class TestUserDeletion:
    def test_deleted_event_is_not_resurrected_by_a_source_change(self, world: World) -> None:
        world.source.events = [event("a", title="Old")]
        world.run()
        world.google.user_deletes(world.calendar, remote_id(SOURCE, "a"))
        world.source.events = [event("a", title="New")]
        report = world.run()
        assert report.user_deleted == 1
        assert world.live == {}
        assert world.state_of("a") is RecordState.USER_DELETED

    def test_it_stays_deleted_from_then_on(self, world: World) -> None:
        world.source.events = [event("a", title="Old")]
        world.run()
        world.google.user_deletes(world.calendar, remote_id(SOURCE, "a"))
        world.source.events = [event("a", title="New")]
        world.run()
        world.source.events = [event("a", title="Newer")]
        before = list(world.google.requests)
        world.run()
        assert [r for r in world.google.requests if r not in before] == []
        assert world.live == {}

    def test_unchanged_deleted_event_is_left_alone(self, world: World) -> None:
        world.source.events = [event("a")]
        world.run()
        world.google.user_deletes(world.calendar, remote_id(SOURCE, "a"))
        world.run()
        assert world.live == {}


class _Crash(BaseException):
    """Simulates the process dying; not catchable as an ordinary error."""


class TestCrashSafety:
    def test_crash_between_insert_and_commit_causes_no_duplicate(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        world.source.events = [event("a")]
        original = world.store.mark_synced

        def crash(*_args: object, **_kwargs: object) -> None:
            raise _Crash

        monkeypatch.setattr(world.store, "mark_synced", crash)
        with pytest.raises(_Crash):
            world.run()
        assert len(world.live) == 1
        assert world.store.records(SOURCE) == {}

        monkeypatch.setattr(world.store, "mark_synced", original)
        report = world.run()
        assert report.outcome == SUCCESS
        assert len(world.live) == 1
        assert world.state_of("a") is RecordState.SYNCED

    def test_lost_response_after_successful_insert_causes_no_duplicate(self, world: World) -> None:
        """The insert lands, the reply is lost, and the retry gets a conflict."""
        world.source.events = [event("a")]
        world.run(limit=1)
        world.store.reset(SOURCE)
        world.store.set_calendar_id(SOURCE, next(iter(world.google.calendars)))
        report = world.run()
        assert report.created == 0
        assert len(world.live) == 1

    def test_lost_state_with_known_calendar_is_fully_rebuilt(self, world: World) -> None:
        world.source.events = [event(str(i)) for i in range(5)]
        world.run()
        calendar = world.calendar
        world.store.reset(SOURCE)
        world.store.set_calendar_id(SOURCE, calendar)
        report = world.run()
        assert report.created == 0
        assert len(world.google.live_events(calendar)) == 5
        assert len(world.store.records(SOURCE)) == 5

    def test_adoption_applies_changes_made_while_state_was_lost(self, world: World) -> None:
        world.source.events = [event("a", title="Old")]
        world.run()
        calendar = world.calendar
        world.store.reset(SOURCE)
        world.store.set_calendar_id(SOURCE, calendar)
        world.source.events = [event("a", title="New")]
        report = world.run()
        assert report.updated == 1
        assert [e["summary"] for e in world.google.live_events(calendar).values()] == ["New"]

    def test_adoption_respects_a_user_deletion(self, world: World) -> None:
        world.source.events = [event("a")]
        world.run()
        calendar = world.calendar
        world.google.user_deletes(calendar, remote_id(SOURCE, "a"))
        world.store.reset(SOURCE)
        world.store.set_calendar_id(SOURCE, calendar)
        report = world.run()
        assert report.user_deleted == 1
        assert world.google.live_events(calendar) == {}


class TestRemoval:
    DELETING = Policy(on_removed="delete", max_removal_fraction=0.5)

    def populate(self, world: World) -> None:
        world.source.events = [event(str(i)) for i in range(4)]
        world.run()

    def test_keep_policy_leaves_vanished_events(self, world: World) -> None:
        self.populate(world)
        world.source.events = world.source.events[:3]
        assert world.run().deleted == 0
        assert len(world.live) == 4

    def test_delete_policy_removes_vanished_events(self, world: World) -> None:
        self.populate(world)
        world.source.events = world.source.events[:3]
        assert world.make(policy=self.DELETING).run().deleted == 1
        assert len(world.live) == 3
        assert world.state_of("3") is RecordState.REMOVED

    def test_reappearing_event_is_restored_despite_its_tombstone(self, world: World) -> None:
        self.populate(world)
        all_events = list(world.source.events)
        world.source.events = all_events[:3]
        world.make(policy=self.DELETING).run()
        world.source.events = all_events
        report = world.make(policy=self.DELETING).run()
        assert report.created == 1
        assert len(world.live) == 4
        assert world.state_of("3") is RecordState.SYNCED

    def test_incomplete_snapshot_blocks_deletion_end_to_end(self, world: World) -> None:
        self.populate(world)
        world.source.events = world.source.events[:3]
        world.source.complete = False
        assert world.make(policy=self.DELETING).run().deleted == 0
        assert len(world.live) == 4

    def test_events_are_deleted_from_the_calendar_they_were_written_to(self, world: World) -> None:
        self.populate(world)
        old = world.calendar
        world.source.events = world.source.events[:3]
        world.google.calendars["other"] = {"id": "other"}
        world.google.events["other"] = {}
        world.make(policy=self.DELETING, target=CalendarTarget(calendar_id="other")).run()
        assert len(world.google.live_events(old)) == 3


class TestFailures:
    def test_rejected_event_does_not_block_the_others(self, world: World) -> None:
        world.source.events = [
            event("bad", schedule=timed(hours_from_now=1)),
            event("good", schedule=timed(hours_from_now=2)),
        ]
        world.google.calendars["c"] = {"id": "c"}
        world.google.events["c"] = {}
        world.store.set_calendar_id(SOURCE, "c")
        world.google.fail_next(400, "invalid", methods={"POST"})
        report = world.run()
        assert (report.created, report.failed) == (1, 1)
        record = world.store.records(SOURCE)["bad"]
        assert (record.state, record.failure_count) == (RecordState.PENDING, 1)

    def test_repeatedly_rejected_event_is_eventually_skipped(self, world: World) -> None:
        world.source.events = [event("bad")]
        world.google.calendars["c"] = {"id": "c"}
        world.google.events["c"] = {}
        world.store.set_calendar_id(SOURCE, "c")
        policy = Policy(max_attempts=2)
        for _ in range(2):
            world.google.fail_next(400, "invalid", methods={"POST"})
            world.make(policy=policy).run()
        report = world.make(policy=policy).run()
        assert report.plan.gave_up == 1
        assert report.plan.actions == ()

    @pytest.mark.parametrize(
        ("status", "reason", "failures"),
        [
            (403, "rateLimitExceeded", 2),  # Retried once by the sink, then surfaces.
            (403, "quotaExceeded", 1),  # Not retried.
            (503, "backendError", 2),
        ],
    )
    def test_quota_or_outage_stops_cleanly_and_resumes(
        self, world: World, status: int, reason: str, failures: int
    ) -> None:
        world.source.events = [
            event("first", schedule=timed(hours_from_now=1)),
            event("second", schedule=timed(hours_from_now=2)),
        ]
        world.google.calendars["c"] = {"id": "c"}
        world.google.events["c"] = {}
        world.store.set_calendar_id(SOURCE, "c")
        world.google.fail_next(status, reason, times=failures, methods={"POST"})
        report = world.run()
        assert report.outcome == PARTIAL
        assert report.detail
        assert world.live == {}

        report = world.run()
        assert (report.outcome, report.created) == (SUCCESS, 2)

    def test_source_failure_writes_nothing_and_is_recorded(self, world: World) -> None:
        world.source.error = SourceUnavailableError("site is down")
        with pytest.raises(SourceUnavailableError):
            world.run()
        assert world.google.requests == []
        status = world.store.status(SOURCE)
        assert "site is down" in (status.last_error or "")

    def test_auth_failure_aborts_and_is_recorded(self, world: World) -> None:
        world.source.events = [event("a")]
        world.google.fail_next(401, "authError")
        with pytest.raises(AuthError):
            world.run()
        assert "AuthError" in (world.store.status(SOURCE).last_error or "")

    def test_deleted_calendar_aborts_rather_than_recreating(self, world: World) -> None:
        world.source.events = [event("a")]
        world.run()
        del world.google.calendars[world.calendar]
        world.source.events.append(event("b"))
        with pytest.raises(CalendarGoneError):
            world.run()
        assert world.google.calendars == {}

    def test_shutdown_request_stops_between_actions(self, world: World) -> None:
        world.source.events = [event(str(i)) for i in range(5)]
        checks = iter([False, False, False, True])
        service = world.make(should_stop=lambda: next(checks, True))
        report = service.run()
        assert report.outcome == PARTIAL
        assert report.created == 2
        assert report.detail == "stopped on request"


class TestCrossPosts:
    """Reproduces the independent review's finding that copies split permanently."""

    def test_editing_one_copy_at_a_time_never_makes_two_entries(self, world: World) -> None:
        world.source.events = [
            event("1", title="Talk", location="Hall"),
            event("2", title="Talk", location="Hall"),
        ]
        world.run()
        assert len(world.live) == 1

        world.source.events = [
            event("1", title="Talk!", location="Hall"),
            event("2", title="Talk", location="Hall"),
        ]
        world.run()
        assert len(world.live) == 1

        world.source.events = [event("1", title="Talk!", location="Hall"),
                               event("2", title="Talk!", location="Hall")]  # fmt: skip
        world.run()
        assert len(world.live) == 1
        assert [e["summary"] for e in world.live.values()] == ["Talk!"]

    def test_copy_takes_over_when_the_original_is_really_gone(self, world: World) -> None:
        world.source.events = [
            event("1", title="Talk", location="Hall"),
            event("2", title="Talk", location="Hall"),
        ]
        world.run()
        world.source.events = [event("2", title="Talk", location="Hall")]
        assert world.run().created == 1
        assert world.state_of("2") is RecordState.SYNCED

    def test_second_run_does_no_work_after_collapsing(self, world: World) -> None:
        world.source.events = [
            event("1", title="Talk", location="Hall"),
            event("2", title="Talk", location="Hall"),
        ]
        world.run()
        before = list(world.google.requests)
        world.run()
        assert world.google.requests == before

    def test_preview_does_not_remember_anything(self, world: World) -> None:
        world.source.events = [
            event("1", title="Talk", location="Hall"),
            event("2", title="Talk", location="Hall"),
        ]
        world.make().preview()
        assert world.store.records(SOURCE) == {}


class TestLostCalendar:
    """Reproduces: losing a calendar marked every changed event as deleted by the user."""

    def test_events_are_not_written_off_when_the_calendar_is_gone(self, world: World) -> None:
        world.source.events = [event("a", title="Old")]
        world.run()
        calendar = world.calendar
        world.source.events = [event("a", title="New")]
        del world.google.calendars[calendar]
        del world.google.events[calendar]
        target = CalendarTarget(calendar_id=calendar)
        with pytest.raises(CalendarGoneError):
            world.make(target=target).run()
        assert world.state_of("a") is RecordState.SYNCED


class TestRemovalRespectsUserDeletion:
    """Reproduces: a deleted event that left the feed and returned was brought back."""

    def test_user_deleted_event_stays_deleted_across_leaving_and_returning(
        self, world: World
    ) -> None:
        policy = Policy(on_removed="delete", max_removal_fraction=1.0)
        target = event("a")
        keep = [event(str(i)) for i in range(4)]
        world.source.events = [target, *keep]
        world.make(policy=policy).run()
        world.google.user_deletes(world.calendar, remote_id(SOURCE, "a"))

        world.source.events = keep
        report = world.make(policy=policy).run()
        assert (report.deleted, report.user_deleted) == (0, 1)

        world.source.events = [target, *keep]
        world.make(policy=policy).run()
        assert remote_id(SOURCE, "a") not in world.live
        assert world.state_of("a") is RecordState.USER_DELETED


class TestRunBookkeeping:
    @pytest.mark.parametrize(
        "error", [SinkUnavailableError("network"), RateLimitedError("slow"), ValueError("bug")]
    )
    def test_any_failure_closes_the_run_and_shows_in_status(
        self, world: World, monkeypatch: pytest.MonkeyPatch, error: Exception
    ) -> None:
        world.source.events = [event("a")]

        def broken(_self: object, _known: object) -> str:
            raise error

        monkeypatch.setattr(GoogleCalendarSink, "resolve_calendar", broken)
        with pytest.raises(type(error)):
            world.run()
        problem = world.store.status(SOURCE).last_error or ""
        assert type(error).__name__ in problem
        row = world.store._db.execute("SELECT outcome FROM runs ORDER BY id DESC").fetchone()
        assert row["outcome"] == "failed"


class TestWindow:
    def test_lookback_keeps_overnight_occurrences_visible(self, world: World) -> None:
        """A start rolling out of the window used to rewrite events with a wrong start."""
        seen: list[TimeWindow] = []
        original = world.source.fetch

        def spy(window: TimeWindow) -> SourceSnapshot:
            seen.append(window)
            return original(window)

        world.source.fetch = spy  # type: ignore[method-assign]
        world.run()
        assert world.clock.now() - seen[0].start >= timedelta(days=7)


class TestRestoreEdgeCases:
    def test_conflict_during_restore_affects_only_that_event(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Patching a tombstone can return 410, and recreating it then returns 409."""
        world.source.events = [event("a", schedule=timed(hours_from_now=1)), event("b")]
        world.run()
        world.store.mark_removed(SOURCE, "a", world.clock.now())

        def conflicting(*_args: object, **_kwargs: object) -> None:
            raise ConflictError("still a tombstone")

        monkeypatch.setattr(GoogleCalendarSink, "restore", conflicting)
        world.source.events.append(event("c"))
        report = world.run()
        assert (report.created, report.failed) == (1, 1)


class TestPreview:
    def test_preview_touches_neither_google_nor_state(self, world: World) -> None:
        world.source.events = [event("a")]
        report = world.make().preview()
        assert len(report.plan.actions) == 1
        assert world.google.requests == []
        assert world.store.records(SOURCE) == {}

    def test_preview_needs_no_credentials(self, store: SqliteStateStore, clock: FakeClock) -> None:
        def no_sink() -> GoogleCalendarSink:
            raise AssertionError("preview must not build a sink")

        service = SyncService(
            ScriptedSource(event("a")),
            no_sink,
            store,
            clock,
            horizon=timedelta(days=1),
            policy=Policy(),
            event_filter=EventFilter.build(),
        )
        assert len(service.preview().plan.actions) == 1


class TestIncompleteSnapshots:
    def test_incomplete_snapshot_still_adds_and_counts_as_success(self, world: World) -> None:
        """One permanently bad row must not make the source look unhealthy forever."""
        world.source.events = [event("a")]
        world.source.complete = False
        report = world.run()
        assert (report.outcome, report.created) == (SUCCESS, 1)
        assert report.detail == "partial data"


def test_all_written_events_cannot_disturb_the_user(world: World) -> None:
    world.source.events = [event("a")]
    world.run()
    stored = next(iter(world.live.values()))
    assert stored["transparency"] == "transparent"
    assert stored["reminders"] == {"useDefault": False, "overrides": []}
