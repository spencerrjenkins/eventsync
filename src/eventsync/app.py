"""Composition root: the only module that knows which concrete classes are in use."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

import google_auth_httplib2
import httplib2
from googleapiclient.discovery import build
from pydantic import ValidationError

from eventsync.config import AppConfig, AppPaths, FilterConfig, SourceConfig
from eventsync.domain.errors import ConfigError
from eventsync.domain.ports import CalendarSink, Clock, EventSource
from eventsync.sinks.google.auth import load_credentials
from eventsync.sinks.google.sink import CalendarTarget, GoogleCalendarSink
from eventsync.sources.registry import SourceContext, load_plugin
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support.http import HttpClient
from eventsync.sync.filters import EventFilter
from eventsync.sync.planner import Plan, Policy
from eventsync.sync.service import SyncProgress, SyncService

_GOOGLE_TIMEOUT_SECONDS = 60


def build_source(config: SourceConfig, http: HttpClient, clock: Clock) -> EventSource:
    """Instantiate a source from config, validating its type-specific options."""
    plugin = load_plugin(config.type)
    try:
        options = plugin.options_model.model_validate(config.options)
    except ValidationError as exc:
        raise ConfigError(f"source {config.id!r} options: {exc.errors()[0]['msg']}") from exc
    return plugin.build(options, SourceContext(config.id, http, clock))


def google_service(paths: AppPaths, scopes: list[str]) -> Any:
    credentials = load_credentials(paths.token_file, scopes)
    authorized = google_auth_httplib2.AuthorizedHttp(
        credentials, http=httplib2.Http(timeout=_GOOGLE_TIMEOUT_SECONDS)
    )
    return build("calendar", "v3", http=authorized, cache_discovery=False)


def build_sink(
    config: AppConfig, source: SourceConfig, paths: AppPaths, clock: Clock
) -> CalendarSink:
    target = CalendarTarget(
        calendar_id=source.calendar_id,
        name=source.calendar_name,
        timezone=source.calendar_timezone,
    )
    service = google_service(paths, config.required_scopes())
    return GoogleCalendarSink(service, target, sleep=clock.sleep)


def policy_for(source: SourceConfig) -> Policy:
    return Policy(
        on_removed=source.on_removed,
        max_attempts=source.max_attempts,
        max_removal_fraction=source.max_removal_fraction,
        collapse_duplicates=source.collapse_duplicates,
    )


def filter_for(config: FilterConfig) -> EventFilter:
    return EventFilter.build(
        include=config.include,
        exclude=config.exclude,
        title_exclude=config.title_exclude,
    )


def build_service(
    config: AppConfig,
    source_config: SourceConfig,
    paths: AppPaths,
    store: SqliteStateStore,
    http: HttpClient,
    clock: Clock,
    *,
    should_stop: Callable[[], bool] = lambda: False,
    on_progress: Callable[[SyncProgress], None] = lambda _progress: None,
    on_plan: Callable[[Plan], None] = lambda _plan: None,
) -> SyncService:
    """Wire up one source. Google credentials load lazily, so dry runs do not need them."""
    return SyncService(
        build_source(source_config, http, clock),
        partial(build_sink, config, source_config, paths, clock),
        store,
        clock,
        horizon=timedelta(days=source_config.horizon_days),
        policy=policy_for(source_config),
        event_filter=filter_for(source_config.filter),
        writes_per_second=config.google.writes_per_second,
        should_stop=should_stop,
        on_progress=on_progress,
        on_plan=on_plan,
    )
