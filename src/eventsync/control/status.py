"""Decide what to tell the person about the state of things. Pure: it reads nothing."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum

from eventsync.config import AppConfig, SourceConfig
from eventsync.control import format as fmt
from eventsync.control.problems import (
    FixAction,
    Problem,
    Severity,
    explain_failure,
    refused_problem,
)
from eventsync.daemon.runtime import ActiveSync, AgentStatus, Control, JobStatus
from eventsync.domain.models import RecordState
from eventsync.domain.ports import SourceStatus
from eventsync.sync.service import FAILED, PARTIAL, STOPPED_ON_REQUEST

_STALE_AFTER_INTERVALS = 3


class Level(Enum):
    SETUP = "setup"
    ATTENTION = "attention"
    WARNING = "warning"
    SYNCING = "syncing"
    PAUSED = "paused"
    OFF = "off"
    OK = "ok"


@dataclass(frozen=True, slots=True)
class SourceCard:
    source_id: str
    name: str
    enabled: bool
    summary: str  # One line: last result and next time.
    last_success: datetime | None
    next_due: datetime | None
    on_calendar: int
    refused: int
    has_problem: bool
    calendar_id: str | None = None


@dataclass(frozen=True, slots=True)
class Overview:
    level: Level
    headline: str
    detail: str
    problems: tuple[Problem, ...] = ()
    sources: tuple[SourceCard, ...] = ()
    active: ActiveSync | None = None
    agent_installed: bool = False
    agent_running: bool = False
    paused: bool = False
    paused_until: datetime | None = None
    on_calendar: int = 0


@dataclass(frozen=True, slots=True)
class Inputs:
    """Everything the assessment depends on, gathered by the caller."""

    now: datetime
    config: AppConfig | None
    config_error: str | None
    has_config_file: bool
    has_backup: bool
    agent_installed: bool
    agent: AgentStatus | None
    control: Control
    source_status: Mapping[str, SourceStatus] = field(default_factory=dict)
    google_problem: Problem | None = None
    state_error: str | None = None
    local_active: ActiveSync | None = None


def display_name(source: SourceConfig) -> str:
    return source.calendar_name or source.id


def assess(inputs: Inputs) -> Overview:
    if not inputs.has_config_file:
        return Overview(
            Level.SETUP,
            "Welcome to eventsync",
            "A few short steps connect events.berkeley.edu to your Google Calendar.",
            problems=(
                Problem(
                    Severity.INFO,
                    "Not set up yet",
                    "The Setup Assistant walks you through it.",
                    FixAction.OPEN_ASSISTANT,
                ),
            ),
        )
    is_paused = inputs.control.is_paused(inputs.now)
    paused_until = inputs.control.paused_until if is_paused else None
    agent_running = inputs.agent is not None
    if inputs.config is None:
        action = FixAction.RESTORE_CONFIG if inputs.has_backup else FixAction.OPEN_CONFIG
        message = inputs.config_error or "The settings file could not be read."
        return Overview(
            Level.ATTENTION,
            "The settings file has a problem",
            "Background sync keeps its previous settings until this is fixed."
            if agent_running
            else "Nothing can sync until this is fixed.",
            problems=(
                Problem(
                    Severity.ERROR,
                    "The settings file can't be used",
                    message,
                    action,
                    technical=message,
                ),
            ),
            agent_installed=inputs.agent_installed,
            agent_running=agent_running,
            paused=is_paused,
            paused_until=paused_until,
        )

    cards, problems = _source_views(inputs)
    if inputs.state_error:
        problems.insert(
            0,
            Problem(
                Severity.ERROR,
                "The sync history can't be read",
                "eventsync can't tell what it has already added, so it won't add anything "
                "until this is resolved. See docs/operations.md.",
                technical=inputs.state_error,
            ),
        )
    if inputs.google_problem:
        problems.insert(0, inputs.google_problem)
    problems = _deduplicated(problems)
    if inputs.agent is not None and inputs.agent.config_error:
        problems.append(
            Problem(
                Severity.WARNING,
                "Background sync is using its previous settings",
                inputs.agent.config_error,
                FixAction.OPEN_CONFIG,
            )
        )

    level, headline, detail = _headline(inputs, cards, problems)
    return Overview(
        level,
        headline,
        detail,
        problems=tuple(sorted(problems, key=_severity_rank)),
        sources=tuple(cards),
        active=inputs.local_active or (inputs.agent.active if inputs.agent else None),
        agent_installed=inputs.agent_installed,
        agent_running=agent_running,
        paused=is_paused,
        paused_until=paused_until,
        on_calendar=sum(card.on_calendar for card in cards),
    )


def _severity_rank(problem: Problem) -> int:
    return {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}[problem.severity]


def _deduplicated(problems: Sequence[Problem]) -> list[Problem]:
    """One root cause should appear once: Google's sign-in affects every site alike."""
    seen: set[tuple[str, FixAction]] = set()
    result: list[Problem] = []
    for problem in problems:
        identity = (problem.title, problem.action)
        if identity not in seen:
            seen.add(identity)
            result.append(problem)
    return result


def _source_views(inputs: Inputs) -> tuple[list[SourceCard], list[Problem]]:
    assert inputs.config is not None  # noqa: S101 - the caller checked.
    due = {job.source_id: job.next_due for job in (inputs.agent.jobs if inputs.agent else ())}
    cards: list[SourceCard] = []
    problems: list[Problem] = []
    for source in inputs.config.sources:
        status = inputs.source_status.get(source.id)
        own = _source_problems(source, status, inputs) if source.enabled else []
        problems.extend(own)
        counts = status.counts if status else {}
        cards.append(
            SourceCard(
                source_id=source.id,
                name=display_name(source),
                enabled=source.enabled,
                summary=_summary(source, status, due.get(source.id), inputs),
                last_success=status.last_success if status else None,
                next_due=due.get(source.id),
                on_calendar=counts.get(RecordState.SYNCED.value, 0),
                refused=status.refused if status else 0,
                has_problem=any(p.severity is not Severity.INFO for p in own),
                calendar_id=status.calendar_id if status else None,
            )
        )
    return cards, problems


def _source_problems(
    source: SourceConfig, status: SourceStatus | None, inputs: Inputs
) -> list[Problem]:
    found: list[Problem] = []
    if status is None:
        job = _agent_job(inputs, source.id)
        if job is not None and job.consecutive_failures and job.last_error:
            found.append(explain_failure(job.last_error, source))
        return found
    if status.last_error and (
        status.last_outcome == FAILED
        or (status.last_outcome == PARTIAL and _is_failure_detail(status.last_error))
    ):
        found.append(explain_failure(status.last_error, source))
    if status.refused:
        found.append(refused_problem(status.refused, source))
    job = _agent_job(inputs, source.id)
    if not found and job is not None and job.consecutive_failures and job.last_error:
        # A failure before a run even starts appears only here, not in the history.
        found.append(explain_failure(job.last_error, source))
    if (
        inputs.agent is not None
        and not inputs.control.is_paused(inputs.now)
        and status.last_success is not None
        and inputs.now - status.last_success > source.interval * _STALE_AFTER_INTERVALS
        and not found
    ):
        found.append(
            Problem(
                Severity.WARNING,
                f"{display_name(source)} hasn't synced for a while",
                f"The last success was {fmt.ago(status.last_success, inputs.now)}, though it "
                f"should sync {fmt.interval_phrase(source.interval)}.",
                source_id=source.id,
            )
        )
    return found


def _agent_job(inputs: Inputs, source_id: str) -> JobStatus | None:
    jobs = inputs.agent.jobs if inputs.agent else ()
    return next((job for job in jobs if job.source_id == source_id), None)


def _is_failure_detail(detail: str) -> bool:
    """A run stopped by a limit or by request is not a failure; one stopped by an error is."""
    return detail != STOPPED_ON_REQUEST and not detail.startswith("stopped at")


def _summary(
    source: SourceConfig,
    status: SourceStatus | None,
    next_due: datetime | None,
    inputs: Inputs,
) -> str:
    if not source.enabled:
        return "Turned off"
    if status is None or status.last_attempt is None:
        return "Hasn't synced yet"
    parts = [f"Synced {fmt.ago(status.last_success, inputs.now)}"]
    if status.last_success is None:
        parts = ["Hasn't synced successfully yet"]
    if inputs.control.is_paused(inputs.now):
        parts.append("paused")
    elif inputs.agent is not None and next_due is not None:
        parts.append(f"next {fmt.until(next_due, inputs.now)}")
    return " · ".join(parts)


def _headline(
    inputs: Inputs, cards: Sequence[SourceCard], problems: Sequence[Problem]
) -> tuple[Level, str, str]:
    active = inputs.local_active or (inputs.agent.active if inputs.agent else None)
    if active is not None:
        return Level.SYNCING, *_syncing_text(active, cards)

    errors = [p for p in problems if p.severity is Severity.ERROR]
    if errors:
        if len(errors) == 1:
            return Level.ATTENTION, errors[0].title, errors[0].explanation
        return (
            Level.ATTENTION,
            f"{len(errors)} problems need your attention",
            "They're listed below, each with what to do about it.",
        )

    if inputs.control.is_paused(inputs.now):
        if inputs.control.paused_indefinitely or inputs.control.paused_until is None:
            return Level.PAUSED, "Paused", "Background sync stays off until you resume it."
        return (
            Level.PAUSED,
            f"Paused until {fmt.when(inputs.control.paused_until, inputs.now)}",
            "Background sync will resume by itself then.",
        )

    enabled = [card for card in cards if card.enabled]
    if not enabled:
        return Level.OFF, "No sites are turned on", "Add or turn on a site to start syncing."

    last = _latest(card.last_success for card in enabled)
    last_text = f"Last synced {fmt.ago(last, inputs.now)}." if last else "Nothing has synced yet."

    warnings = [p for p in problems if p.severity is Severity.WARNING]
    if warnings:
        return Level.WARNING, warnings[0].title, warnings[0].explanation

    if inputs.agent is None:
        if inputs.agent_installed:
            return (
                Level.WARNING,
                "Background sync isn't running",
                f"It's turned on, but isn't running at the moment. {last_text}",
            )
        return (
            Level.OFF,
            "Background sync is off",
            f"Events are only added when you click Sync Now. {last_text}",
        )

    upcoming = _earliest(card.next_due for card in enabled)
    next_text = f" Next sync {fmt.until(upcoming, inputs.now)}." if upcoming else ""
    if last is None:
        return Level.OK, "Ready", f"The first sync will start shortly.{next_text}"
    return Level.OK, "Up to date", f"{last_text}{next_text}"


def _syncing_text(active: ActiveSync, cards: Sequence[SourceCard]) -> tuple[str, str]:
    name = next((c.name for c in cards if c.source_id == active.source_id), active.source_id)
    if active.total:
        return f"Syncing {name}", f"{active.done:,} of {fmt.plural(active.total, 'change')}"
    return f"Syncing {name}", "Reading the latest events from the website…"


def _latest(values: Iterable[datetime | None]) -> datetime | None:
    return max((v for v in values if v is not None), default=None)


def _earliest(values: Iterable[datetime | None]) -> datetime | None:
    return min((v for v in values if v is not None), default=None)


def pause_choices(now: datetime) -> list[tuple[str, datetime | None]]:
    """The offered pause lengths. None means until resumed."""
    local = now.astimezone()
    tomorrow = (local + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    return [
        ("For 1 Hour", now + timedelta(hours=1)),
        ("Until Tomorrow Morning", tomorrow),
        ("For 1 Week", now + timedelta(days=7)),
        ("Until I Resume", None),
    ]
