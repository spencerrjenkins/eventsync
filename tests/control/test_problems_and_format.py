from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from eventsync.config import SourceConfig
from eventsync.control import format as fmt
from eventsync.control.problems import (
    FIX_LABELS,
    FixAction,
    Severity,
    explain_failure,
    split_detail,
)
from eventsync.control.setup import SetupState, SetupStep
from eventsync.sinks.google.auth import TokenState

SOURCE = SourceConfig(id="b", type="livewhale", calendar_name="Berkeley", options={})
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("detail", "severity", "action"),
    [
        ("AuthError: Google rejected", Severity.ERROR, FixAction.RECONNECT_GOOGLE),
        ("AuthError: HTTP 403; enable the Calendar API: see", Severity.ERROR, FixAction.OPEN_URL),
        ("CalendarGoneError: calendar x", Severity.ERROR, FixAction.START_OVER),
        ("ConfigError: bad option", Severity.ERROR, FixAction.OPEN_CONFIG),
        ("QuotaExceededError: limit", Severity.INFO, FixAction.NONE),
        ("RateLimitedError: slow", Severity.INFO, FixAction.NONE),
        ("SinkUnavailableError: reset", Severity.WARNING, FixAction.NONE),
        ("SourceUnavailableError: 503", Severity.WARNING, FixAction.NONE),
        ("SourceError: changed", Severity.ERROR, FixAction.NONE),
        ("KeyError: 'x'", Severity.ERROR, FixAction.NONE),
        ("no type at all", Severity.ERROR, FixAction.NONE),
    ],
)
def test_each_failure_maps_to_a_severity_and_a_fix(
    detail: str, severity: Severity, action: FixAction
) -> None:
    problem = explain_failure(detail, SOURCE)
    assert (problem.severity, problem.action) == (severity, action)
    assert problem.technical == detail
    assert problem.source_id == "b"


@pytest.mark.parametrize(
    "detail",
    ["AuthError: x", "CalendarGoneError: x", "RateLimitedError: x", "SourceUnavailableError: x"],
)
def test_the_main_message_never_shows_raw_error_names(detail: str) -> None:
    problem = explain_failure(detail, SOURCE)
    assert "Error" not in problem.title
    assert "Error" not in problem.explanation


def test_every_fix_with_a_button_has_a_label() -> None:
    assert set(FixAction) - set(FIX_LABELS) == {FixAction.NONE}


def test_split_detail_does_not_mistake_a_sentence_for_a_type() -> None:
    assert split_detail("AuthError: x") == ("AuthError", "x")
    assert split_detail("stopped: because") == (None, "stopped: because")
    assert split_detail("plain") == (None, "plain")


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (10, "less than a minute"),
        (60, "1 minute"),
        (90 * 60, "2 hours"),
        (3 * 3600, "3 hours"),
        (3 * 86400, "3 days"),
    ],
)
def test_duration(seconds: int, words: str) -> None:
    assert fmt.duration(timedelta(seconds=seconds)) == words


def test_ago_and_until() -> None:
    assert fmt.ago(None, NOW) == "never"
    assert fmt.ago(NOW, NOW) == "just now"
    assert fmt.ago(NOW - timedelta(hours=2), NOW) == "2 hours ago"
    assert fmt.until(NOW + timedelta(hours=2), NOW) == "in 2 hours"
    assert fmt.until(NOW - timedelta(hours=2), NOW) == "soon"
    assert fmt.until(None, NOW) == "soon"


def test_when_names_the_day_only_if_needed() -> None:
    now = NOW.astimezone()
    today = now.replace(hour=15, minute=0)
    assert fmt.when(today, now) == "3:00 PM"
    assert fmt.when(today + timedelta(days=1), now) == "tomorrow at 3:00 PM"
    assert fmt.when(today - timedelta(days=1), now) == "yesterday at 3:00 PM"
    assert fmt.when(today + timedelta(days=5), now).endswith("at 3:00 PM")
    assert str(now.year + 1) in fmt.when(today + timedelta(days=30), now)


@pytest.mark.parametrize(
    ("delta", "words"),
    [
        (timedelta(hours=6), "every 6 hours"),
        (timedelta(hours=1), "every hour"),
        (timedelta(days=1), "every day"),
        (timedelta(minutes=45), "every 45 minutes"),
        (timedelta(seconds=90), "every 90 seconds"),
    ],
)
def test_interval_phrase(delta: timedelta, words: str) -> None:
    assert fmt.interval_phrase(delta) == words


def test_plural_and_estimates() -> None:
    assert fmt.plural(1, "event") == "1 event"
    assert fmt.plural(1464, "event") == "1,464 events"
    assert fmt.plural(2, "copy", "copies") == "2 copies"
    assert fmt.write_estimate(1464, 2.0) == "12 minutes"
    assert fmt.short_duration(timedelta(seconds=40)) == "40s"
    assert fmt.short_duration(timedelta(minutes=12)) == "12m"
    assert fmt.short_duration(timedelta(hours=2)) == "2h"


def state(**changes: object) -> SetupState:
    values: dict[str, object] = {
        "has_config": True,
        "has_credentials": True,
        "token": TokenState.PRESENT,
        "has_synced": True,
        "agent_installed": True,
    }
    values.update(changes)
    return SetupState(**values)  # type: ignore[arg-type]


def test_setup_finds_the_first_unfinished_step() -> None:
    assert state().complete
    assert state(agent_installed=False).next_step is SetupStep.BACKGROUND
    assert state(has_synced=False).next_step is SetupStep.FIRST_SYNC
    assert state(token=TokenState.INSUFFICIENT).next_step is SetupStep.CONNECT
    assert state(has_credentials=False, has_config=False).next_step is SetupStep.CONFIG
