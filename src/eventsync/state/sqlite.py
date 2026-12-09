"""SQLite implementation of the ``StateStore`` port."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from eventsync.domain.models import Event, EventRecord, RecordState
from eventsync.domain.ports import EventRow, RunRow, RunSummary, SourceStatus

# Append only. Each entry moves the schema up one version, in its own transaction.
MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE sources (
        source        TEXT PRIMARY KEY,
        calendar_id   TEXT
    );
    CREATE TABLE events (
        source              TEXT NOT NULL,
        key                 TEXT NOT NULL,
        state               TEXT NOT NULL,
        remote_id           TEXT NOT NULL,
        calendar_id         TEXT,
        fingerprint         TEXT,
        starts_at           TEXT NOT NULL,
        ends_at             TEXT NOT NULL,
        first_seen          TEXT NOT NULL,
        last_seen           TEXT NOT NULL,
        last_synced         TEXT,
        failure_count       INTEGER NOT NULL DEFAULT 0,
        failed_fingerprint  TEXT,
        last_error          TEXT,
        PRIMARY KEY (source, key)
    );
    CREATE TABLE runs (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        source       TEXT NOT NULL,
        started_at   TEXT NOT NULL,
        finished_at  TEXT,
        outcome      TEXT,
        created      INTEGER NOT NULL DEFAULT 0,
        updated      INTEGER NOT NULL DEFAULT 0,
        deleted      INTEGER NOT NULL DEFAULT 0,
        failed       INTEGER NOT NULL DEFAULT 0,
        detail       TEXT
    );
    CREATE INDEX runs_by_source ON runs (source, id);
    """,
    """
    ALTER TABLE events ADD COLUMN duplicate_of TEXT;
    """,
    """
    ALTER TABLE events ADD COLUMN title TEXT;
    ALTER TABLE events ADD COLUMN location TEXT;
    ALTER TABLE events ADD COLUMN url TEXT;
    """,
)

_RUN_HISTORY_KEPT = 500


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class SqliteStateStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=30.0, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._migrate()
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    @property
    def schema_version(self) -> int:
        version: int = self._db.execute("PRAGMA user_version").fetchone()[0]
        return version

    def _migrate(self) -> None:
        current = self.schema_version
        if current > len(MIGRATIONS):
            raise RuntimeError(
                f"state database is schema v{current}, newer than this program "
                f"(v{len(MIGRATIONS)}); upgrade eventsync"
            )
        for number, script in enumerate(MIGRATIONS[current:], start=current + 1):
            # executescript commits implicitly, so the BEGIN/COMMIT live inside the script.
            self._db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._db.execute("COMMIT")
        except BaseException:
            self._db.rollback()  # Safe even if no transaction remains.
            raise

    def records(self, source: str) -> dict[str, EventRecord]:
        rows = self._db.execute("SELECT * FROM events WHERE source = ?", (source,))
        return {row["key"]: _to_record(row) for row in rows}

    def _write_outcome(
        self,
        event: Event,
        state: RecordState,
        remote_id: str,
        calendar_id: str,
        fingerprint: str | None,
        now: datetime,
    ) -> None:
        stamp = _iso(now)
        with self._transaction():
            self._db.execute(
                """
                INSERT INTO events (source, key, state, remote_id, calendar_id, fingerprint,
                                    starts_at, ends_at, first_seen, last_seen, last_synced,
                                    title, location, url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (source, key) DO UPDATE SET
                    state = excluded.state,
                    remote_id = excluded.remote_id,
                    calendar_id = excluded.calendar_id,
                    fingerprint = excluded.fingerprint,
                    starts_at = excluded.starts_at,
                    ends_at = excluded.ends_at,
                    last_seen = excluded.last_seen,
                    last_synced = excluded.last_synced,
                    title = excluded.title,
                    location = excluded.location,
                    url = excluded.url,
                    failure_count = 0,
                    failed_fingerprint = NULL,
                    last_error = NULL,
                    duplicate_of = NULL
                """,
                (
                    event.source, event.key, state.value, remote_id, calendar_id, fingerprint,
                    _iso(event.starts_at), _iso(event.ends_at), stamp, stamp, stamp,
                    event.title, event.location, event.url,
                ),
            )  # fmt: skip

    def mark_synced(self, event: Event, remote_id: str, calendar_id: str, now: datetime) -> None:
        self._write_outcome(
            event, RecordState.SYNCED, remote_id, calendar_id, event.fingerprint, now
        )

    def mark_user_deleted(
        self, event: Event, remote_id: str, calendar_id: str, now: datetime
    ) -> None:
        self._write_outcome(event, RecordState.USER_DELETED, remote_id, calendar_id, None, now)

    def mark_removed(self, source: str, key: str, now: datetime) -> None:
        with self._transaction():
            self._db.execute(
                "UPDATE events SET state = ?, last_synced = ? WHERE source = ? AND key = ?",
                (RecordState.REMOVED.value, _iso(now), source, key),
            )

    def mark_deleted_remotely(self, source: str, key: str, now: datetime) -> None:
        with self._transaction():
            self._db.execute(
                "UPDATE events SET state = ?, last_synced = ? WHERE source = ? AND key = ?",
                (RecordState.USER_DELETED.value, _iso(now), source, key),
            )

    def mark_duplicate(self, event: Event, duplicate_of: str, now: datetime) -> None:
        stamp = _iso(now)
        with self._transaction():
            self._db.execute(
                """
                INSERT INTO events (source, key, state, remote_id, starts_at, ends_at,
                                    first_seen, last_seen, duplicate_of, title, location, url)
                VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (source, key) DO UPDATE SET
                    state = excluded.state,
                    duplicate_of = excluded.duplicate_of,
                    last_seen = excluded.last_seen
                """,
                (
                    event.source, event.key, RecordState.DUPLICATE.value,
                    _iso(event.starts_at), _iso(event.ends_at), stamp, stamp, duplicate_of,
                    event.title, event.location, event.url,
                ),
            )  # fmt: skip

    def record_failure(
        self,
        event: Event,
        remote_id: str,
        calendar_id: str | None,
        error: str,
        now: datetime,
    ) -> None:
        stamp = _iso(now)
        fingerprint = event.fingerprint
        with self._transaction():
            self._db.execute(
                """
                INSERT INTO events (source, key, state, remote_id, calendar_id, starts_at, ends_at,
                                    first_seen, last_seen, failure_count, failed_fingerprint,
                                    last_error, title, location, url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
                ON CONFLICT (source, key) DO UPDATE SET
                    failure_count = CASE WHEN failed_fingerprint = excluded.failed_fingerprint
                                         THEN failure_count + 1 ELSE 1 END,
                    failed_fingerprint = excluded.failed_fingerprint,
                    last_error = excluded.last_error,
                    last_seen = excluded.last_seen
                """,
                (
                    event.source, event.key, RecordState.PENDING.value, remote_id, calendar_id,
                    _iso(event.starts_at), _iso(event.ends_at), stamp, stamp, fingerprint, error,
                    event.title, event.location, event.url,
                ),
            )  # fmt: skip

    def touch_seen(self, source: str, keys: Iterable[str], now: datetime) -> None:
        stamp = _iso(now)
        with self._transaction():
            self._db.executemany(
                "UPDATE events SET last_seen = ? WHERE source = ? AND key = ?",
                ((stamp, source, key) for key in keys),
            )

    def remember_details(self, events: Iterable[Event]) -> None:
        """Keep displayed details current, including for rows from before they were stored."""
        with self._transaction():
            self._db.executemany(
                "UPDATE events SET title = ?, location = ?, url = ? WHERE source = ? AND key = ?",
                ((e.title, e.location, e.url, e.source, e.key) for e in events),
            )

    def calendar_id(self, source: str) -> str | None:
        row = self._db.execute(
            "SELECT calendar_id FROM sources WHERE source = ?", (source,)
        ).fetchone()
        return row["calendar_id"] if row else None

    def set_calendar_id(self, source: str, calendar_id: str) -> None:
        with self._transaction():
            self._db.execute(
                """
                INSERT INTO sources (source, calendar_id) VALUES (?, ?)
                ON CONFLICT (source) DO UPDATE SET calendar_id = excluded.calendar_id
                """,
                (source, calendar_id),
            )

    def begin_run(self, source: str, now: datetime) -> int:
        with self._transaction():
            cursor = self._db.execute(
                "INSERT INTO runs (source, started_at) VALUES (?, ?)", (source, _iso(now))
            )
            self._db.execute(
                """
                DELETE FROM runs WHERE source = ? AND id NOT IN
                    (SELECT id FROM runs WHERE source = ? ORDER BY id DESC LIMIT ?)
                """,
                (source, source, _RUN_HISTORY_KEPT),
            )
        assert cursor.lastrowid is not None  # noqa: S101 - always set after an INSERT.
        return cursor.lastrowid

    def finish_run(self, run_id: int, summary: RunSummary, now: datetime) -> None:
        with self._transaction():
            self._db.execute(
                """
                UPDATE runs SET finished_at = ?, outcome = ?, created = ?, updated = ?,
                                deleted = ?, failed = ?, detail = ?
                WHERE id = ?
                """,
                (
                    _iso(now), summary.outcome, summary.created, summary.updated,
                    summary.deleted, summary.failed, summary.detail, run_id,
                ),
            )  # fmt: skip

    def last_success(self, source: str) -> datetime | None:
        row = self._db.execute(
            "SELECT MAX(finished_at) AS at FROM runs WHERE source = ? AND outcome = 'success'",
            (source,),
        ).fetchone()
        return _parse(row["at"])

    def status(self, source: str) -> SourceStatus:
        last = self._db.execute(
            "SELECT started_at, outcome, detail FROM runs WHERE source = ? "
            "ORDER BY id DESC LIMIT 1",
            (source,),
        ).fetchone()
        counts = self._db.execute(
            "SELECT state, COUNT(*) AS n FROM events WHERE source = ? GROUP BY state", (source,)
        )
        return SourceStatus(
            source=source,
            calendar_id=self.calendar_id(source),
            last_attempt=_parse(last["started_at"]) if last else None,
            last_success=self.last_success(source),
            last_error=last["detail"] if last and last["outcome"] != "success" else None,
            counts={row["state"]: row["n"] for row in counts},
            last_outcome=last["outcome"] if last else None,
            refused=self._db.execute(
                "SELECT COUNT(*) FROM events WHERE source = ? AND failure_count > 0", (source,)
            ).fetchone()[0],
        )

    def recent_runs(self, source: str | None = None, limit: int = 200) -> list[RunRow]:
        """Return the newest runs first, for one source or for all of them."""
        where, values = ("WHERE source = ?", (source,)) if source else ("", ())
        rows = self._db.execute(
            f"SELECT * FROM runs {where} ORDER BY id DESC LIMIT ?",  # noqa: S608 - fixed text.
            (*values, limit),
        )
        return [_to_run(row) for row in rows]

    def event_rows(self, source: str | None = None) -> list[EventRow]:
        """Return every remembered event, soonest first, for one source or for all of them."""
        where, values = ("WHERE source = ?", (source,)) if source else ("", ())
        rows = self._db.execute(
            f"SELECT * FROM events {where} ORDER BY starts_at, key",  # noqa: S608 - fixed text.
            values,
        )
        return [_to_event_row(row) for row in rows]

    def forget_calendar(self, source: str) -> None:
        """Stop using the remembered calendar for new events. Existing events stay in theirs."""
        with self._transaction():
            self._db.execute("UPDATE sources SET calendar_id = NULL WHERE source = ?", (source,))

    def retry_event(self, source: str, key: str) -> bool:
        """Clear an event's failure history, so the next sync tries it again."""
        with self._transaction():
            cursor = self._db.execute(
                """
                UPDATE events SET failure_count = 0, failed_fingerprint = NULL, last_error = NULL
                WHERE source = ? AND key = ? AND failure_count > 0
                """,
                (source, key),
            )
        return cursor.rowcount > 0

    def allow_back(self, source: str, key: str) -> bool:
        """Let the next sync bring back an event the user deleted from the calendar.

        Recorded as removed, not pending: Google keeps a tombstone that a plain create would
        collide with, and a restore handles both a tombstone and a truly absent event.
        """
        with self._transaction():
            cursor = self._db.execute(
                "UPDATE events SET state = ? WHERE source = ? AND key = ? AND state = ?",
                (RecordState.REMOVED.value, source, key, RecordState.USER_DELETED.value),
            )
        return cursor.rowcount > 0

    def reset(self, source: str) -> None:
        with self._transaction():
            for table in ("events", "sources", "runs"):
                self._db.execute(f"DELETE FROM {table} WHERE source = ?", (source,))  # noqa: S608


def _to_run(row: sqlite3.Row) -> RunRow:
    started_at = _parse(row["started_at"])
    assert started_at is not None  # noqa: S101 - a NOT NULL column.
    return RunRow(
        id=row["id"],
        source=row["source"],
        started_at=started_at,
        finished_at=_parse(row["finished_at"]),
        outcome=row["outcome"],
        created=row["created"],
        updated=row["updated"],
        deleted=row["deleted"],
        failed=row["failed"],
        detail=row["detail"],
    )


def _to_event_row(row: sqlite3.Row) -> EventRow:
    return EventRow(
        record=_to_record(row),
        title=row["title"],
        location=row["location"],
        url=row["url"],
        last_synced=_parse(row["last_synced"]),
    )


def _to_record(row: sqlite3.Row) -> EventRecord:
    starts_at = _parse(row["starts_at"])
    ends_at = _parse(row["ends_at"])
    assert starts_at is not None  # noqa: S101 - NOT NULL columns.
    assert ends_at is not None  # noqa: S101 - NOT NULL columns.
    return EventRecord(
        source=row["source"],
        key=row["key"],
        state=RecordState(row["state"]),
        remote_id=row["remote_id"],
        calendar_id=row["calendar_id"],
        fingerprint=row["fingerprint"],
        starts_at=starts_at,
        ends_at=ends_at,
        failure_count=row["failure_count"],
        failed_fingerprint=row["failed_fingerprint"],
        last_error=row["last_error"],
        duplicate_of=row["duplicate_of"],
    )
