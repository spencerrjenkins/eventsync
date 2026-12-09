from __future__ import annotations

import json
import os
import signal
import sqlite3
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from eventsync import __version__, cli
from eventsync.config import SAMPLE_CONFIG, AppConfig, AppPaths, load_config
from eventsync.control import diagnostics
from eventsync.daemon import runner as daemon_runner
from eventsync.daemon.launchd import LaunchdService
from eventsync.daemon.lock import FileLock
from eventsync.daemon.runner import run_daemon, wait_until_ready
from eventsync.daemon.runtime import ControlFile, StatusFile, StatusPublisher
from eventsync.daemon.scheduler import CycleResult, Scheduler
from eventsync.domain.errors import AuthError, ConfigError
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support import http as http_support
from eventsync.support.notify import NullNotifier
from tests.builders import NOW, SOURCE, event
from tests.fakes import FakeClock, FakeGoogleCalendar, RecordingNotifier

FIXTURE = Path(__file__).parent.parent / "fixtures" / "livewhale_rows.json"
runner = CliRunner()


def feed(_request: httpx.Request) -> httpx.Response:
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return httpx.Response(200, json={"meta": {"total_pages": 1}, "data": rows})


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An isolated install whose HTTP traffic goes to a stub feed, with no real delays."""
    monkeypatch.setenv("EVENTSYNC_HOME", str(tmp_path))
    real_client = http_support.HttpClient

    def stub_client(clock: Any, **kwargs: Any) -> http_support.HttpClient:
        return real_client(clock, transport=httpx.MockTransport(feed), min_interval=0, **kwargs)

    monkeypatch.setattr(cli, "HttpClient", stub_client)
    monkeypatch.setattr(cli, "SystemClock", FakeClock)
    monkeypatch.setattr(cli, "configure_logging", lambda *_a, **_k: None)
    yield tmp_path


@pytest.fixture
def configured(home: Path) -> Path:
    (home / "config.toml").write_text(SAMPLE_CONFIG)
    return home


@pytest.fixture
def fake_google(monkeypatch: pytest.MonkeyPatch) -> FakeGoogleCalendar:
    google = FakeGoogleCalendar()
    monkeypatch.setattr("eventsync.app.google_service", lambda _paths, _scopes: google.service())
    return google


def test_version() -> None:
    result = runner.invoke(cli.app, ["--version"])
    assert (result.exit_code, result.stdout.strip()) == (0, __version__)


class TestInit:
    def test_writes_a_valid_config(self, home: Path) -> None:
        result = runner.invoke(cli.app, ["init"])
        assert result.exit_code == 0
        assert load_config(home / "config.toml").sources[0].id == "berkeley"

    def test_refuses_to_overwrite(self, configured: Path) -> None:
        (configured / "config.toml").write_text("# mine")
        result = runner.invoke(cli.app, ["init"])
        assert result.exit_code == 1
        assert (configured / "config.toml").read_text() == "# mine"


class TestSync:
    def test_dry_run_previews_without_credentials_or_writes(self, configured: Path) -> None:
        result = runner.invoke(cli.app, ["sync", "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "would apply:" in result.stdout
        assert "create" in result.stdout
        assert not (configured / "google-token.json").exists()
        store = SqliteStateStore(configured / "state.sqlite3")
        assert store.records("berkeley") == {}
        store.close()

    def test_sync_writes_events(self, configured: Path, fake_google: FakeGoogleCalendar) -> None:
        result = runner.invoke(cli.app, ["sync"])
        assert result.exit_code == 0, result.output
        assert "outcome: success" in result.stdout
        calendar = next(iter(fake_google.calendars))
        assert fake_google.calendars[calendar]["summary"] == "UC Berkeley Events"
        assert fake_google.live_events(calendar)

    def test_limit_is_respected(self, configured: Path, fake_google: FakeGoogleCalendar) -> None:
        result = runner.invoke(cli.app, ["sync", "--limit", "2"])
        assert "outcome: partial" in result.stdout
        assert len(fake_google.live_events(next(iter(fake_google.calendars)))) == 2

    def test_second_sync_is_a_no_op(
        self, configured: Path, fake_google: FakeGoogleCalendar
    ) -> None:
        runner.invoke(cli.app, ["sync"])
        before = list(fake_google.requests)
        result = runner.invoke(cli.app, ["sync"])
        assert "created 0" in result.stdout
        assert fake_google.requests == before

    def test_missing_credentials_fail_with_guidance(self, configured: Path) -> None:
        result = runner.invoke(cli.app, ["sync"])
        assert result.exit_code == 1
        assert "eventsync auth" in result.output

    def test_missing_config_fails_with_guidance(self, home: Path) -> None:
        result = runner.invoke(cli.app, ["sync"])
        assert result.exit_code == 1
        assert "eventsync init" in result.output

    def test_unknown_source_is_an_error(self, configured: Path) -> None:
        result = runner.invoke(cli.app, ["sync", "--dry-run", "--source", "nope"])
        assert result.exit_code == 1
        assert "nope" in result.output

    def test_refuses_to_run_during_another_sync(self, configured: Path) -> None:
        with FileLock(AppPaths.default().sync_lock):
            result = runner.invoke(cli.app, ["sync", "--dry-run"])
        assert result.exit_code == 1
        assert "in progress" in result.output


class TestStatus:
    def test_before_any_run(self, configured: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(LaunchdService, "is_running", lambda _self: False)
        result = runner.invoke(cli.app, ["status"])
        assert result.exit_code == 0
        assert "agent: not running" in result.stdout
        assert "last success: never" in result.stdout

    def test_after_a_run(
        self,
        configured: Path,
        fake_google: FakeGoogleCalendar,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(LaunchdService, "is_running", lambda _self: True)
        runner.invoke(cli.app, ["sync"])
        result = runner.invoke(cli.app, ["status"])
        assert "agent: running" in result.stdout
        assert "synced" in result.stdout
        assert next(iter(fake_google.calendars)) in result.stdout

    def test_bad_config(self, home: Path) -> None:
        assert runner.invoke(cli.app, ["status"]).exit_code == 1


class TestDoctor:
    def test_reports_each_problem(self, configured: Path) -> None:
        result = runner.invoke(cli.app, ["doctor"])
        assert result.exit_code == 1
        assert "[ok  ] config" in result.stdout
        assert "[FAIL] client secrets" in result.stdout
        assert "[FAIL] google token" in result.stdout
        assert "[ok  ] source berkeley" in result.stdout

    def test_passes_when_everything_works(
        self,
        configured: Path,
        fake_google: FakeGoogleCalendar,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner.invoke(cli.app, ["sync"])
        (configured / "client_secret.json").write_text("{}")
        (configured / "google-token.json").write_text("{}")
        monkeypatch.setattr(diagnostics, "load_credentials", lambda *_a: object())
        result = runner.invoke(cli.app, ["doctor"])
        assert result.exit_code == 0, result.output
        assert "[ok  ] calendar for berkeley" in result.stdout

    def test_bad_config(self, home: Path) -> None:
        result = runner.invoke(cli.app, ["doctor"])
        assert result.exit_code == 1
        assert "[FAIL] config" in result.stdout


class TestReset:
    def test_refuses_during_a_sync(self, configured: Path) -> None:
        with FileLock(AppPaths.default().sync_lock):
            result = runner.invoke(cli.app, ["reset", SOURCE, "--yes"])
        assert result.exit_code == 1
        assert "in progress" in result.output

    def test_requires_confirmation(self, configured: Path) -> None:
        store = SqliteStateStore(configured / "state.sqlite3")
        store.mark_synced(event("a"), "r", "c", NOW)
        store.close()
        result = runner.invoke(cli.app, ["reset", SOURCE], input="n\n")
        assert result.exit_code == 1
        store = SqliteStateStore(configured / "state.sqlite3")
        assert store.records(SOURCE)
        store.close()

    def test_clears_state_with_yes(self, configured: Path) -> None:
        store = SqliteStateStore(configured / "state.sqlite3")
        store.mark_synced(event("a"), "r", "c", NOW)
        store.close()
        assert runner.invoke(cli.app, ["reset", SOURCE, "--yes"]).exit_code == 0
        store = SqliteStateStore(configured / "state.sqlite3")
        assert store.records(SOURCE) == {}
        store.close()


class TestAuth:
    def test_requests_scopes_from_config(
        self, configured: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[Any] = []
        monkeypatch.setattr(cli, "run_consent_flow", lambda *a: calls.append(a))
        assert runner.invoke(cli.app, ["auth"]).exit_code == 0
        assert calls[0][2] == ["https://www.googleapis.com/auth/calendar.app.created"]

    def test_reports_failure(self, configured: Path) -> None:
        result = runner.invoke(cli.app, ["auth"])
        assert result.exit_code == 1
        assert "setup-google" in result.output


class _FakeService:
    calls: list[str]

    def __init__(self) -> None:
        self.plist_path = Path("/tmp/x.plist")  # noqa: S108

    def install(self, _config: Path, _logs: Path) -> None:
        _FakeService.calls.append("install")

    def uninstall(self) -> None:
        _FakeService.calls.append("uninstall")


class TestService:
    @pytest.fixture(autouse=True)
    def fake(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _FakeService.calls = []
        monkeypatch.setattr(cli, "LaunchdService", _FakeService)

    def test_install_validates_config_first(self, home: Path) -> None:
        result = runner.invoke(cli.app, ["service", "install"])
        assert result.exit_code == 1
        assert _FakeService.calls == []

    def test_install_and_uninstall(self, configured: Path) -> None:
        assert runner.invoke(cli.app, ["service", "install"]).exit_code == 0
        assert runner.invoke(cli.app, ["service", "uninstall"]).exit_code == 0
        assert _FakeService.calls == ["install", "uninstall"]


class TestRunCommand:
    def test_starts_the_daemon(self, configured: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        started: list[object] = []
        monkeypatch.setattr(cli, "run_daemon", lambda *a: started.append(a))
        assert runner.invoke(cli.app, ["run"]).exit_code == 0
        assert started

    def test_config_is_loaded_lazily_so_a_bad_one_cannot_prevent_startup(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        started: list[object] = []
        monkeypatch.setattr(cli, "run_daemon", lambda *a: started.append(a))
        assert runner.invoke(cli.app, ["run"]).exit_code == 0
        assert started

    def test_second_daemon_is_refused(self, configured: Path) -> None:
        with FileLock(AppPaths.default().daemon_lock):
            result = runner.invoke(cli.app, ["run"])
        assert result.exit_code == 1
        assert "already running" in result.output


class TestRunDaemon:
    """The process wrapper: a real SIGTERM must stop it and release everything."""

    def test_sigterm_stops_the_daemon_and_releases_the_lock(
        self, configured: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        paths = AppPaths.default()
        config = load_config(paths.config_file)
        saved = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
        ticks: list[bool] = []

        def fake_tick(scheduler: Any) -> None:
            ticks.append(True)
            signal.raise_signal(signal.SIGTERM)

        monkeypatch.setattr(Scheduler, "tick", fake_tick)
        try:
            run_daemon(lambda: config, paths, FakeClock(), NullNotifier())
        finally:
            signal.signal(signal.SIGTERM, saved[0])
            signal.signal(signal.SIGINT, saved[1])
        assert ticks == [True]
        with FileLock(paths.daemon_lock):
            pass


class TestWaitUntilReady:
    """A bad config or database must not exit: launchd would restart and re-notify every minute."""

    def test_notifies_once_and_keeps_waiting_until_fixed(self) -> None:
        notifier = RecordingNotifier()
        stop = threading.Event()
        attempts: list[int] = []
        good = AppConfig(sources=[])

        def loader() -> AppConfig:
            attempts.append(1)
            if len(attempts) < 4:
                raise ConfigError("broken")
            return good

        assert wait_until_ready(loader, notifier, stop, retry_seconds=0) is good
        assert len(notifier.messages) == 1
        assert "broken" in notifier.messages[0][1]

    @pytest.mark.parametrize(
        "error", [PermissionError("denied"), sqlite3.DatabaseError("corrupt"), RuntimeError("new")]
    )
    def test_other_startup_problems_are_waited_out_too(self, error: Exception) -> None:
        notifier = RecordingNotifier()
        attempts: list[int] = []

        def loader() -> str:
            attempts.append(1)
            if len(attempts) == 1:
                raise error
            return "ready"

        assert wait_until_ready(loader, notifier, threading.Event(), retry_seconds=0) == "ready"
        assert len(notifier.messages) == 1

    def test_stop_ends_the_wait(self) -> None:
        stop = threading.Event()
        stop.set()

        def loader() -> AppConfig:
            raise ConfigError("broken")

        notifier = RecordingNotifier()
        assert wait_until_ready(loader, notifier, stop, retry_seconds=0) is None


class TestDaemonCycle:
    """The job wiring in the daemon, with real locks and state."""

    def build_job(self, configured: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
        paths = AppPaths.default()
        config = load_config(paths.config_file)
        clock = FakeClock()
        real_client = http_support.HttpClient
        http = real_client(clock, transport=httpx.MockTransport(feed), min_interval=0)
        store = SqliteStateStore(paths.state_db)
        job = daemon_runner._build_job(
            config,
            config.sources[0],
            paths,
            store,
            http,
            clock,
            threading.Event(),
            ControlFile(paths.control_file),
            StatusPublisher(StatusFile(paths.status_file), clock),
        )
        self.cleanup = (store, http)
        return job, paths

    def close(self) -> None:
        store, http = self.cleanup
        store.close()
        http.close()

    def test_success(
        self,
        configured: Path,
        fake_google: FakeGoogleCalendar,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job, _ = self.build_job(configured, monkeypatch)
        assert job.run() == (CycleResult.OK, None)
        self.close()

    def test_missing_token_is_a_failure_not_a_crash(
        self, configured: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job, _ = self.build_job(configured, monkeypatch)
        result, message = job.run()
        assert result is CycleResult.FAILED
        assert AuthError.__name__ in (message or "")
        self.close()

    def test_busy_when_another_sync_holds_the_lock(
        self, configured: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job, paths = self.build_job(configured, monkeypatch)
        with FileLock(paths.sync_lock):
            assert job.run() == (CycleResult.BUSY, None)
        self.close()


class TestDesktopAppCommands:
    def test_a_missing_gui_install_says_how_to_get_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "eventsync.gui.main", None)
        result = runner.invoke(cli.app, ["gui"])
        assert result.exit_code == 1
        assert "eventsync[gui]" in result.output.replace("\n", "")

    def test_passes_the_exit_code_and_the_background_choice_through(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[bool] = []

        def run_app(_paths: AppPaths, *, start_hidden: bool) -> int:
            calls.append(start_hidden)
            return 3

        monkeypatch.setattr("eventsync.gui.main.run_app", run_app)
        assert runner.invoke(cli.app, ["gui", "--background"]).exit_code == 3
        assert calls == [True]

    def test_installing_and_removing_the_launcher(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = home / "Applications" / "eventsync.app"
        monkeypatch.setattr(cli, "default_bundle_path", lambda: bundle)
        result = runner.invoke(cli.app, ["app", "install"])
        assert result.exit_code == 0, result.output
        assert (bundle / "Contents" / "Info.plist").is_file()
        launcher = next((bundle / "Contents" / "MacOS").iterdir())
        assert os.access(launcher, os.X_OK)
        assert (bundle / "Contents" / "Resources").is_dir()
        assert str(home) in launcher.read_text()
        assert runner.invoke(cli.app, ["app", "uninstall"]).exit_code == 0
        assert not bundle.exists()
        assert "Nothing" in runner.invoke(cli.app, ["app", "uninstall"]).output

    def test_doctor_reports_through_the_shared_checks(self, configured: Path) -> None:
        result = runner.invoke(cli.app, ["doctor"])
        assert "[ok  ] config" in result.output
