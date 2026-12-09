"""Logging setup: a rotating file for the daemon, stderr for interactive use."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def configure_logging(level: str, log_file: Path | None, *, to_stderr: bool) -> None:
    handlers: list[logging.Handler] = []
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_file, maxBytes=5_000_000, backupCount=3, encoding="utf-8"
            )
        )
    if to_stderr:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=level.upper(), format=_FORMAT, handlers=handlers, force=True)
    # Their per-request lines add nothing. At DEBUG, some would write URLs with tokens, or the
    # sign-in's tokens themselves, into a log that the app displays.
    for noisy in (
        "httpx",
        "httpcore",
        "urllib3",
        "googleapiclient.discovery",
        "google.auth",
        "google_auth_oauthlib",
        "oauthlib",
        "requests_oauthlib",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)
