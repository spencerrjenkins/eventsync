from __future__ import annotations

from eventsync.sync.filters import EventFilter
from tests.builders import event


def tagged(**facets: set[str]) -> object:
    return event(facets={name: frozenset(values) for name, values in facets.items()})


def test_empty_filter_accepts_everything() -> None:
    assert EventFilter.build().accepts(event())


def test_include_requires_a_match_case_insensitively() -> None:
    rule = EventFilter.build(include={"event_type": ["lectures"]})
    assert rule.accepts(tagged(event_type={"Lectures"}))  # type: ignore[arg-type]
    assert not rule.accepts(tagged(event_type={"Films"}))  # type: ignore[arg-type]
    assert not rule.accepts(event())


def test_include_ors_within_a_facet_and_ands_across_facets() -> None:
    rule = EventFilter.build(include={"event_type": ["A", "B"], "audience": ["Public"]})
    assert rule.accepts(tagged(event_type={"B"}, audience={"Public"}))  # type: ignore[arg-type]
    assert not rule.accepts(tagged(event_type={"B"}))  # type: ignore[arg-type]


def test_exclude_beats_include() -> None:
    rule = EventFilter.build(include={"group": ["Library"]}, exclude={"tag": ["Exhibit"]})
    assert not rule.accepts(tagged(group={"Library"}, tag={"exhibit"}))  # type: ignore[arg-type]


def test_title_exclude_is_a_case_insensitive_search() -> None:
    rule = EventFilter.build(title_exclude=["^open rec"])
    assert not rule.accepts(event(title="Open Rec Basketball"))
    assert rule.accepts(event(title="Not Open Rec"))
