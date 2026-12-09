"""No test may reach the real account, even by passing only some of its paths.

Regression: a test that passed its own config path left the token and history on the real defaults.
It read a real token, and only failed once someone had signed in.
"""

from __future__ import annotations

import os
import pwd
from pathlib import Path

import pytest

from eventsync.config import AppPaths
from eventsync.control.bundle import default_bundle_path
from eventsync.daemon.launchd import LaunchdService

REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()


def _is_real(path: Path) -> bool:
    return path.resolve().is_relative_to(REAL_HOME)


@pytest.mark.parametrize("config", [None, Path("/nowhere/config.toml")])
def test_default_paths_stay_away_from_the_real_account(config: Path | None) -> None:
    paths = AppPaths.default(config)
    for path in (
        paths.state_db,
        paths.token_file,
        paths.log_file,
        paths.daemon_lock,
        paths.sync_lock,
        paths.control_file,
        paths.status_file,
        paths.app_lock,
    ):
        assert not _is_real(path), path


def test_platform_defaults_stay_away_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the override, as a test of the defaults must run. The home folder still covers it."""
    monkeypatch.delenv("EVENTSYNC_HOME")
    paths = AppPaths.default()
    assert not _is_real(paths.token_file)
    assert not _is_real(paths.config_file)


def test_login_items_and_applications_stay_away_from_the_real_account() -> None:
    assert not _is_real(LaunchdService()._agents_dir)
    assert not _is_real(default_bundle_path())


def test_launchctl_is_never_really_run() -> None:
    """Asks the stand-in to identify itself, so a real launchctl can never be what answers."""
    assert LaunchdService()._run(["anything"]).stderr == "not available during tests"
