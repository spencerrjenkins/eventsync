"""The app and a real agent process, talking as they do in use: only through shared files."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from eventsync.config import SAMPLE_CONFIG, AppPaths
from eventsync.control.console import Console
from eventsync.control.status import Level
from eventsync.daemon.launchd import LaunchdService
from eventsync.daemon.runtime import StatusFile
from tests.builders import NOW
from tests.integration.agent_harness import ShiftedClock

ROOT = Path(__file__).parent.parent.parent
TIMEOUT_SECONDS = 30.0
TOKEN = {
    "client_id": "a",
    "client_secret": "b",
    "refresh_token": "c",
    "scopes": ["https://www.googleapis.com/auth/calendar.app.created"],
}
SLOW = SAMPLE_CONFIG.replace(
    'client_secrets_file = "client_secret.json"',
    'client_secrets_file = "client_secret.json"\nwrites_per_second = 10.0',
)


def launchctl(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 0, "", "")


def eventually(check: Callable[[], Any], what: str, agent: Agent) -> Any:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while time.monotonic() < deadline and agent.is_alive():
        result = check()
        if result:
            return result
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}. The agent said:\n{agent.explain()}")


class Agent:
    def __init__(self, home: Path, offset: float) -> None:
        self.home = home
        self.offset = offset
        self.log = home / "agent.err"
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        # Added to, not replaced, so that the agent runs the same code as this test.
        python_path = os.pathsep.join(filter(None, [os.environ.get("PYTHONPATH"), str(ROOT)]))
        env = {**os.environ, "EVENTSYNC_HOME": str(self.home), "PYTHONPATH": python_path}
        env.pop("QT_QPA_PLATFORM", None)
        with self.log.open("ab") as stderr:
            self.process = subprocess.Popen(  # noqa: S603 - the test's own harness.
                [sys.executable, "-m", "tests.integration.agent_harness", str(self.offset)],
                cwd=ROOT,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
            )

    @property
    def pid(self) -> int:
        assert self.process is not None
        return self.process.pid

    def is_alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self, sig: signal.Signals = signal.SIGTERM) -> int:
        assert self.process is not None
        self.process.send_signal(sig)
        return self.process.wait(TIMEOUT_SECONDS)

    def explain(self) -> str:
        return self.log.read_text(errors="replace")[-3000:]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Console, AppPaths]:
    monkeypatch.setenv("EVENTSYNC_HOME", str(tmp_path))
    paths = AppPaths.default()
    paths.config_file.write_text(SLOW)
    paths.token_file.parent.mkdir(parents=True, exist_ok=True)
    paths.token_file.write_text(json.dumps(TOKEN))
    paths.config_file.with_name("client_secret.json").write_text(
        '{"installed": {"client_id": "a", "client_secret": "b"}}'
    )
    offset = (NOW - datetime.now(tz=UTC)).total_seconds()
    console = Console(
        paths,
        clock=ShiftedClock(offset),
        launchd=LaunchdService(agents_dir=tmp_path / "agents", runner=launchctl, uid=501),
    )
    console.test_offset = offset  # type: ignore[attr-defined]
    return console, paths


@pytest.fixture
def agent(world: tuple[Console, AppPaths], tmp_path: Path) -> Iterator[Agent]:
    console, _paths = world
    process = Agent(tmp_path, console.test_offset)  # type: ignore[attr-defined]
    try:
        yield process
    finally:
        if process.is_alive():
            process.stop(signal.SIGKILL)


def jobs(paths: AppPaths) -> list[str]:
    status = StatusFile(paths.status_file).read()
    return [job.source_id for job in status.jobs] if status else []


def synced(console: Console) -> int:
    return sum(1 for row in console.events("berkeley") if row.record.state.value == "synced")


def test_the_app_sees_the_agent_start_sync_and_finish(
    world: tuple[Console, AppPaths], agent: Agent
) -> None:
    console, paths = world
    agent.start()
    active = eventually(lambda: console.overview().active, "a sync", agent)
    assert active.source_id == "berkeley"
    assert console.overview().level is Level.SYNCING
    assert console.agent_sync_active()
    eventually(lambda: not console.overview().active and console.runs(), "the sync to end", agent)
    assert console.runs()[0].outcome == "success"
    assert synced(console) > 0
    assert StatusFile(paths.status_file).read().pid == agent.pid  # type: ignore[union-attr]
    next_due = StatusFile(paths.status_file).read().jobs[0].next_due  # type: ignore[union-attr]
    assert next_due is not None


def test_pausing_stops_a_sync_before_its_next_write_and_resuming_finishes_it(
    world: tuple[Console, AppPaths], agent: Agent
) -> None:
    console, _paths = world
    agent.start()
    eventually(lambda: synced(console) >= 3, "some events to be added", agent)
    console.pause(None)
    eventually(lambda: not console.overview().active, "the sync to stop", agent)
    run = eventually(
        lambda: console.runs()[0].finished_at and console.runs()[0], "the run record", agent
    )
    assert run.outcome == "partial"
    assert "request" in (run.detail or "")
    count = synced(console)
    time.sleep(0.5)
    assert synced(console) == count, "it kept adding events while paused"
    assert console.overview().paused
    console.resume()
    eventually(
        lambda: console.runs()[0].outcome == "success" and not console.overview().active,
        "the sync to resume and finish",
        agent,
    )
    assert synced(console) > count


def test_stop_ends_only_the_current_sync(world: tuple[Console, AppPaths], agent: Agent) -> None:
    console, _paths = world
    agent.start()
    eventually(lambda: synced(console) >= 2, "some events to be added", agent)
    console.stop_agent_sync()
    eventually(lambda: not console.overview().active, "the sync to stop", agent)
    assert agent.is_alive()
    assert not console.overview().paused
    assert console.runs()[0].outcome == "partial"


def test_settings_saved_by_the_app_reach_the_running_agent(
    world: tuple[Console, AppPaths], agent: Agent
) -> None:
    console, paths = world
    console.pause(None)  # Nothing here needs a sync, so keep the agent idle.
    agent.start()
    eventually(lambda: jobs(paths) == ["berkeley"], "the first job", agent)
    pid = agent.pid
    loaded = console.load_settings()
    source = loaded.config.sources[0].model_copy(update={"id": "second", "calendar_name": "Second"})
    console.settings.add_source(source, stamp=loaded.stamp)
    eventually(lambda: jobs(paths) == ["berkeley", "second"], "the new job", agent)
    assert agent.pid == pid
    assert agent.is_alive()


def test_a_broken_hand_edit_is_reported_and_the_agent_carries_on(
    world: tuple[Console, AppPaths], agent: Agent
) -> None:
    console, paths = world
    console.pause(None)
    agent.start()
    eventually(lambda: jobs(paths) == ["berkeley"], "the first job", agent)
    good = paths.config_file.read_text()
    paths.config_file.write_text("[[this is broken")

    def reported() -> str | None:
        status = StatusFile(paths.status_file).read()
        return status.config_error if status else None

    eventually(reported, "the problem to be reported", agent)
    assert agent.is_alive()
    assert jobs(paths) == ["berkeley"]
    paths.config_file.write_text(good)
    eventually(lambda: reported() is None, "the report to clear", agent)
    assert agent.is_alive()


def test_a_clean_stop_leaves_no_trace_of_running(
    world: tuple[Console, AppPaths], agent: Agent
) -> None:
    console, paths = world
    console.pause(None)
    agent.start()
    eventually(lambda: jobs(paths) == ["berkeley"], "the first job", agent)
    assert agent.stop() == 0
    assert StatusFile(paths.status_file).read() is None
    assert not console.agent_sync_active()
    assert console.overview().active is None


def test_a_killed_agent_mid_sync_is_not_shown_as_still_syncing_and_a_new_one_finishes(
    world: tuple[Console, AppPaths], agent: Agent
) -> None:
    console, paths = world
    agent.start()
    eventually(lambda: synced(console) >= 3, "some events to be added", agent)
    agent.stop(signal.SIGKILL)
    assert paths.status_file.exists(), "this test needs the stale file a crash leaves behind"
    assert console.overview().active is None
    assert not console.agent_sync_active()
    before = synced(console)
    agent.start()
    eventually(
        lambda: not console.overview().active and synced(console) > before,
        "a new agent to finish",
        agent,
    )
