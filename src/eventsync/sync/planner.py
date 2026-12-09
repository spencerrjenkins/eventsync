"""Decide what to do. Pure: no I/O, no clock, no randomness."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from eventsync.domain.models import Event, EventRecord, RecordState, SourceSnapshot
from eventsync.sync.filters import EventFilter

_NOT_YET_ON_CALENDAR = frozenset({RecordState.PENDING, RecordState.DUPLICATE})


class ActionKind(StrEnum):
    DELETE = "delete"
    UPDATE = "update"
    RESTORE = "restore"
    CREATE = "create"


@dataclass(frozen=True, slots=True)
class Action:
    kind: ActionKind
    key: str
    event: Event | None = None  # None only for DELETE.
    record: EventRecord | None = None  # None only for a first CREATE.


@dataclass(frozen=True, slots=True)
class Policy:
    on_removed: Literal["keep", "delete"] = "keep"
    max_attempts: int = 5
    max_removal_fraction: float = 0.2
    collapse_duplicates: bool = True


@dataclass(frozen=True, slots=True)
class Plan:
    actions: tuple[Action, ...]
    duplicates: tuple[tuple[Event, str], ...] = ()  # Copies to remember, with their original.
    filtered_out: int = 0
    collapsed: int = 0
    gave_up: int = 0
    past: int = 0
    removals_blocked: int = 0


def build_plan(
    snapshot: SourceSnapshot,
    records: Mapping[str, EventRecord],
    event_filter: EventFilter,
    policy: Policy,
    now: datetime,
    *,
    covered_until: datetime | None = None,
) -> Plan:
    """Compare a source snapshot with remembered state and list what must change.

    ``covered_until`` is the end of the period the snapshot covers. An event beyond it
    says nothing by being absent.
    """
    distinct, collapsed, duplicates = _collapse(snapshot, records, event_filter, policy)
    filtered_out = gave_up = past = 0
    actions: list[Action] = []

    for event in distinct:
        record = records.get(event.key)
        if _exhausted(event, record, policy):
            gave_up += 1
            continue
        if event.ends_at <= now:
            # Nothing about an event that is over is worth a write.
            past += 1
            continue
        if record is None or record.state in _NOT_YET_ON_CALENDAR:
            if event_filter.accepts(event):
                actions.append(Action(ActionKind.CREATE, event.key, event, record))
            else:
                filtered_out += 1
        elif record.state is RecordState.REMOVED:
            actions.append(Action(ActionKind.RESTORE, event.key, event, record))
        elif record.state is RecordState.SYNCED and record.fingerprint != event.fingerprint:
            actions.append(Action(ActionKind.UPDATE, event.key, event, record))
        # USER_DELETED and unchanged SYNCED records need nothing.

    removals, blocked = _plan_removals(snapshot, records, policy, now, covered_until)
    actions.extend(removals)
    return Plan(
        actions=tuple(sorted(actions, key=_action_order)),
        duplicates=tuple(duplicates),
        filtered_out=filtered_out,
        collapsed=collapsed,
        gave_up=gave_up,
        past=past,
        removals_blocked=blocked,
    )


def _exhausted(event: Event, record: EventRecord | None, policy: Policy) -> bool:
    """Stop retrying an event the calendar keeps refusing, until the event changes."""
    return (
        record is not None
        and record.failure_count >= policy.max_attempts
        and record.failed_fingerprint == event.fingerprint
    )


def _collapse(
    snapshot: SourceSnapshot,
    records: Mapping[str, EventRecord],
    event_filter: EventFilter,
    policy: Policy,
) -> tuple[list[Event], int, list[tuple[Event, str]]]:
    """Drop cross-posted copies: same title, schedule and location, different key.

    Returns the events to consider, how many were dropped, and which new copies to remember.

    Copies are edited at different moments, so comparing them can only find a pair at the
    moment they match. A copy is therefore remembered, and stays suppressed while its
    original exists, however the two diverge. If the original is really gone, it takes over.

    Events with no location are never collapsed, since nothing shows they are the same event.
    A copy already on the calendar wins. Otherwise a copy the filter accepts is preferred, so
    an event cross-posted by a wanted and an unwanted group is not lost.
    """
    events = list(snapshot.events)
    if not policy.collapse_duplicates:
        return events, 0, []

    present = {event.key for event in events}
    suppressed = 0
    groups: defaultdict[tuple[str, object, str], list[Event]] = defaultdict(list)
    distinct: list[Event] = []
    for event in events:
        record = records.get(event.key)
        if (
            record is not None
            and record.state is RecordState.DUPLICATE
            and (record.duplicate_of in present or not snapshot.complete)
        ):
            suppressed += 1
        elif event.location:
            key = (event.title.casefold(), event.schedule, event.location.casefold())
            groups[key].append(event)
        else:
            distinct.append(event)

    duplicates: list[tuple[Event, str]] = []
    for group in groups.values():
        tracked = [e for e in group if _is_tracked(records.get(e.key))]
        accepted = [e for e in group if event_filter.accepts(e)]
        kept = tracked or [min(accepted or group, key=_by_key)]
        distinct.extend(kept)
        suppressed += len(group) - len(kept)
        if tracked or accepted:
            winner = min(kept, key=_by_key).key
            kept_keys = {e.key for e in kept}
            duplicates.extend((e, winner) for e in group if e.key not in kept_keys)
    return distinct, suppressed, duplicates


def _by_key(event: Event) -> str:
    return event.key


def _is_tracked(record: EventRecord | None) -> bool:
    return record is not None and record.state not in _NOT_YET_ON_CALENDAR


def _plan_removals(
    snapshot: SourceSnapshot,
    records: Mapping[str, EventRecord],
    policy: Policy,
    now: datetime,
    covered_until: datetime | None,
) -> tuple[list[Action], int]:
    if policy.on_removed != "delete" or not snapshot.complete:
        return [], 0

    present = {event.key for event in snapshot.events}
    # Past events drop out of feeds normally, so absence only means something for future
    # ones, and only within the period the snapshot actually covers.
    future_synced = [
        r
        for r in records.values()
        if r.state is RecordState.SYNCED
        and r.ends_at > now
        and (covered_until is None or r.starts_at <= covered_until)
    ]
    missing = [r for r in future_synced if r.key not in present]
    # A mass disappearance looks like a site problem, not mass cancellation.
    if len(missing) > len(future_synced) * policy.max_removal_fraction:
        return [], len(missing)
    return [Action(ActionKind.DELETE, r.key, None, r) for r in missing], 0


def _action_order(action: Action) -> tuple[int, str, str]:
    """Deletes, then updates, then creates soonest-first, so a quota stop hurts least."""
    rank = {
        ActionKind.DELETE: 0,
        ActionKind.UPDATE: 1,
        ActionKind.RESTORE: 2,
        ActionKind.CREATE: 3,
    }
    start = action.event.starts_at.isoformat() if action.event else ""
    return rank[action.kind], start, action.key
