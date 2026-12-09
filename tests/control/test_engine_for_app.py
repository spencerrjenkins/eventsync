"""Engine features the app depends on: details, history, progress, declining, pausing."""

from __future__ import annotations

import sqlite3
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from eventsync.config import AppPaths
from eventsync.daemon.runner import ConfigWatch, wait_until_ready
from eventsync.daemon.runtime import StatusFile, StatusPublisher
from eventsync.daemon.scheduler import CycleResult, Job, Scheduler
from eventsync.domain.errors import ConfigError
from eventsync.domain.models import Event, RecordState, SourceSnapshot, TimeWindow
from eventsync.domain.ports import RunSummary
from eventsync.sinks.google.sink import CalendarTarget, GoogleCalendarSink
from eventsync.state.sqlite import MIGRATIONS, SqliteStateStore
from eventsync.support.retry import Backoff
from eventsync.sync.filters import EventFilter
from eventsync.sync.planner import Plan, Policy
from eventsync.sync.service import STOPPED_ON_REQUEST, SyncPhase, SyncProgress, SyncService
from tests.builders import NOW, SOURCE, event
from tests.fakes import FakeClock, FakeGoogleCalendar, RecordingNotifier


class TestStoredDetails:
    def test_a_synced_event_can_be_shown(self, store: SqliteStateStore) -> None:
        store.mark_synced(event("1", location="Hall", url="https://x"), "r1", "cal", NOW)
        row = store.event_rows(SOURCE)[0]
        assert (row.title, row.location, row.url) == ("Event 1", "Hall", "https://x")
        assert row.last_synced == NOW

    def test_failures_and_copies_can_be_shown(self, store: SqliteStateStore) -> None:
        store.record_failure(event("1"), "r1", "cal", "refused", NOW)
        store.mark_duplicate(event("2"), "1", NOW)
        titles = [r.title for r in store.event_rows(SOURCE)]
        assert titles == ["Event 1", "Event 2"]

    def test_details_are_kept_current(self, store: SqliteStateStore) -> None:
        store.mark_synced(event("1"), "r1", "cal", NOW)
        store.remember_details([event("1", title="New title")])
        assert store.event_rows(SOURCE)[0].title == "New title"

    def test_rows_from_the_previous_schema_upgrade_in_place(self, tmp_path: Path) -> None:
        path = tmp_path / "old.sqlite3"
        db = sqlite3.connect(path)
        for number, script in enumerate(MIGRATIONS[:2], start=1):
            db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
        db.execute(
            "INSERT INTO events (source, key, state, remote_id, starts_at, ends_at, first_seen,"
            " last_seen) VALUES (?, 'k', 'synced', 'r', ?, ?, ?, ?)",
            (SOURCE, NOW.isoformat(), NOW.isoformat(), NOW.isoformat(), NOW.isoformat()),
        )
        db.commit()
        db.close()
        upgraded = SqliteStateStore(path)
        try:
            row = upgraded.event_rows(SOURCE)[0]
            assert row.title is None
            assert row.record.state is RecordState.SYNCED
            upgraded.remember_details([event("k", title="Now known")])
            assert upgraded.event_rows(SOURCE)[0].title == "Now known"
        finally:
            upgraded.close()


class TestRunHistory:
    def test_newest_first_and_filtered_by_site(self, store: SqliteStateStore) -> None:
        first = store.begin_run("a", NOW)
        store.finish_run(first, RunSummary("success", created=2), NOW)
        store.begin_run("b", NOW)
        assert [r.source for r in store.recent_runs()] == ["b", "a"]
        only_a = store.recent_runs("a")
        assert [(r.source, r.created, r.outcome) for r in only_a] == [("a", 2, "success")]

    def test_an_unfinished_run_has_no_outcome(self, store: SqliteStateStore) -> None:
        store.begin_run("a", NOW)
        run = store.recent_runs()[0]
        assert (run.outcome, run.finished_at) == (None, None)

    def test_the_limit_is_respected(self, store: SqliteStateStore) -> None:
        for _ in range(5):
            store.begin_run("a", NOW)
        assert len(store.recent_runs(limit=2)) == 2

    def test_status_reports_the_outcome_and_refused_count(self, store: SqliteStateStore) -> None:
        store.record_failure(event("1"), "r", "cal", "no", NOW)
        store.finish_run(store.begin_run(SOURCE, NOW), RunSummary("partial", detail="x"), NOW)
        status = store.status(SOURCE)
        assert (status.last_outcome, status.refused) == ("partial", 1)


class TestUserOverrides:
    def test_retry_clears_only_a_failure(self, store: SqliteStateStore) -> None:
        store.record_failure(event("1"), "r", "cal", "no", NOW)
        assert store.retry_event(SOURCE, "1")
        record = store.records(SOURCE)["1"]
        assert (record.failure_count, record.last_error) == (0, None)
        assert not store.retry_event(SOURCE, "1")

    def test_allow_back_applies_only_to_a_user_deletion(self, store: SqliteStateStore) -> None:
        store.mark_synced(event("1"), "r1", "cal", NOW)
        assert not store.allow_back(SOURCE, "1")
        assert store.records(SOURCE)["1"].state is RecordState.SYNCED
        store.mark_user_deleted(event("2"), "r2", "cal", NOW)
        assert store.allow_back(SOURCE, "2")
        assert store.records(SOURCE)["2"].state is RecordState.REMOVED


class ScriptedSource:
    def __init__(self, *events: Event) -> None:
        self.events = events

    @property
    def id(self) -> str:
        return SOURCE

    def fetch(self, _window: TimeWindow) -> SourceSnapshot:
        return SourceSnapshot(SOURCE, self.events)


def service(
    google: FakeGoogleCalendar,
    store: SqliteStateStore,
    clock: FakeClock,
    *events: Event,
    **kwargs: object,
) -> SyncService:
    def sink() -> GoogleCalendarSink:
        return GoogleCalendarSink(
            google.service(),
            CalendarTarget(calendar_id=None, name="Events", timezone="UTC"),
            sleep=clock.sleep,
            backoff=Backoff(attempts=1),
        )

    return SyncService(
        ScriptedSource(*events),
        sink,
        store,
        clock,
        horizon=timedelta(days=30),
        policy=Policy(),
        event_filter=EventFilter.build(),
        **kwargs,  # type: ignore[arg-type]
    )


class TestServiceHooks:
    def test_progress_is_reported_in_order(
        self, google: FakeGoogleCalendar, store: SqliteStateStore, clock: FakeClock
    ) -> None:
        seen: list[SyncProgress] = []
        service(google, store, clock, event("1"), event("2"), on_progress=seen.append).run()
        assert [p.phase for p in seen] == [SyncPhase.READING, SyncPhase.WRITING, SyncPhase.WRITING]
        assert [(p.done, p.total) for p in seen[1:]] == [(0, 2), (1, 2)]
        assert seen[1].title == "Event 1"

    def test_progress_total_honors_the_limit(
        self, google: FakeGoogleCalendar, store: SqliteStateStore, clock: FakeClock
    ) -> None:
        seen: list[SyncProgress] = []
        events = [event(str(i)) for i in range(4)]
        service(google, store, clock, *events, on_progress=seen.append).run(limit=2)
        assert {p.total for p in seen if p.phase is SyncPhase.WRITING} == {2}

    def test_declining_the_plan_touches_nothing_on_google(
        self, google: FakeGoogleCalendar, store: SqliteStateStore, clock: FakeClock
    ) -> None:
        stop = threading.Event()
        plans: list[Plan] = []

        def on_plan(plan: Plan) -> None:
            plans.append(plan)
            stop.set()

        report = service(
            google, store, clock, event("1"), on_plan=on_plan, should_stop=stop.is_set
        ).run()
        assert len(plans[0].actions) == 1
        assert report.outcome == "partial"
        assert report.detail == STOPPED_ON_REQUEST
        assert google.requests == []
        assert google.calendars == {}

    def test_a_plan_with_nothing_to_do_asks_nobody(
        self, google: FakeGoogleCalendar, store: SqliteStateStore, clock: FakeClock
    ) -> None:
        plans: list[Plan] = []
        service(google, store, clock, on_plan=plans.append).run()
        assert plans == []

    def test_details_are_stored_for_events_already_known(
        self, google: FakeGoogleCalendar, store: SqliteStateStore, clock: FakeClock
    ) -> None:
        one = event("1")
        store.mark_synced(one, "r1", "cal", NOW)
        store._db.execute("UPDATE events SET title = NULL")
        service(google, store, clock, one).run()
        assert store.event_rows(SOURCE)[0].title == "Event 1"

    def test_allowing_a_deleted_event_back_really_restores_it(
        self, google: FakeGoogleCalendar, store: SqliteStateStore, clock: FakeClock
    ) -> None:
        one = event("1")
        sync = service(google, store, clock, one)
        sync.run()
        calendar = store.calendar_id(SOURCE)
        assert calendar is not None
        remote = store.records(SOURCE)["1"].remote_id
        google.events[calendar][remote]["status"] = "cancelled"
        store.mark_deleted_remotely(SOURCE, "1", NOW)
        store.allow_back(SOURCE, "1")
        sync.run()
        assert remote in google.live_events(calendar)
        assert store.records(SOURCE)["1"].state is RecordState.SYNCED


def job(name: str, result: CycleResult = CycleResult.OK) -> tuple[Job, list[int]]:
    calls: list[int] = []

    def run() -> tuple[CycleResult, str | None]:
        calls.append(1)
        return result, None

    return Job(name, timedelta(hours=6), run), calls


class TestScheduler:
    def test_paused_runs_nothing_and_resumes_afterwards(self, clock: FakeClock) -> None:
        the_job, calls = job("a")
        paused = [True]
        scheduler = Scheduler(
            [the_job], clock, RecordingNotifier(), threading.Event(), is_paused=lambda: paused[0]
        )
        scheduler.tick()
        assert calls == []
        paused[0] = False
        scheduler.tick()
        assert calls == [1]

    def test_a_sync_run_from_the_app_delays_the_scheduled_one(self, clock: FakeClock) -> None:
        the_job, calls = job("a")
        the_job.last_success = lambda: clock.now() - timedelta(hours=1)
        the_job.next_due = clock.now()
        Scheduler([the_job], clock, RecordingNotifier(), threading.Event()).tick()
        assert calls == []
        assert the_job.next_due == clock.now() + timedelta(hours=5)

    def test_an_old_success_does_not_delay_it(self, clock: FakeClock) -> None:
        the_job, calls = job("a")
        the_job.last_success = lambda: clock.now() - timedelta(hours=7)
        the_job.next_due = clock.now()
        Scheduler([the_job], clock, RecordingNotifier(), threading.Event()).tick()
        assert calls == [1]

    def test_a_manual_success_clears_the_failure_count(self, clock: FakeClock) -> None:
        the_job, _calls = job("a")
        the_job.consecutive_failures = 3
        the_job.last_success = clock.now
        the_job.next_due = clock.now()
        Scheduler([the_job], clock, RecordingNotifier(), threading.Event()).tick()
        assert the_job.consecutive_failures == 0

    def test_the_retry_after_a_failure_is_not_mistaken_for_a_sync_from_the_app(
        self, clock: FakeClock
    ) -> None:
        """Regression: a recent success used to cancel the retry and clear the failure count."""
        the_job, calls = job("a", CycleResult.FAILED)
        success = clock.now() - timedelta(hours=1)
        the_job.last_success = lambda: success
        the_job.seen_success = success
        the_job.next_due = clock.now()
        scheduler = Scheduler([the_job], clock, RecordingNotifier(), threading.Event())
        scheduler.tick()
        assert calls == [1]
        assert the_job.consecutive_failures == 1
        retry_at = the_job.next_due
        assert retry_at is not None
        assert retry_at < success + the_job.interval
        clock.current = retry_at
        scheduler.tick()
        assert calls == [1, 1]
        assert the_job.consecutive_failures == 2

    def test_an_unfinished_sync_comes_back_within_the_hour(self, clock: FakeClock) -> None:
        the_job, calls = job("a", CycleResult.PARTIAL)
        success = clock.now() - timedelta(hours=1)
        the_job.last_success = lambda: success
        the_job.seen_success = success
        the_job.next_due = clock.now()
        scheduler = Scheduler([the_job], clock, RecordingNotifier(), threading.Event())
        scheduler.tick()
        assert the_job.next_due == clock.now() + timedelta(hours=1)
        clock.current = the_job.next_due
        scheduler.tick()
        assert calls == [1, 1]

    def test_a_paused_sync_carries_on_as_soon_as_it_is_resumed(self, clock: FakeClock) -> None:
        """Regression: it used to wait an hour."""
        the_job, calls = job("a", CycleResult.INTERRUPTED)
        paused = [True]
        scheduler = Scheduler(
            [the_job], clock, RecordingNotifier(), threading.Event(), is_paused=lambda: paused[0]
        )
        the_job.consecutive_failures = 2
        scheduler._run_job(the_job)
        assert the_job.next_due == clock.now()
        assert the_job.consecutive_failures == 2
        scheduler.tick()
        assert calls == [1]
        paused[0] = False
        scheduler.tick()
        assert calls == [1, 1]

    def test_run_forever_stops_when_asked_to_reload(self, clock: FakeClock) -> None:
        the_job, _calls = job("a")
        answers = iter([False, True])
        changes: list[int] = []
        Scheduler(
            [the_job],
            clock,
            RecordingNotifier(),
            threading.Event(),
            should_exit=lambda: next(answers),
            on_change=lambda jobs: changes.append(len(jobs)),
        ).run_forever()
        assert changes


class TestConfigWatch:
    def make(
        self, tmp_path: Path, clock: FakeClock, load: object
    ) -> tuple[ConfigWatch, Path, RecordingNotifier, StatusFile]:
        path = tmp_path / "config.toml"
        path.write_text("a")
        notifier = RecordingNotifier()
        status_file = StatusFile(tmp_path / "s.json")
        publisher = StatusPublisher(status_file, clock, pid=1)
        return ConfigWatch(path, load, notifier, publisher), path, notifier, status_file  # type: ignore[arg-type]

    def test_no_change_is_not_a_change(self, tmp_path: Path, clock: FakeClock) -> None:
        watch, *_ = self.make(tmp_path, clock, object)
        assert not watch.valid_change()

    def test_a_valid_edit_is_a_change_once(self, tmp_path: Path, clock: FakeClock) -> None:
        watch, path, _notifier, _status = self.make(tmp_path, clock, object)
        path.write_text("bb")
        assert watch.valid_change()
        assert not watch.valid_change()

    def test_an_invalid_edit_keeps_running_and_says_so_once(
        self, tmp_path: Path, clock: FakeClock
    ) -> None:
        def load() -> None:
            raise ConfigError("bad interval")

        watch, path, notifier, status_file = self.make(tmp_path, clock, load)
        path.write_text("bb")
        assert not watch.valid_change()
        assert not watch.valid_change()
        assert len(notifier.messages) == 1
        status = status_file.read()
        assert status is not None
        assert status.config_error == "bad interval"

    def test_fixing_it_clears_the_report(self, tmp_path: Path, clock: FakeClock) -> None:
        results: list[Exception | None] = [ConfigError("bad"), None]

        def load() -> None:
            result = results.pop(0)
            if result:
                raise result

        watch, path, _notifier, status_file = self.make(tmp_path, clock, load)
        path.write_text("bb")
        watch.valid_change()
        path.write_text("ccc")
        assert watch.valid_change()
        status = status_file.read()
        assert status is not None
        assert status.config_error is None

    def test_a_deleted_file_is_reported_as_a_rejected_change(
        self, tmp_path: Path, clock: FakeClock
    ) -> None:
        def load() -> None:
            raise ConfigError("no config")

        watch, path, notifier, _status = self.make(tmp_path, clock, load)
        path.unlink()
        assert not watch.valid_change()
        assert notifier.messages


def test_a_startup_problem_is_published_for_the_app_to_show(
    tmp_path: Path, clock: FakeClock
) -> None:
    status_file = StatusFile(tmp_path / "s.json")
    publisher = StatusPublisher(status_file, clock, pid=1)
    stop = threading.Event()
    answers: list[object] = [ConfigError("bad file"), "ready"]

    def load() -> object:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    result = wait_until_ready(load, RecordingNotifier(), stop, retry_seconds=0, publisher=publisher)
    assert result == "ready"
    status = status_file.read()
    assert status is not None
    assert status.config_error is None


def test_app_paths_keep_new_files_with_the_state(tmp_path: Path) -> None:
    paths = AppPaths.default(tmp_path / "c.toml")
    data = paths.state_db.parent
    assert {p.parent for p in (paths.control_file, paths.status_file, paths.app_lock)} == {data}


@pytest.mark.parametrize("pattern", ["(unclosed", "*bad"])
def test_a_bad_title_pattern_is_a_config_error_not_a_crash(tmp_path: Path, pattern: str) -> None:
    from eventsync.config import parse_config  # noqa: PLC0415

    text = f"""
[[sources]]
id = "x"
type = "livewhale"
calendar_name = "X"
[sources.filter]
title_exclude = [{pattern!r}]
"""
    with pytest.raises(ConfigError, match="invalid title pattern"):
        parse_config(text, tmp_path / "c.toml")
