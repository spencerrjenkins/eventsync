"""Load and validate the TOML configuration file."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from platformdirs import user_config_path, user_data_path, user_log_path
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from eventsync.domain.errors import ConfigError
from eventsync.sinks.google.auth import SCOPE_APP_CALENDARS, SCOPE_OWNED_EVENTS

APP_NAME = "eventsync"
MIN_INTERVAL = timedelta(minutes=15)  # Be a considerate client of the sites we poll.
_DURATION = re.compile(r"^(\d+)([smhd])$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


def parse_duration(value: Any) -> timedelta:
    """Parse ``30m``, ``6h``, ``1d``."""
    if isinstance(value, timedelta):
        return value
    match = _DURATION.match(str(value).strip())
    if match is None:
        raise ValueError(f"invalid duration {value!r}; use a form like 30m, 6h or 1d")
    return timedelta(**{_UNITS[match[2]]: int(match[1])})


def format_duration(value: timedelta) -> str:
    """The inverse of ``parse_duration``, using the largest unit that is exact."""
    seconds = int(value.total_seconds())
    for size, unit in ((86_400, "d"), (3_600, "h"), (60, "m")):
        if seconds and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


Duration = Annotated[timedelta, BeforeValidator(parse_duration)]


class _Strict(BaseModel):
    """Reject unknown keys, so a typo is an error rather than silently ignored."""

    model_config = ConfigDict(extra="forbid")


class FilterConfig(_Strict):
    include: dict[str, list[str]] = Field(default_factory=dict)
    exclude: dict[str, list[str]] = Field(default_factory=dict)
    title_exclude: list[str] = Field(default_factory=list)

    @field_validator("title_exclude")
    @classmethod
    def _patterns_compile(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"invalid title pattern {pattern!r}: {exc}") from exc
        return patterns


class SourceConfig(_Strict):
    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")]
    type: str
    enabled: bool = True
    interval: Duration = timedelta(hours=6)
    horizon_days: Annotated[int, Field(ge=1, le=1825)] = 365
    calendar_name: str | None = None
    calendar_id: str | None = None
    calendar_timezone: str = "America/Los_Angeles"
    on_removed: Literal["keep", "delete"] = "keep"
    max_removal_fraction: Annotated[float, Field(ge=0.0, le=1.0)] = 0.2
    max_attempts: Annotated[int, Field(ge=1)] = 5
    collapse_duplicates: bool = True
    filter: FilterConfig = Field(default_factory=FilterConfig)
    options: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> SourceConfig:
        if self.interval < MIN_INTERVAL:
            raise ValueError(f"interval must be at least {MIN_INTERVAL}")
        if bool(self.calendar_id) == bool(self.calendar_name):
            raise ValueError("set exactly one of calendar_name or calendar_id")
        return self


class GoogleConfig(_Strict):
    client_secrets_file: Path = Path("client_secret.json")
    writes_per_second: Annotated[float, Field(gt=0.0, le=10.0)] = 2.0


class LoggingConfig(_Strict):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"


class NotificationsConfig(_Strict):
    on_failure: bool = True


class AppConfig(_Strict):
    google: GoogleConfig = Field(default_factory=GoogleConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    sources: list[SourceConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> AppConfig:
        ids = [source.id for source in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("source ids must be unique")
        return self

    @property
    def enabled_sources(self) -> list[SourceConfig]:
        return [source for source in self.sources if source.enabled]

    def required_scopes(self) -> list[str]:
        """Request the least access the configuration needs."""
        scopes: set[str] = set()
        for source in self.enabled_sources:
            scopes.add(SCOPE_OWNED_EVENTS if source.calendar_id else SCOPE_APP_CALENDARS)
        return sorted(scopes)


@dataclass(frozen=True, slots=True)
class AppPaths:
    config_file: Path
    state_db: Path
    token_file: Path
    log_file: Path
    daemon_lock: Path
    sync_lock: Path

    @property
    def control_file(self) -> Path:
        """Commands from the app to the background agent."""
        return self.state_db.parent / "control.json"

    @property
    def status_file(self) -> Path:
        """What the background agent is doing, for the app to show."""
        return self.state_db.parent / "agent-status.json"

    @property
    def preferences_file(self) -> Path:
        """App-only preferences, such as the window position."""
        return self.state_db.parent / "app-preferences.json"

    @property
    def app_lock(self) -> Path:
        return self.state_db.parent / "app.lock"

    @classmethod
    def default(cls, config_file: Path | None = None) -> AppPaths:
        """Use the platform's standard folders, or one folder if ``EVENTSYNC_HOME`` is set."""
        home = os.environ.get("EVENTSYNC_HOME")
        data = Path(home) if home else user_data_path(APP_NAME)
        config_dir = Path(home) if home else user_config_path(APP_NAME)
        log_dir = Path(home) / "logs" if home else user_log_path(APP_NAME)
        return cls(
            config_file=config_file or config_dir / "config.toml",
            state_db=data / "state.sqlite3",
            token_file=data / "google-token.json",
            log_file=log_dir / "eventsync.log",
            daemon_lock=data / "daemon.lock",
            sync_lock=data / "sync.lock",
        )


def load_config(path: Path) -> AppConfig:
    """Read and validate the config file. Raises ConfigError with an actionable message."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"no config file at {path}; run `eventsync init`") from exc
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    return parse_config(text, path)


def parse_config(text: str, path: Path) -> AppConfig:
    """Validate config text. ``path`` locates relative paths and appears in messages."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from exc
    try:
        config = AppConfig.model_validate(raw)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise ConfigError(f"invalid config {path}: {details}") from exc
    # A relative secrets path means "next to the config file", whatever the working directory.
    try:
        secrets = config.google.client_secrets_file.expanduser()
    except RuntimeError as exc:
        raise ConfigError(f"invalid config {path}: client_secrets_file: {exc}") from exc
    config.google.client_secrets_file = secrets if secrets.is_absolute() else path.parent / secrets
    return config


SAMPLE_CONFIG = """\
# eventsync configuration. See README.md for every option.

[google]
# Downloaded from Google Cloud Console; see docs/setup-google.md.
# A relative path is resolved next to this file.
client_secrets_file = "client_secret.json"

[[sources]]
id = "berkeley"
type = "livewhale"
interval = "6h"
horizon_days = 365
# A dedicated calendar you can toggle off in one click. To use an existing calendar
# instead, replace this with calendar_id = "primary" and run `eventsync auth` again.
calendar_name = "UC Berkeley Events"
# What to do when a future event disappears from the site: "keep" or "delete".
on_removed = "keep"

[sources.options]
base_url = "https://events.berkeley.edu"

# Limit what gets added. Facets are: group, event_type, audience, tag, online.
# Run `eventsync sync --dry-run` to preview the effect.
[sources.filter]
exclude = { event_type = ["Exclude from Main Calendar"] }
# include = { event_type = ["Lectures", "Performing Arts"] }
# title_exclude = ["^Open Rec", "^IA .* Practice"]
"""
