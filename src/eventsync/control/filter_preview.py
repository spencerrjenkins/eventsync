"""Show the effect of filter rules at once, using events already fetched. Pure."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from eventsync.app import filter_for, policy_for
from eventsync.config import FilterConfig, SourceConfig
from eventsync.domain.models import Event, EventRecord, RecordState, SourceSnapshot
from eventsync.sync.planner import ActionKind, build_plan


class Decision(Enum):
    ADD = "Will be added"
    ON_CALENDAR = "On your calendar"
    HIDDEN = "Filtered out"
    COPY = "Cross-posted copy"
    DELETED = "Deleted by you"
    OVER = "Already over"
    REFUSED = "Refused by Google"


@dataclass(frozen=True, slots=True)
class PreviewRow:
    event: Event
    decision: Decision


@dataclass(frozen=True, slots=True)
class FilterPreview:
    rows: tuple[PreviewRow, ...]
    counts: Mapping[Decision, int]
    # Events already added that the rules would now reject. Filters do not remove these.
    kept_though_filtered: int = 0

    def count(self, decision: Decision) -> int:
        return self.counts.get(decision, 0)


def facet_values(snapshot: SourceSnapshot) -> dict[str, list[tuple[str, int]]]:
    """List each facet's values, most common first, with how many events carry each."""
    counters: dict[str, Counter[str]] = {}
    for event in snapshot.events:
        for facet, values in event.facets.items():
            counters.setdefault(facet, Counter()).update(values)
    return {
        facet: sorted(counter.items(), key=lambda item: (-item[1], item[0].casefold()))
        for facet, counter in sorted(counters.items())
    }


def evaluate(
    snapshot: SourceSnapshot,
    records: Mapping[str, EventRecord],
    rules: FilterConfig,
    source: SourceConfig,
    now: datetime,
) -> FilterPreview:
    """Classify every event as the sync itself would, given these rules.

    Uses the real planner, so this cannot drift from what a sync goes on to do.
    """
    event_filter = filter_for(rules)
    plan = build_plan(snapshot, records, event_filter, policy_for(source), now)
    adding = {a.key for a in plan.actions if a.kind in (ActionKind.CREATE, ActionKind.RESTORE)}

    rows: list[PreviewRow] = []
    kept_though_filtered = 0
    for event in sorted(snapshot.events, key=lambda e: (e.starts_at, e.key)):
        record = records.get(event.key)
        accepted = event_filter.accepts(event)
        if event.key in adding:
            decision = Decision.ADD
        elif record is not None and record.state is RecordState.SYNCED:
            decision = Decision.ON_CALENDAR
            if not accepted and event.ends_at > now:
                kept_though_filtered += 1
        elif record is not None and record.state is RecordState.USER_DELETED:
            decision = Decision.DELETED
        elif event.ends_at <= now:
            decision = Decision.OVER
        elif record is not None and record.failure_count >= source.max_attempts:
            decision = Decision.REFUSED
        elif not accepted:
            decision = Decision.HIDDEN
        else:
            decision = Decision.COPY
        rows.append(PreviewRow(event, decision))
    return FilterPreview(
        tuple(rows),
        Counter(row.decision for row in rows),
        kept_though_filtered,
    )
