"""What the first line says, and what it takes priority over."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from eventsync.config import AppConfig, SourceConfig
from eventsync.control.problems import FixAction, Problem, Severity
from eventsync.control.status import Inputs, Level, assess, pause_choices
from eventsync.daemon.runtime import ActiveSync, AgentStatus, Control, JobStatus
from eventsync.domain.ports import SourceStatus

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
SOURCE = SourceConfig(
    id="berkeley", type="livewhale", calendar_name="UC Berkeley Events", options={}
)
AGENT = AgentStatus(
    pid=1,
    started_at=NOW,
    updated_at=NOW,
    jobs=(JobStatus(source_id="berkeley", next_due=NOW + timedelta(hours=5)),),
)
GOOD = SourceStatus(
    source="berkeley",
    calendar_id="cal",
    last_attempt=NOW - timedelta(minutes=30),
    last_success=NOW - timedelta(minutes=30),
    last_error=None,
    counts={"synced": 1464, "duplicate": 156},
    last_outcome="success",
)
GOOGLE = Problem(
    Severity.ERROR, "Google needs you to sign in again", "x", FixAction.RECONNECT_GOOGLE
)


def inputs(**changes: object) -> Inputs:
    base = Inputs(
        now=NOW,
        config=AppConfig(sources=[SOURCE]),
        config_error=None,
        has_config_file=True,
        has_backup=False,
        agent_installed=True,
        agent=AGENT,
        control=Control(),
        source_status={"berkeley": GOOD},
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def failed(detail: str) -> dict[str, SourceStatus]:
    return {"berkeley": replace(GOOD, last_outcome="failed", last_error=detail)}


def test_healthy_states_when_it_last_ran_and_will_next_run() -> None:
    overview = assess(inputs())
    assert overview.level is Level.OK
    assert overview.headline == "Up to date"
    assert "30 minutes ago" in overview.detail
    assert "in 5 hours" in overview.detail
    assert overview.on_calendar == 1464
    assert overview.problems == ()


def test_no_config_file_offers_setup() -> None:
    overview = assess(inputs(has_config_file=False, config=None))
    assert overview.level is Level.SETUP
    assert overview.problems[0].action is FixAction.OPEN_ASSISTANT


class TestABrokenConfig:
    def test_explains_and_offers_the_file(self) -> None:
        overview = assess(inputs(config=None, config_error="bad key"))
        assert overview.level is Level.ATTENTION
        assert overview.problems[0].action is FixAction.OPEN_CONFIG
        assert overview.problems[0].explanation == "bad key"

    def test_offers_a_backup_when_there_is_one(self) -> None:
        overview = assess(inputs(config=None, config_error="bad", has_backup=True))
        assert overview.problems[0].action is FixAction.RESTORE_CONFIG


class TestPriority:
    def test_a_running_sync_shows_progress_even_with_a_problem(self) -> None:
        active = ActiveSync(source_id="berkeley", started_at=NOW, total=200, done=12)
        overview = assess(inputs(agent=AGENT.model_copy(update={"active": active}),
                                 source_status=failed("AuthError: nope")))  # fmt: skip
        assert overview.level is Level.SYNCING
        assert overview.detail == "12 of 200 changes"
        assert overview.problems

    def test_a_sync_from_this_app_counts_as_running(self) -> None:
        active = ActiveSync(source_id="berkeley", started_at=NOW)
        overview = assess(inputs(local_active=active))
        assert overview.level is Level.SYNCING
        assert overview.active == active

    def test_an_error_outranks_being_paused(self) -> None:
        overview = assess(inputs(google_problem=GOOGLE, control=Control(paused_indefinitely=True)))
        assert overview.level is Level.ATTENTION
        assert overview.paused

    def test_paused_outranks_being_off(self) -> None:
        overview = assess(inputs(agent=None, agent_installed=False,
                                 control=Control(paused_indefinitely=True)))  # fmt: skip
        assert overview.level is Level.PAUSED

    def test_several_errors_are_counted(self) -> None:
        overview = assess(inputs(google_problem=GOOGLE,
                                 source_status=failed("SourceError: changed")))  # fmt: skip
        assert overview.headline == "2 problems need your attention"


class TestPause:
    def test_a_timed_pause_says_until_when(self) -> None:
        until = NOW + timedelta(hours=2)
        overview = assess(inputs(control=Control(paused_until=until)))
        assert overview.level is Level.PAUSED
        assert overview.headline.startswith("Paused until ")
        assert "resume by itself" in overview.detail

    def test_an_indefinite_pause_says_it_needs_resuming(self) -> None:
        overview = assess(inputs(control=Control(paused_indefinitely=True)))
        assert overview.headline == "Paused"
        assert "until you resume" in overview.detail

    def test_an_expired_pause_is_not_a_pause(self) -> None:
        overview = assess(inputs(control=Control(paused_until=NOW - timedelta(seconds=1))))
        assert overview.level is Level.OK
        assert not overview.paused
        assert overview.paused_until is None

    def test_the_choices_end_with_until_resumed_and_are_otherwise_in_the_future(self) -> None:
        choices = pause_choices(NOW)
        assert choices[-1][1] is None
        for _name, until in choices[:-1]:
            assert until is not None
            assert until > NOW


class TestTheAgent:
    def test_off(self) -> None:
        overview = assess(inputs(agent=None, agent_installed=False))
        assert overview.level is Level.OFF
        assert "Sync Now" in overview.detail

    def test_installed_but_not_running_is_a_warning(self) -> None:
        assert assess(inputs(agent=None, agent_installed=True)).level is Level.WARNING

    def test_a_config_it_rejected_is_reported(self) -> None:
        agent = AGENT.model_copy(update={"config_error": "bad interval"})
        overview = assess(inputs(agent=agent))
        assert overview.problems[0].title == "Background sync is using its previous settings"


class TestRunResults:
    @pytest.mark.parametrize("detail", ["stopped on request", "stopped at the limit of 5"])
    def test_a_run_stopped_on_purpose_is_not_a_problem(self, detail: str) -> None:
        status = {"berkeley": replace(GOOD, last_outcome="partial", last_error=detail)}
        assert assess(inputs(source_status=status)).problems == ()

    def test_a_run_stopped_by_a_quota_is_mentioned_without_alarm(self) -> None:
        status = {
            "berkeley": replace(
                GOOD, last_outcome="partial", last_error="QuotaExceededError: daily limit"
            )
        }
        overview = assess(inputs(source_status=status))
        assert overview.level is Level.OK
        assert overview.problems[0].severity is Severity.INFO

    def test_a_transient_failure_is_only_a_warning(self) -> None:
        overview = assess(inputs(source_status=failed("SourceUnavailableError: 503")))
        assert overview.level is Level.WARNING

    def test_refused_events_are_counted(self) -> None:
        status = {"berkeley": replace(GOOD, refused=3)}
        overview = assess(inputs(source_status=status))
        assert overview.problems[0].title.startswith("Google refused 3 events")
        assert overview.problems[0].action is FixAction.SHOW_REFUSED

    def test_one_cause_affecting_several_sites_appears_once(self) -> None:
        other = SOURCE.model_copy(update={"id": "other", "calendar_name": "Other"})
        statuses = {
            "berkeley": replace(GOOD, last_outcome="failed", last_error="AuthError: a"),
            "other": replace(
                GOOD, source="other", last_outcome="failed", last_error="AuthError: b"
            ),
        }
        overview = assess(inputs(config=AppConfig(sources=[SOURCE, other]), source_status=statuses))
        assert len(overview.problems) == 1

    def test_a_site_turned_off_raises_no_problems(self) -> None:
        off = SOURCE.model_copy(update={"enabled": False})
        overview = assess(inputs(config=AppConfig(sources=[off]),
                                 source_status=failed("AuthError: x")))  # fmt: skip
        assert overview.problems == ()
        assert overview.level is Level.OFF
        assert overview.sources[0].summary == "Turned off"


class TestStaleness:
    def old(self, hours: int) -> dict[str, SourceStatus]:
        return {"berkeley": replace(GOOD, last_success=NOW - timedelta(hours=hours))}

    def test_long_silence_is_noticed(self) -> None:
        overview = assess(inputs(source_status=self.old(19)))
        assert overview.level is Level.WARNING
        assert "hasn't synced for a while" in overview.headline

    def test_a_normal_gap_is_not(self) -> None:
        assert assess(inputs(source_status=self.old(17))).level is Level.OK

    def test_not_while_paused(self) -> None:
        overview = assess(inputs(source_status=self.old(100),
                                 control=Control(paused_indefinitely=True)))  # fmt: skip
        assert overview.level is Level.PAUSED


def test_a_state_database_problem_is_reported() -> None:
    overview = assess(inputs(state_error="database disk image is malformed"))
    assert overview.level is Level.ATTENTION
    assert overview.problems[0].technical == "database disk image is malformed"


def test_never_synced_says_so() -> None:
    fresh = SourceStatus("berkeley", None, None, None, None, {})
    overview = assess(inputs(source_status={"berkeley": fresh}))
    assert overview.headline == "Ready"
    assert overview.sources[0].summary == "Hasn't synced yet"


def test_no_sites() -> None:
    overview = assess(inputs(config=AppConfig(sources=[]), source_status={}))
    assert overview.level is Level.OFF
    assert overview.headline == "No sites are turned on"
