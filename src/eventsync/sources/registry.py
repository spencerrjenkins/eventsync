"""Discover source types through Python entry points."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Any

from pydantic import BaseModel

from eventsync.domain.errors import ConfigError
from eventsync.domain.ports import Clock, EventSource
from eventsync.support.http import HttpClient

ENTRY_POINT_GROUP = "eventsync.sources"


@dataclass(frozen=True, slots=True)
class SourceContext:
    """Shared services handed to every source when it is built."""

    source_id: str
    http: HttpClient
    clock: Clock


@dataclass(frozen=True, slots=True)
class SourcePlugin:
    """How to validate options for, and build, one type of source.

    ``options_model`` validates the ``[sources.options]`` table of the config file, so
    a typo is reported at startup rather than during a background cycle.
    """

    options_model: type[BaseModel]
    build: Callable[[Any, SourceContext], EventSource]
    display_name: str = ""  # Shown when choosing a type of site. Falls back to the type name.


def available_types() -> list[str]:
    return sorted(ep.name for ep in entry_points(group=ENTRY_POINT_GROUP))


def load_plugin(type_name: str) -> SourcePlugin:
    matches = entry_points(group=ENTRY_POINT_GROUP, name=type_name)
    if not matches:
        known = ", ".join(available_types()) or "none"
        raise ConfigError(f"unknown source type {type_name!r} (available: {known})")
    plugin = next(iter(matches)).load()
    if not isinstance(plugin, SourcePlugin):
        raise ConfigError(f"entry point {type_name!r} is not a SourcePlugin")
    return plugin
