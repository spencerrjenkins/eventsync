"""Preferences that concern only the app, kept apart from the shared config file."""

from __future__ import annotations

import logging
from pathlib import Path

from pydantic import BaseModel, ValidationError

from eventsync.support.files import write_atomically

logger = logging.getLogger(__name__)


class Preferences(BaseModel):
    show_in_menu_bar: bool = True
    assistant_finished: bool = False
    window_geometry: str = ""  # Base64, and meaningful only to the interface.


class PreferencesFile:
    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> Preferences:
        """Return the saved preferences, or the defaults if they cannot be read."""
        try:
            return Preferences.model_validate_json(self._path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValidationError):
            return Preferences()

    def save(self, preferences: Preferences) -> None:
        try:
            write_atomically(self._path, preferences.model_dump_json())
        except OSError as exc:
            # Losing a window position is not worth interrupting anyone for.
            logger.warning("preferences_not_saved error=%r", str(exc))
