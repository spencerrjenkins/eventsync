from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from eventsync.domain.models import RecordState
from eventsync.domain.ports import RunSummary
from eventsync.state.sqlite import MIGRATIONS, SqliteStateStore
from tests.builders import NOW, SOURCE, event


def test_new_database_is_at_latest_schema(store: SqliteStateStore) -> None:
    assert store.schema_version == len(MIGRATIONS)


def test_reopening_preserves_data_and_does_not_remigrate(tmp_path: Path) -> None:
    path = tmp_path / "s.sqlite3"
    first = SqliteStateStore(path)
    first.mark_synced(event("a"), "remote", "cal", NOW)
    first.close()
    second = SqliteStateStore(path)
    assert "a" in second.records(SOURCE)
    second.close()


def test_refuses_database_from_a_newer_version(tmp_path: Path) -> None:
    path = tmp_path / "s.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version = 999")
    connection.close()
    with pytest.raises(RuntimeError, match="upgrade eventsync"):
        SqliteStateStore(path)


def test_mark_synced_round_trips_every_field(store: SqliteStateStore) -> None:
    e = event("a")
    store.mark_synced(e, "remote", "cal", NOW)
    r = store.records(SOURCE)["a"]
    assert (r.state, r.remote_id, r.calendar_id, r.fingerprint) == (
        RecordState.SYNCED, "remote", "cal", e.fingerprint,
    )  # fmt: skip
    assert (r.starts_at, r.ends_at) == (e.starts_at, e.ends_at)


def test_records_are_isolated_by_source(store: SqliteStateStore) -> None:
    store.mark_synced(event("a"), "remote", "cal", NOW)
    assert store.records("another") == {}


class TestFailures:
    def test_first_failure_creates_a_pending_record(self, store: SqliteStateStore) -> None:
        store.record_failure(event("a"), "remote", "cal", "bad", NOW)
        r = store.records(SOURCE)["a"]
        assert (r.state, r.failure_count, r.last_error) == (RecordState.PENDING, 1, "bad")

    def test_repeat_failures_on_same_content_accumulate(self, store: SqliteStateStore) -> None:
        for _ in range(3):
            store.record_failure(event("a"), "remote", "cal", "bad", NOW)
        assert store.records(SOURCE)["a"].failure_count == 3

    def test_changed_content_restarts_the_count(self, store: SqliteStateStore) -> None:
        store.record_failure(event("a", title="One"), "remote", "cal", "bad", NOW)
        store.record_failure(event("a", title="Two"), "remote", "cal", "bad", NOW)
        assert store.records(SOURCE)["a"].failure_count == 1

    def test_failed_update_leaves_synced_state_intact(self, store: SqliteStateStore) -> None:
        store.mark_synced(event("a"), "remote", "cal", NOW)
        store.record_failure(event("a", title="New"), "remote", "cal", "bad", NOW)
        r = store.records(SOURCE)["a"]
        assert (r.state, r.failure_count) == (RecordState.SYNCED, 1)

    def test_success_clears_failures(self, store: SqliteStateStore) -> None:
        store.record_failure(event("a"), "remote", "cal", "bad", NOW)
        store.mark_synced(event("a"), "remote", "cal", NOW)
        r = store.records(SOURCE)["a"]
        assert (r.state, r.failure_count, r.last_error) == (RecordState.SYNCED, 0, None)


def test_duplicate_round_trip_and_promotion(store: SqliteStateStore) -> None:
    store.mark_duplicate(event("b"), "a", NOW)
    r = store.records(SOURCE)["b"]
    assert (r.state, r.duplicate_of) == (RecordState.DUPLICATE, "a")
    store.mark_synced(event("b"), "remote", "cal", NOW)
    r = store.records(SOURCE)["b"]
    assert (r.state, r.duplicate_of) == (RecordState.SYNCED, None)


def test_migrating_a_v1_database_keeps_its_records(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite3"
    connection = sqlite3.connect(path)
    connection.executescript(MIGRATIONS[0] + "PRAGMA user_version = 1;")
    connection.execute(
        "INSERT INTO events (source, key, state, remote_id, starts_at, ends_at, first_seen, "
        "last_seen) VALUES ('s', 'k', 'synced', 'r', ?, ?, ?, ?)",
        (NOW.isoformat(),) * 4,
    )
    connection.commit()
    connection.close()
    store = SqliteStateStore(path)
    assert store.schema_version == len(MIGRATIONS)
    assert store.records("s")["k"].duplicate_of is None
    store.close()


def test_mark_deleted_remotely(store: SqliteStateStore) -> None:
    store.mark_synced(event("a"), "r", "c", NOW)
    store.mark_deleted_remotely(SOURCE, "a", NOW)
    assert store.records(SOURCE)["a"].state is RecordState.USER_DELETED


def test_failed_commit_still_rolls_back(store: SqliteStateStore) -> None:
    """Otherwise a long-lived connection is stuck, and every later BEGIN fails."""

    class FailingCommit:
        def __init__(self, real: sqlite3.Connection) -> None:
            self.real = real

        def execute(self, sql: str, *args: Any) -> object:
            if sql == "COMMIT":
                raise sqlite3.OperationalError("disk full")
            return self.real.execute(sql, *args)

        def rollback(self) -> None:
            self.real.rollback()

    real = store._db
    store._db = FailingCommit(real)  # type: ignore[assignment]
    with pytest.raises(sqlite3.OperationalError), store._transaction():
        pass
    store._db = real
    store.set_calendar_id(SOURCE, "works")
    assert store.calendar_id(SOURCE) == "works"


def test_state_transitions(store: SqliteStateStore) -> None:
    store.mark_synced(event("a"), "remote", "cal", NOW)
    store.mark_removed(SOURCE, "a", NOW)
    assert store.records(SOURCE)["a"].state is RecordState.REMOVED
    store.mark_user_deleted(event("a"), "remote", "cal", NOW)
    assert store.records(SOURCE)["a"].state is RecordState.USER_DELETED


def test_calendar_id_round_trip(store: SqliteStateStore) -> None:
    assert store.calendar_id(SOURCE) is None
    store.set_calendar_id(SOURCE, "one")
    store.set_calendar_id(SOURCE, "two")
    assert store.calendar_id(SOURCE) == "two"


class TestRuns:
    def test_last_success_ignores_failures(self, store: SqliteStateStore) -> None:
        store.finish_run(store.begin_run(SOURCE, NOW), RunSummary("success"), NOW)
        store.finish_run(store.begin_run(SOURCE, NOW), RunSummary("failed", detail="x"), NOW)
        assert store.last_success(SOURCE) == NOW

    def test_status_reports_counts_and_latest_problem(self, store: SqliteStateStore) -> None:
        store.mark_synced(event("a"), "r", "c", NOW)
        store.mark_synced(event("b"), "r", "c", NOW)
        store.finish_run(store.begin_run(SOURCE, NOW), RunSummary("failed", detail="oops"), NOW)
        status = store.status(SOURCE)
        assert status.counts == {"synced": 2}
        assert status.last_error == "oops"
        assert status.last_success is None

    def test_status_for_unknown_source_is_empty(self, store: SqliteStateStore) -> None:
        status = store.status("nope")
        assert (status.last_attempt, status.counts) == (None, {})

    def test_history_is_bounded(
        self, store: SqliteStateStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("eventsync.state.sqlite._RUN_HISTORY_KEPT", 3)
        for _ in range(6):
            store.begin_run(SOURCE, NOW)
        count = store._db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        assert count == 3


def test_touch_seen_ignores_unknown_keys(store: SqliteStateStore) -> None:
    store.touch_seen(SOURCE, ["missing"], NOW)
    assert store.records(SOURCE) == {}


def test_reset_clears_only_that_source(store: SqliteStateStore) -> None:
    store.mark_synced(event("a"), "r", "c", NOW)
    store.set_calendar_id(SOURCE, "c")
    store.set_calendar_id("other", "d")
    store.reset(SOURCE)
    assert store.records(SOURCE) == {}
    assert store.calendar_id(SOURCE) is None
    assert store.calendar_id("other") == "d"


def test_failed_transaction_rolls_back(store: SqliteStateStore) -> None:
    with pytest.raises(RuntimeError), store._transaction():
        store._db.execute("INSERT INTO sources (source) VALUES ('x')")
        raise RuntimeError
    assert store.calendar_id("x") is None
