"""User-configured rules for which events get added."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from eventsync.domain.models import Event


@dataclass(frozen=True)
class EventFilter:
    """Decides whether a new event should be added to the calendar.

    Within one facet, any matching value is enough. Across facets, all ``include``
    rules must match. Any ``exclude`` match rejects the event. Comparison ignores case.
    """

    include: Mapping[str, frozenset[str]] = field(default_factory=dict)
    exclude: Mapping[str, frozenset[str]] = field(default_factory=dict)
    title_exclude: tuple[re.Pattern[str], ...] = ()

    @classmethod
    def build(
        cls,
        include: Mapping[str, list[str]] | None = None,
        exclude: Mapping[str, list[str]] | None = None,
        title_exclude: list[str] | None = None,
    ) -> EventFilter:
        return cls(
            include=_normalize(include or {}),
            exclude=_normalize(exclude or {}),
            title_exclude=tuple(re.compile(p, re.IGNORECASE) for p in title_exclude or ()),
        )

    def accepts(self, event: Event) -> bool:
        facets = {name: {v.casefold() for v in vals} for name, vals in event.facets.items()}
        if any(facets.get(name, set()) & vals for name, vals in self.exclude.items()):
            return False
        if any(p.search(event.title) for p in self.title_exclude):
            return False
        return all(facets.get(name, set()) & vals for name, vals in self.include.items())


def _normalize(rules: Mapping[str, list[str]]) -> dict[str, frozenset[str]]:
    return {name: frozenset(v.casefold() for v in vals) for name, vals in rules.items()}
