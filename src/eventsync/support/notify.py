"""Desktop notifications, so a background failure does not go unnoticed."""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from typing import Protocol

logger = logging.getLogger(__name__)

# Text travels as argv rather than being spliced into the script, so event or error
# text can never be interpreted as AppleScript.
_OSASCRIPT_PROGRAM = (
    "-e", "on run argv",
    "-e", "display notification (item 1 of argv) with title (item 2 of argv)",
    "-e", "end run",
)  # fmt: skip


class Notifier(Protocol):
    def notify(self, title: str, message: str) -> None: ...


class NullNotifier:
    def notify(self, title: str, message: str) -> None:
        logger.info("notification title=%r message=%r", title, message)


class MacNotifier:
    def __init__(self, executable: str) -> None:
        self._executable = executable

    def notify(self, title: str, message: str) -> None:
        try:
            subprocess.run(  # noqa: S603 - fixed program; text is passed as data.
                [self._executable, *_OSASCRIPT_PROGRAM, message, title],
                check=True,
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            # A failed notification must never affect syncing.
            logger.warning("notification_failed error=%r", str(exc))


def default_notifier() -> Notifier:
    executable = shutil.which("osascript") if sys.platform == "darwin" else None
    return MacNotifier(executable) if executable else NullNotifier()
