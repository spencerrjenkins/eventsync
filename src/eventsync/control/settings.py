"""Change the config file, keeping its comments and never leaving it invalid.

The file also belongs to people who edit it by hand. Edits go through ``tomlkit`` so comments
and layout survive, and only values that really changed are touched.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import AoT, InlineTable, Table
from tomlkit.toml_document import TOMLDocument

from eventsync.config import (
    SAMPLE_CONFIG,
    AppConfig,
    FilterConfig,
    SourceConfig,
    format_duration,
    parse_config,
)
from eventsync.domain.errors import ConfigError, EventSyncError
from eventsync.support.files import write_atomically

_CONFIG_MODE = 0o600


class ConfigConflictError(EventSyncError):
    """The file changed after it was read, so saving would overwrite someone's edit."""


@dataclass(frozen=True, slots=True)
class LoadedConfig:
    """A valid config and a stamp of the exact text it came from."""

    config: AppConfig
    stamp: str


def _stamp(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _source_values(source: SourceConfig) -> dict[str, Any]:
    """The TOML representation of a source's scalar settings. None means absent."""
    return {
        "id": source.id,
        "type": source.type,
        "enabled": source.enabled,
        "interval": format_duration(source.interval),
        "horizon_days": source.horizon_days,
        "calendar_name": source.calendar_name,
        "calendar_id": source.calendar_id,
        "calendar_timezone": source.calendar_timezone,
        "on_removed": source.on_removed,
        "max_removal_fraction": source.max_removal_fraction,
        "max_attempts": source.max_attempts,
        "collapse_duplicates": source.collapse_duplicates,
    }


def _inline(rules: dict[str, list[str]]) -> InlineTable:
    table = tomlkit.inline_table()
    table.update({name: list(values) for name, values in rules.items()})
    return table


class SettingsEditor:
    def __init__(self, path: Path) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path

    @property
    def backup_path(self) -> Path:
        return self._path.with_name(f"{self._path.name}.bak")

    @property
    def replaced_path(self) -> Path:
        """Where the file that a restore replaced is kept."""
        return self._path.with_name(f"{self._path.name}.replaced")

    @property
    def exists(self) -> bool:
        return self._path.is_file()

    def load(self) -> LoadedConfig:
        """Raises ConfigError if the file is missing or invalid."""
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise ConfigError(f"no config file at {self._path}") from exc
        except (OSError, UnicodeError) as exc:
            raise ConfigError(f"cannot read {self._path}: {exc}") from exc
        return LoadedConfig(self._parse(text), _stamp(text))

    def _parse(self, text: str) -> AppConfig:
        return parse_config(text, self._path)

    def create(self) -> LoadedConfig:
        """Write the starter config. Raises ConfigConflictError if a file already exists."""
        if self.exists:
            raise ConfigConflictError(f"{self._path} already exists")
        write_atomically(self._path, SAMPLE_CONFIG, mode=_CONFIG_MODE)
        return self.load()

    def restore_backup(self) -> LoadedConfig:
        """Go back to the version before the last save. Raises ConfigError if it is invalid."""
        if not self.backup_path.is_file():
            raise ConfigError("there is no earlier version to go back to")
        try:
            text = self.backup_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ConfigError(f"cannot read {self.backup_path}: {exc}") from exc
        self._parse(text)
        if self.exists:
            # A broken file may hold hours of hand edits. Never lose them.
            shutil.copy2(self._path, self.replaced_path)
            self.replaced_path.chmod(_CONFIG_MODE)
        write_atomically(self._path, text, mode=_CONFIG_MODE)
        return self.load()

    def _edit(self, stamp: str | None, change: Callable[[TOMLDocument], None]) -> LoadedConfig:
        """Apply one change and save, or leave the file exactly as it was.

        Args:
            stamp: what the caller last read. None means "whatever is there now", suitable for
                one self-contained setting rather than for saving a draft.
        """
        try:
            current = self._path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ConfigError(f"cannot read {self._path}: {exc}") from exc
        if stamp is not None and _stamp(current) != stamp:
            raise ConfigConflictError(f"{self._path} was changed by something else")
        try:
            document = tomlkit.parse(current)
        except TOMLKitError as exc:
            raise ConfigError(f"{self._path} is not valid TOML: {exc}") from exc
        change(document)
        text = tomlkit.dumps(document)
        config = self._parse(text)  # Raises before anything has been written.
        if text != current:
            shutil.copy2(self._path, self.backup_path)
            self.backup_path.chmod(_CONFIG_MODE)
            write_atomically(self._path, text, mode=_CONFIG_MODE)
        return LoadedConfig(config, _stamp(text))

    # Whole-source edits, saved from a draft, so protected against concurrent changes.

    def save_source(self, source: SourceConfig, *, stamp: str) -> LoadedConfig:
        """Replace the source with the same id, changing only what differs."""

        def change(document: TOMLDocument) -> None:
            _write_source(_find_source(document, source.id), source)

        return self._edit(stamp, change)

    def add_source(self, source: SourceConfig, *, stamp: str) -> LoadedConfig:
        def change(document: TOMLDocument) -> None:
            sources = document.get("sources")
            if sources is None:
                sources = tomlkit.aot()
                document["sources"] = sources
            table = tomlkit.table()
            _write_source(table, source)
            sources.append(table)

        return self._edit(stamp, change)

    def remove_source(self, source_id: str, *, stamp: str) -> LoadedConfig:
        def change(document: TOMLDocument) -> None:
            sources = document.get("sources") or []
            remaining = [s for s in sources if s.get("id") != source_id]
            if len(remaining) == len(sources):
                raise ConfigError(f"no site named {source_id!r}")
            for index in reversed(range(len(sources))):
                if sources[index].get("id") == source_id:
                    del sources[index]
            if not remaining:
                del document["sources"]  # An empty array of tables cannot be written back.

        return self._edit(stamp, change)

    # Self-contained settings, applied at once by the Settings window.

    def set_source_enabled(self, source_id: str, enabled: bool) -> LoadedConfig:
        def change(document: TOMLDocument) -> None:
            _find_source(document, source_id)["enabled"] = enabled

        return self._edit(None, change)

    def set_notifications(self, *, on_failure: bool) -> LoadedConfig:
        def change(document: TOMLDocument) -> None:
            _section(document, "notifications")["on_failure"] = on_failure

        return self._edit(None, change)

    def set_log_level(self, level: str) -> LoadedConfig:
        def change(document: TOMLDocument) -> None:
            _section(document, "logging")["level"] = level

        return self._edit(None, change)

    def set_write_rate(self, writes_per_second: float) -> LoadedConfig:
        def change(document: TOMLDocument) -> None:
            _section(document, "google")["writes_per_second"] = writes_per_second

        return self._edit(None, change)


def _section(document: TOMLDocument, name: str) -> Any:
    if name not in document:
        document[name] = tomlkit.table()
    return document[name]


def _find_source(document: TOMLDocument, source_id: str) -> Table:
    sources = document.get("sources")
    if isinstance(sources, AoT | list):
        for table in sources:
            if table.get("id") == source_id:
                return table  # type: ignore[no-any-return]
    raise ConfigError(f"no site named {source_id!r}")


def _write_source(table: Any, source: SourceConfig) -> None:
    current = _parsed_source(table)
    desired = _source_values(source)
    existing = _source_values(current) if current is not None else {}
    for name, value in desired.items():
        if current is not None and existing[name] == value:
            continue
        if value is None:
            table.pop(name, None)
        else:
            table[name] = value
    if current is None or current.options != source.options:
        _write_options(table, source.options)
    if current is None or current.filter != source.filter:
        _write_filter(table, source.filter)


def _write_options(table: Any, options: dict[str, Any]) -> None:
    """Change only the values that differ. Replacing the table would lose its comments."""
    section = table.get("options")
    if section is None:
        table["options"] = _options_table(options)
        return
    for name in [key for key in section if key not in options]:
        del section[name]
    for name, value in options.items():
        if name not in section or section[name] != value:
            section[name] = value


def _options_table(options: dict[str, Any]) -> Table:
    table = tomlkit.table()
    table.update(options)
    return table


def _write_filter(table: Any, wanted: FilterConfig) -> None:
    section = table.get("filter")
    if section is None:
        if wanted == FilterConfig():
            return
        section = tomlkit.table()
        table["filter"] = section
    for name in ("include", "exclude"):
        rules: dict[str, list[str]] = getattr(wanted, name)
        if rules:
            section[name] = _inline(rules)
        else:
            section.pop(name, None)
    if wanted.title_exclude:
        section["title_exclude"] = list(wanted.title_exclude)
    else:
        section.pop("title_exclude", None)


def _parsed_source(table: Any) -> SourceConfig | None:
    """Read what the table currently says. None for a new table or one that is invalid."""
    try:
        return SourceConfig.model_validate(table.unwrap())
    except ValueError:
        return None
