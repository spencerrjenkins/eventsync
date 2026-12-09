"""Check every prerequisite for real. The Health Check and ``eventsync doctor`` share this."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta

from eventsync.app import build_sink, build_source
from eventsync.config import AppConfig, AppPaths, SourceConfig
from eventsync.control.problems import CALENDAR_API_URL, FixAction
from eventsync.domain.errors import AuthError, CalendarGoneError, EventSyncError
from eventsync.domain.models import TimeWindow
from eventsync.domain.ports import Clock
from eventsync.sinks.google.auth import load_credentials
from eventsync.sources.registry import available_types
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support.http import HttpClient

_WINDOW = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    passed: bool
    detail: str = ""
    fix: FixAction = FixAction.NONE
    url: str | None = None
    advisory: bool = False  # Worth knowing, but does not count as a failure.
    source_id: str | None = None


def run_checks(
    load: Callable[[], AppConfig],
    paths: AppPaths,
    http: HttpClient,
    clock: Clock,
    agent_running: Callable[[], bool] | None = None,
) -> Iterator[Check]:
    """Yield results as they arrive, as some of them take seconds. Writes nothing."""
    try:
        config = load()
    except EventSyncError as exc:
        yield Check("config", False, str(exc), FixAction.OPEN_CONFIG)
        return
    yield Check("config", True, str(paths.config_file))
    yield Check("source types", True, ", ".join(available_types()))

    secrets = config.google.client_secrets_file
    yield Check(
        "client secrets",
        secrets.is_file(),
        str(secrets),
        FixAction.OPEN_ASSISTANT if not secrets.is_file() else FixAction.NONE,
    )
    scopes = config.required_scopes()
    try:
        load_credentials(paths.token_file, scopes)
        yield Check("google token", True, ", ".join(s.rsplit("/", 1)[-1] for s in scopes))
    except AuthError as exc:
        yield Check("google token", False, str(exc), FixAction.RECONNECT_GOOGLE)
    except EventSyncError as exc:
        yield Check("google token", False, str(exc))

    store = SqliteStateStore(paths.state_db)
    try:
        for source in config.enabled_sources:
            yield _check_source(source, http, clock)
            known = store.calendar_id(source.id)
            if known and paths.token_file.is_file():
                try:
                    build_sink(config, source, paths, clock).resolve_calendar(known)
                    yield Check(f"calendar for {source.id}", True, known, source_id=source.id)
                except EventSyncError as exc:
                    yield Check(
                        f"calendar for {source.id}",
                        False,
                        str(exc),
                        _calendar_fix(exc),
                        CALENDAR_API_URL if "Calendar API" in str(exc) else None,
                        source_id=source.id,
                    )
    finally:
        store.close()
    if agent_running is not None:
        running = agent_running()
        yield Check(
            "background agent",
            running,
            "running" if running else "not running",
            FixAction.NONE if running else FixAction.START_AGENT,
            advisory=True,
        )


def _calendar_fix(error: EventSyncError) -> FixAction:
    """Starting over makes a new calendar, so offer it only if the old one really is gone."""
    if isinstance(error, CalendarGoneError):
        return FixAction.START_OVER
    if isinstance(error, AuthError):
        # Signing in again can't turn on an API that is off in the Google Cloud project.
        return FixAction.OPEN_URL if "Calendar API" in str(error) else FixAction.RECONNECT_GOOGLE
    return FixAction.NONE


def _check_source(source: SourceConfig, http: HttpClient, clock: Clock) -> Check:
    name = f"source {source.id}"
    try:
        now = clock.now()
        snapshot = build_source(source, http, clock).fetch(TimeWindow(now, now + _WINDOW))
    except EventSyncError as exc:
        return Check(name, False, str(exc), source_id=source.id)
    found = len(snapshot.events)
    return Check(name, bool(found), f"{found} events in the next week", source_id=source.id)
