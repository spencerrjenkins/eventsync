from __future__ import annotations

import plistlib
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from eventsync.daemon.launchd import LABEL, LaunchdService, build_plist
from eventsync.daemon.lock import FileLock, LockBusyError
from eventsync.support import logging as logging_support
from eventsync.support.clock import SystemClock
from eventsync.support.notify import MacNotifier, NullNotifier, default_notifier


class TestFileLock:
    def test_second_holder_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "x" / "a.lock"
        with FileLock(path), pytest.raises(LockBusyError), FileLock(path):
            pass

    def test_released_on_exit(self, tmp_path: Path) -> None:
        path = tmp_path / "a.lock"
        with FileLock(path):
            pass
        with FileLock(path):
            pass


class FakeLaunchctl:
    def __init__(self, *, bootstrap_code: int = 0, print_output: str = "") -> None:
        self.commands: list[list[str]] = []
        self.bootstrap_code = bootstrap_code
        self.print_output = print_output

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(list(command))
        code = self.bootstrap_code if command[1] == "bootstrap" else 0
        return subprocess.CompletedProcess(command, code, self.print_output, "denied")


class TestLaunchd:
    def service(self, tmp_path: Path, runner: FakeLaunchctl) -> LaunchdService:
        return LaunchdService(agents_dir=tmp_path / "agents", runner=runner, uid=501)

    def test_plist_keeps_the_daemon_alive_and_passes_config(self, tmp_path: Path) -> None:
        plist = build_plist("/py", tmp_path / "c.toml", tmp_path)
        assert plist["KeepAlive"] is True
        assert plist["RunAtLoad"] is True
        assert plist["ProgramArguments"] == [
            "/py", "-m", "eventsync", "--config", str(tmp_path / "c.toml"), "run",
        ]  # fmt: skip

    def test_home_override_reaches_the_agent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Otherwise the agent and the command line use separate state and locks."""
        monkeypatch.setenv("EVENTSYNC_HOME", "/custom")
        plist = build_plist("/py", tmp_path / "c.toml", tmp_path)
        assert plist["EnvironmentVariables"] == {"EVENTSYNC_HOME": "/custom"}

    def test_no_environment_by_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("EVENTSYNC_HOME", raising=False)
        assert "EnvironmentVariables" not in build_plist("/py", tmp_path / "c.toml", tmp_path)

    def test_install_writes_plist_and_replaces_running_agent(self, tmp_path: Path) -> None:
        runner = FakeLaunchctl()
        service = self.service(tmp_path, runner)
        service.install(tmp_path / "c.toml", tmp_path / "logs")
        written = plistlib.loads(service.plist_path.read_bytes())
        assert written["Label"] == LABEL
        assert [c[1] for c in runner.commands] == ["bootout", "bootstrap"]
        assert runner.commands[1][2] == "gui/501"

    def test_install_reports_launchctl_failure(self, tmp_path: Path) -> None:
        service = self.service(tmp_path, FakeLaunchctl(bootstrap_code=1))
        with pytest.raises(RuntimeError, match="denied"):
            service.install(tmp_path / "c.toml", tmp_path / "logs")

    def test_uninstall_removes_plist_and_tolerates_absence(self, tmp_path: Path) -> None:
        service = self.service(tmp_path, FakeLaunchctl())
        service.install(tmp_path / "c.toml", tmp_path / "logs")
        service.uninstall()
        service.uninstall()
        assert not service.plist_path.exists()

    def test_is_running_reads_launchctl_state(self, tmp_path: Path) -> None:
        running = FakeLaunchctl(print_output="state = running")
        assert self.service(tmp_path, running).is_running()
        assert not self.service(
            tmp_path, FakeLaunchctl(print_output="state = waiting")
        ).is_running()


class TestNotifier:
    def test_text_is_passed_as_arguments_not_as_script(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[list[str]] = []

        def fake_run(command: list[str], **_: Any) -> None:
            calls.append(command)

        monkeypatch.setattr(subprocess, "run", fake_run)
        hostile = 'x" & do shell script "rm -rf ~'
        MacNotifier("/usr/bin/osascript").notify("title", hostile)
        assert calls[0][-2:] == [hostile, "title"]
        script = " ".join(calls[0][:-2])
        assert "rm -rf" not in script

    def test_failure_to_notify_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(*_a: Any, **_k: Any) -> None:
            raise subprocess.TimeoutExpired("osascript", 10)

        monkeypatch.setattr(subprocess, "run", broken)
        MacNotifier("/usr/bin/osascript").notify("t", "m")

    def test_null_notifier_does_nothing_harmful(self) -> None:
        NullNotifier().notify("t", "m")

    def test_default_falls_back_when_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("shutil.which", lambda _name: None)
        assert isinstance(default_notifier(), NullNotifier)


def test_system_clock_is_timezone_aware() -> None:
    assert SystemClock().now().tzinfo is not None
    SystemClock().sleep(0)


def test_logging_creates_directories_and_writes(tmp_path: Path) -> None:
    import logging  # noqa: PLC0415

    log_file = tmp_path / "logs" / "x.log"
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    try:
        logging_support.configure_logging("INFO", log_file, to_stderr=True)
        logging.getLogger("test").info("hello")
        for handler in root.handlers:
            handler.flush()
        assert "hello" in log_file.read_text()
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


def test_a_refused_agent_leaves_no_definition_behind(tmp_path: Path) -> None:
    """Regression: it looked installed, and would have started at the next login."""

    def refuse(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        failed = command[1] == "bootstrap"
        return subprocess.CompletedProcess(command, 1 if failed else 0, "", "denied")

    service = LaunchdService(agents_dir=tmp_path, runner=refuse, uid=501)
    with pytest.raises(RuntimeError, match="denied"):
        service.install(tmp_path / "c.toml", tmp_path / "logs")
    assert not service.is_installed


def test_the_login_item_can_be_turned_on_and_off(tmp_path: Path) -> None:
    def ok(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "", "")

    service = LaunchdService(agents_dir=tmp_path, runner=ok, uid=501)
    assert not service.login_item_enabled
    service.set_login_item(["/usr/bin/true", "--background"])
    assert service.login_item_enabled
    assert not service.is_installed  # A separate thing from background sync.
    definition = plistlib.loads(service.login_item_path.read_bytes())
    assert definition["ProgramArguments"] == ["/usr/bin/true", "--background"]
    assert definition["RunAtLoad"] is True
    service.set_login_item(None)
    assert not service.login_item_enabled
    service.set_login_item(None)
