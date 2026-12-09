"""The app's single route to the engine, with no interface toolkit involved."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from eventsync.config import SAMPLE_CONFIG, AppPaths
from eventsync.control.console import BusyError, CancelledError, Console
from eventsync.control.status import Level
from eventsync.daemon.launchd import LaunchdService
from eventsync.daemon.lock import FileLock
from eventsync.domain.errors import AuthError, ConfigError
from eventsync.support.http import HttpClient
from tests.fakes import FakeClock, FakeGoogleCalendar

FIXTURE = Path(__file__).parent.parent / "fixtures" / "livewhale_rows.json"
SECRETS = '{"installed": {"client_id": "i", "client_secret": "s"}}'
TOKEN = {"client_id": "a", "client_secret": "b", "refresh_token": "c",
         "scopes": ["https://www.googleapis.com/auth/calendar.app.created"]}  # fmt: skip


class Credentials:
    def to_json(self) -> str:
        return json.dumps(TOKEN)


def feed(_request: httpx.Request) -> httpx.Response:
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return httpx.Response(200, json={"meta": {"total_pages": 1}, "data": rows})


def launchctl(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 0, "", "")


@pytest.fixture
def console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, google: FakeGoogleCalendar, clock: FakeClock
) -> Console:
    monkeypatch.setenv("EVENTSYNC_HOME", str(tmp_path))
    monkeypatch.setattr("eventsync.app.google_service", lambda _p, _s: google.service())
    return Console(
        AppPaths.default(),
        clock=clock,
        launchd=LaunchdService(agents_dir=tmp_path / "agents", runner=launchctl, uid=501),
        http_factory=lambda c: HttpClient(c, transport=httpx.MockTransport(feed), min_interval=0),
        obtain=lambda *_a, **_k: Credentials(),
    )


def configure(console: Console) -> None:
    console.paths.config_file.write_text(SAMPLE_CONFIG)


def ready(console: Console) -> None:
    configure(console)
    console.paths.config_file.with_name("client_secret.json").write_text(SECRETS)
    console.paths.token_file.parent.mkdir(parents=True, exist_ok=True)
    console.paths.token_file.write_text(json.dumps(TOKEN))


class TestOverview:
    def test_nothing_set_up(self, console: Console) -> None:
        assert console.overview().level is Level.SETUP

    def test_never_raises_for_a_broken_file(self, console: Console) -> None:
        console.paths.config_file.write_text("[[nope")
        assert console.overview().problems

    def test_never_raises_for_a_corrupt_database(self, console: Console) -> None:
        ready(console)
        console.paths.state_db.parent.mkdir(parents=True, exist_ok=True)
        console.paths.state_db.write_bytes(b"not a database" * 200)
        overview = console.overview()
        assert overview.level is Level.ATTENTION


class TestSetupState:
    def test_progresses_as_files_appear(self, console: Console) -> None:
        assert not console.setup_state().has_config
        ready(console)
        state = console.setup_state()
        assert state.has_config
        assert state.has_credentials
        assert state.done_connect()
        assert not state.has_synced

    def test_trying_a_few_events_counts_as_having_synced(self, console: Console) -> None:
        """Regression: the assistant kept asking, as a run that stops at its limit is partial."""
        ready(console)
        report = console.sync("berkeley", limit=1)
        assert report.outcome == "partial"
        assert console.setup_state().has_synced


class TestRuns:
    def test_preview_writes_nothing_and_needs_no_sign_in(
        self, console: Console, google: FakeGoogleCalendar
    ) -> None:
        configure(console)
        report = console.preview("berkeley")
        assert report.plan.actions
        assert google.requests == []
        assert not console.paths.token_file.exists()

    def test_a_second_sync_is_refused_while_one_is_running(self, console: Console) -> None:
        ready(console)
        with FileLock(console.paths.sync_lock), pytest.raises(BusyError):
            console.sync("berkeley")

    def test_the_lock_is_free_again_after_a_failure(
        self, console: Console, google: FakeGoogleCalendar
    ) -> None:
        ready(console)
        google.fail_next(401, "authError")
        with pytest.raises(AuthError):
            console.sync("berkeley")
        console.sync("berkeley", limit=1)

    def test_reports_progress(self, console: Console) -> None:
        ready(console)
        seen: list[Any] = []
        console.sync("berkeley", limit=2, on_progress=seen.append)
        assert seen

    def test_forgetting_is_refused_while_a_sync_runs(self, console: Console) -> None:
        ready(console)
        with FileLock(console.paths.sync_lock), pytest.raises(BusyError):
            console.forget_source("berkeley")

    def test_forgetting_leaves_the_calendar_alone(
        self, console: Console, google: FakeGoogleCalendar
    ) -> None:
        ready(console)
        console.sync("berkeley", limit=2)
        calendar = next(iter(google.calendars))
        before = len(google.live_events(calendar))
        console.forget_source("berkeley")
        assert console.events("berkeley") == []
        assert len(google.live_events(calendar)) == before


class TestSignIn:
    def test_saves_the_token_privately(self, console: Console) -> None:
        configure(console)
        console.paths.config_file.with_name("client_secret.json").write_text(SECRETS)
        console.connect_google()
        assert console.has_google_token()
        assert console.paths.token_file.stat().st_mode & 0o077 == 0

    def test_cancelling_discards_whatever_arrives_later(self, tmp_path: Path, clock: Any) -> None:
        release = threading.Event()

        def obtain(*_a: Any, **_k: Any) -> Credentials:
            release.wait(5)
            return Credentials()

        paths = AppPaths.default(tmp_path / "config.toml")
        the_console = Console(paths, clock=clock, obtain=obtain)
        paths.config_file.write_text(SAMPLE_CONFIG)
        with pytest.raises(CancelledError):
            the_console.connect_google(should_stop=lambda: True)
        release.set()
        assert not paths.token_file.exists()

    def test_a_library_failure_of_any_kind_becomes_a_plain_message(
        self, tmp_path: Path, clock: Any
    ) -> None:
        def obtain(*_a: Any, **_k: Any) -> None:
            raise AttributeError("'NoneType' has no attribute 'split'")

        paths = AppPaths.default(tmp_path / "config.toml")
        the_console = Console(paths, clock=clock, obtain=obtain)
        paths.config_file.write_text(SAMPLE_CONFIG)
        with pytest.raises(AuthError, match="Sign-in didn't finish"):
            the_console.connect_google()

    def test_missing_credentials_are_reported_as_such(self, tmp_path: Path, clock: Any) -> None:
        def obtain(*_a: Any, **_k: Any) -> None:
            raise ConfigError("no credentials file")

        paths = AppPaths.default(tmp_path / "config.toml")
        paths.config_file.write_text(SAMPLE_CONFIG)
        with pytest.raises(ConfigError, match="no credentials"):
            Console(paths, clock=clock, obtain=obtain).connect_google()

    def test_disconnecting_removes_only_the_token(self, console: Console) -> None:
        ready(console)
        console.disconnect_google()
        assert not console.has_google_token()
        assert console.credentials_problem() is None
        console.disconnect_google()


class TestCredentials:
    def test_no_file(self, console: Console) -> None:
        assert console.credentials_problem() == "No credentials file yet."

    def test_a_good_file(self, console: Console, tmp_path: Path) -> None:
        download = tmp_path / "d.json"
        download.write_text(SECRETS)
        console.install_credentials(download)
        assert console.credentials_problem() is None

    def test_a_config_may_name_its_own_location(self, console: Console, tmp_path: Path) -> None:
        console.paths.config_file.write_text(
            SAMPLE_CONFIG.replace('"client_secret.json"', '"elsewhere/own.json"')
        )
        assert console.client_secrets_path() == tmp_path / "elsewhere" / "own.json"


class TestSiteTypes:
    def test_the_built_in_type_is_offered_with_a_form(self, console: Console) -> None:
        types = {t.name: t for t in console.site_types()}
        assert "base_url" in types["livewhale"].options_schema["properties"]

    def test_options_are_checked_by_the_plugin(self, console: Console) -> None:
        configure(console)
        source = console.load_settings().config.sources[0]
        assert console.validate_site_options(source) is None
        wrong = source.model_copy(update={"options": {"base_url": "nope"}})
        assert console.validate_site_options(wrong)

    def test_an_unknown_type_is_reported_not_raised(self, console: Console) -> None:
        configure(console)
        source = console.load_settings().config.sources[0]
        assert console.validate_site_options(source.model_copy(update={"type": "gone"}))


class TestLogTail:
    def test_no_log_yet(self, console: Console) -> None:
        assert console.log_tail() == ""

    def test_only_the_end_of_a_huge_log(self, console: Console) -> None:
        console.paths.log_file.parent.mkdir(parents=True, exist_ok=True)
        console.paths.log_file.write_text("old\n" * 2_000_000 + "newest\n")
        tail = console.log_tail()
        assert tail.endswith("newest\n")
        assert len(tail) < 2_000_000

    def test_undecodable_bytes_dont_stop_it(self, console: Console) -> None:
        console.paths.log_file.parent.mkdir(parents=True, exist_ok=True)
        console.paths.log_file.write_bytes(b"ok\n\xff\xfe bad\n")
        assert "ok" in console.log_tail()


class TestPauseAndAgent:
    def test_pause_and_resume_reach_the_agent_through_its_file(
        self, console: Console, clock: FakeClock
    ) -> None:
        ready(console)
        console.pause(None)
        assert console.overview().paused
        console.resume()
        assert not console.overview().paused

    def test_starting_the_agent_validates_the_settings_first(self, console: Console) -> None:
        console.paths.config_file.write_text("[[nope")
        with pytest.raises(ConfigError):
            console.start_agent()
        assert not console.launchd.is_installed

    def test_stopping_during_a_sync_asks_the_agent(self, console: Console) -> None:
        console.stop_agent_sync()
        control = json.loads(console.paths.control_file.read_text())
        assert control["stop_requested_at"]
