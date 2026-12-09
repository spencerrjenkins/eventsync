from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from eventsync.daemon.launchd import LaunchdService
from eventsync.state.sqlite import SqliteStateStore
from tests.fakes import FakeClock, FakeGoogleCalendar

# Tests must not open windows. Must be set before anything imports Qt. "-m native" opts out.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FIXTURES = Path(__file__).parent / "fixtures"


def _launchctl_is_not_for_tests(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 113, "", "not available during tests")


@pytest.fixture(autouse=True)
def _away_from_the_real_account(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep every test away from the real sign-in, history, settings and login items.

    Each layer covers what the others miss: a config path passed by hand leaves the other paths on
    the defaults, ``HOME`` covers anything else found through the home folder, and launchctl acts on
    the real login session whatever the environment says. A test may set its own home on top.
    """
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("EVENTSYNC_HOME", str(home / "eventsync"))
    (home / "eventsync").mkdir()
    defaults = LaunchdService.__init__.__kwdefaults__
    assert defaults is not None
    monkeypatch.setitem(defaults, "runner", _launchctl_is_not_for_tests)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteStateStore]:
    state = SqliteStateStore(tmp_path / "state.sqlite3")
    yield state
    state.close()


@pytest.fixture
def google() -> FakeGoogleCalendar:
    return FakeGoogleCalendar()


@pytest.fixture
def feed_rows() -> list[dict[str, Any]]:
    """Rows captured from the live feed on 2026-12-09, with free text scrubbed."""
    rows: list[dict[str, Any]] = json.loads(
        (FIXTURES / "livewhale_rows.json").read_text(encoding="utf-8")
    )
    return rows
