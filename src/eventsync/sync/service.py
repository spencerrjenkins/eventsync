"""Run one sync cycle: fetch, plan, apply, remember."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from eventsync.domain.errors import (
    ConflictError,
    QuotaExceededError,
    RateLimitedError,
    RejectedError,
    SinkUnavailableError,
    StoppedError,
)
from eventsync.domain.models import Event, SourceSnapshot, TimeWindow
from eventsync.domain.ports import CalendarSink, Clock, EventSource, RunSummary, StateStore
from eventsync.sync.filters import EventFilter
from eventsync.sync.planner import Action, ActionKind, Plan, Policy, build_plan

logger = logging.getLogger(__name__)

SUCCESS = "success"
PARTIAL = "partial"
FAILED = "failed"
STOPPED_ON_REQUEST = "stopped on request"


class SyncPhase(StrEnum):
    READING = "reading"  # Fetching from the source; how long is not knowable in advance.
    WRITING = "writing"  # Applying the plan; ``done`` of ``total``.


@dataclass(frozen=True, slots=True)
class SyncProgress:
    phase: SyncPhase
    done: int = 0
    total: int = 0
    title: str | None = None


@dataclass(frozen=True, slots=True)
class SyncReport:
    """Result of one cycle. ``outcome`` is PARTIAL when work was left for next time."""

    source: str
    outcome: str
    plan: Plan
    snapshot: SourceSnapshot
    created: int = 0
    updated: int = 0
    deleted: int = 0
    failed: int = 0
    user_deleted: int = 0
    detail: str | None = None


class _Tally:
    def __init__(self) -> None:
        self.created = self.updated = self.deleted = self.failed = self.user_deleted = 0


class SyncService:
    """Applies the planner's decisions for one source."""

    def __init__(
        self,
        source: EventSource,
        sink_factory: Callable[[], CalendarSink],
        store: StateStore,
        clock: Clock,
        *,
        horizon: timedelta,
        policy: Policy,
        event_filter: EventFilter,
        writes_per_second: float = 2.0,
        should_stop: Callable[[], bool] = lambda: False,
        on_progress: Callable[[SyncProgress], None] = lambda _progress: None,
        on_plan: Callable[[Plan], None] = lambda _plan: None,
    ) -> None:
        self._source = source
        self._sink_factory = sink_factory
        self._store = store
        self._clock = clock
        self._horizon = horizon
        self._policy = policy
        self._filter = event_filter
        self._write_interval = 1.0 / writes_per_second
        self._should_stop = should_stop
        self._on_progress = on_progress
        self._on_plan = on_plan

    @property
    def source_id(self) -> str:
        return self._source.id

    def preview(self) -> SyncReport:
        """Fetch and plan without writing anywhere. Needs no Google credentials."""
        try:
            snapshot, plan = self._fetch_and_plan()
        except StoppedError:
            return self._stopped_while_reading()
        return SyncReport(self._source.id, SUCCESS, plan, snapshot)

    def run(self, *, limit: int | None = None) -> SyncReport:
        """Run one full cycle.

        Any failure is recorded in the run history, then re-raised.

        Raises:
            SourceError: the source could not be read. Nothing was written.
            AuthError, CalendarGoneError: the user must act.
        """
        run_id = self._store.begin_run(self._source.id, self._clock.now())
        try:
            report = self._run(limit)
        except Exception as exc:
            self._store.finish_run(
                run_id, RunSummary(FAILED, detail=f"{type(exc).__name__}: {exc}"),
                self._clock.now(),
            )  # fmt: skip
            raise
        self._store.finish_run(
            run_id,
            RunSummary(
                report.outcome,
                created=report.created,
                updated=report.updated,
                deleted=report.deleted,
                failed=report.failed,
                detail=report.detail,
            ),
            self._clock.now(),
        )
        return report

    def _fetch_and_plan(self) -> tuple[SourceSnapshot, Plan]:
        now = self._clock.now()
        window = TimeWindow.around(now, self._horizon)
        self._on_progress(SyncProgress(SyncPhase.READING))
        snapshot = self._source.fetch(window)
        for warning in snapshot.warnings:
            logger.warning("source=%s warning=%r", self._source.id, warning)
        records = self._store.records(self._source.id)
        plan = build_plan(
            snapshot, records, self._filter, self._policy, now, covered_until=window.end
        )
        return snapshot, plan

    def _run(self, limit: int | None) -> SyncReport:
        source = self._source.id
        try:
            snapshot, plan = self._fetch_and_plan()
        except StoppedError:
            return self._stopped_while_reading()
        now = self._clock.now()
        self._store.touch_seen(source, (e.key for e in snapshot.events), now)
        self._store.remember_details(snapshot.events)
        for copy, original in plan.duplicates:
            self._store.mark_duplicate(copy, original, now)
        logger.info(
            "source=%s fetched=%d complete=%s actions=%d filtered=%d collapsed=%d "
            "gave_up=%d removals_blocked=%d",
            source, len(snapshot.events), snapshot.complete, len(plan.actions),
            plan.filtered_out, plan.collapsed, plan.gave_up, plan.removals_blocked,
        )  # fmt: skip

        tally = _Tally()
        if not plan.actions:
            return self._report(plan, snapshot, tally, None)

        # A last chance to decline, before anything is created on the calendar.
        self._on_plan(plan)
        if self._should_stop():
            return self._report(plan, snapshot, tally, STOPPED_ON_REQUEST)

        sink = self._sink_factory()
        known = self._store.calendar_id(source)
        calendar_id = sink.resolve_calendar(known)
        if calendar_id != known:
            self._store.set_calendar_id(source, calendar_id)
            logger.info("source=%s calendar_id=%s", source, calendar_id)

        stopped = self._apply(plan, sink, calendar_id, tally, limit)
        return self._report(plan, snapshot, tally, stopped)

    def _stopped_while_reading(self) -> SyncReport:
        """Stopped having read only part of the site, so there is nothing to act on."""
        empty = SourceSnapshot(self._source.id, (), complete=False)
        return SyncReport(self._source.id, PARTIAL, Plan(()), empty, detail=STOPPED_ON_REQUEST)

    def _apply(
        self,
        plan: Plan,
        sink: CalendarSink,
        calendar_id: str,
        tally: _Tally,
        limit: int | None,
    ) -> str | None:
        """Apply actions in order. Return why it stopped early, or None if it finished."""
        total = len(plan.actions) if limit is None else min(limit, len(plan.actions))
        for index, action in enumerate(plan.actions):
            if limit is not None and index >= limit:
                return f"stopped at the limit of {limit}"
            if self._should_stop():
                return STOPPED_ON_REQUEST
            title = action.event.title if action.event else None
            self._on_progress(SyncProgress(SyncPhase.WRITING, index, total, title))
            if index:
                self._clock.sleep(self._write_interval)
            try:
                self._apply_one(action, sink, calendar_id, tally)
            except (RejectedError, ConflictError) as exc:
                tally.failed += 1
                logger.warning(
                    "source=%s key=%s action=%s rejected=%r",
                    self._source.id, action.key, action.kind, str(exc),
                )  # fmt: skip
                if action.event is not None:
                    self._store.record_failure(
                        action.event,
                        sink.remote_id_for(self._source.id, action.key),
                        calendar_id,
                        str(exc),
                        self._clock.now(),
                    )
            except (RateLimitedError, QuotaExceededError, SinkUnavailableError) as exc:
                logger.warning("source=%s stopping_early=%r", self._source.id, str(exc))
                return f"{type(exc).__name__}: {exc}"
        return None

    def _apply_one(
        self, action: Action, sink: CalendarSink, calendar_id: str, tally: _Tally
    ) -> None:
        source = self._source.id
        remote_id = sink.remote_id_for(source, action.key)
        if action.kind is ActionKind.DELETE:
            assert action.record is not None  # noqa: S101 - the planner guarantees this.
            target = action.record.calendar_id or calendar_id
            # If it is already gone, the user did that. Recording it as our own removal
            # would let it be restored if the event ever returned to the source.
            remote = sink.get(target, remote_id)
            if remote is None or remote.deleted:
                self._store.mark_deleted_remotely(source, action.key, self._clock.now())
                tally.user_deleted += 1
                return
            sink.delete(target, remote_id)
            self._store.mark_removed(source, action.key, self._clock.now())
            tally.deleted += 1
            return

        assert action.event is not None  # noqa: S101 - the planner guarantees this.
        event = action.event
        target = (action.record.calendar_id if action.record else None) or calendar_id
        match action.kind:
            case ActionKind.CREATE:
                self._create(sink, target, remote_id, event, tally)
            case ActionKind.UPDATE:
                self._update(sink, target, remote_id, event, tally)
            case ActionKind.RESTORE:
                sink.restore(target, remote_id, event)
                self._store.mark_synced(event, remote_id, target, self._clock.now())
                tally.created += 1

    def _create(
        self, sink: CalendarSink, calendar_id: str, remote_id: str, event: Event, tally: _Tally
    ) -> None:
        try:
            sink.create(calendar_id, remote_id, event)
        except ConflictError:
            self._adopt(sink, calendar_id, remote_id, event, tally)
            return
        self._store.mark_synced(event, remote_id, calendar_id, self._clock.now())
        tally.created += 1

    def _adopt(
        self, sink: CalendarSink, calendar_id: str, remote_id: str, event: Event, tally: _Tally
    ) -> None:
        """Handle an ID that already exists: an earlier crash, or lost state."""
        remote = sink.get(calendar_id, remote_id)
        now = self._clock.now()
        if remote is None or remote.deleted:
            self._store.mark_user_deleted(event, remote_id, calendar_id, now)
            tally.user_deleted += 1
            return
        if remote.fingerprint != event.fingerprint:
            sink.update(calendar_id, remote_id, event)
            tally.updated += 1
        self._store.mark_synced(event, remote_id, calendar_id, now)

    def _update(
        self, sink: CalendarSink, calendar_id: str, remote_id: str, event: Event, tally: _Tally
    ) -> None:
        # Deleted events linger as tombstones that a patch could bring back, so check first.
        remote = sink.get(calendar_id, remote_id)
        if remote is None or remote.deleted:
            self._store.mark_user_deleted(event, remote_id, calendar_id, self._clock.now())
            tally.user_deleted += 1
            return
        sink.update(calendar_id, remote_id, event)
        self._store.mark_synced(event, remote_id, calendar_id, self._clock.now())
        tally.updated += 1

    def _report(
        self, plan: Plan, snapshot: SourceSnapshot, tally: _Tally, stopped: str | None
    ) -> SyncReport:
        # An incomplete snapshot is not partial: everything it did contain was applied, and a
        # permanently malformed row must not make the source look unhealthy forever.
        outcome = PARTIAL if stopped else SUCCESS
        detail = stopped or ("; ".join(snapshot.warnings[:3]) if snapshot.warnings else None)
        logger.info(
            "source=%s outcome=%s created=%d updated=%d deleted=%d failed=%d user_deleted=%d",
            self._source.id, outcome, tally.created, tally.updated, tally.deleted,
            tally.failed, tally.user_deleted,
        )  # fmt: skip
        return SyncReport(
            source=self._source.id,
            outcome=outcome,
            plan=plan,
            snapshot=snapshot,
            created=tally.created,
            updated=tally.updated,
            deleted=tally.deleted,
            failed=tally.failed,
            user_deleted=tally.user_deleted,
            detail=detail,
        )


__all__ = [
    "FAILED",
    "PARTIAL",
    "STOPPED_ON_REQUEST",
    "SUCCESS",
    "SyncPhase",
    "SyncProgress",
    "SyncReport",
    "SyncService",
]
