"""Problems found by independent review, each reproduced here before being fixed."""

from __future__ import annotations

import json
import logging
import os
import subprocess
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from eventsync.config import SAMPLE_CONFIG, AppPaths, parse_config
from eventsync.control.console import Console
from eventsync.control.diagnostics import _calendar_fix, run_checks
from eventsync.control.problems import CALENDAR_API_URL, FixAction
from eventsync.control.settings import SettingsEditor
from eventsync.control.status import Level
from eventsync.daemon.launchd import LaunchdService
from eventsync.daemon.runner import _publish_jobs
from eventsync.daemon.runtime import AgentStatus, JobStatus, StatusFile, StatusPublisher
from eventsync.daemon.scheduler import CycleResult, Job
from eventsync.domain.errors import (
    AuthError,
    CalendarGoneError,
    ConfigError,
    SinkUnavailableError,
    StoppedError,
)
from eventsync.domain.urls import is_web_url
from eventsync.sinks.google import auth
from eventsync.sinks.google.auth import TokenState, inspect_token, load_credentials
from eventsync.support.files import write_atomically
from eventsync.support.http import HttpClient
from eventsync.support.logging import configure_logging
from tests.fakes import FakeClock, FakeGoogleCalendar

FIXTURE = Path(__file__).parent.parent / "fixtures" / "livewhale_rows.json"
TOKEN = {"client_id": "a", "client_secret": "b", "refresh_token": "c",
         "scopes": ["https://www.googleapis.com/auth/calendar.app.created"]}  # fmt: skip
OFF = SAMPLE_CONFIG.replace('type = "livewhale"', 'type = "livewhale"\nenabled = false')


def launchctl(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 0, "", "")


def feed(_request: httpx.Request) -> httpx.Response:
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return httpx.Response(200, json={"meta": {"total_pages": 1}, "data": rows})


@pytest.fixture
def console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, google: FakeGoogleCalendar, clock: FakeClock
) -> Console:
    monkeypatch.setenv("EVENTSYNC_HOME", str(tmp_path))
    monkeypatch.setattr("eventsync.app.google_service", lambda _p, _s: google.service())
    paths = AppPaths.default()
    paths.config_file.write_text(SAMPLE_CONFIG)
    paths.config_file.with_name("client_secret.json").write_text(
        '{"installed": {"client_id": "i", "client_secret": "s"}}'
    )
    paths.token_file.parent.mkdir(parents=True, exist_ok=True)
    paths.token_file.write_text(json.dumps(TOKEN))
    return Console(
        paths,
        clock=clock,
        launchd=LaunchdService(agents_dir=tmp_path / "agents", runner=launchctl, uid=501),
        http_factory=lambda c: HttpClient(c, transport=httpx.MockTransport(feed), min_interval=0),
    )


class TestTurnedOffSites:
    def test_a_sync_is_refused_and_writes_nothing(
        self, console: Console, google: FakeGoogleCalendar
    ) -> None:
        console.paths.config_file.write_text(OFF)
        with pytest.raises(ConfigError, match="turned off"):
            console.sync("berkeley")
        assert google.requests == []

    def test_a_preview_is_still_allowed_for_choosing_filters(self, console: Console) -> None:
        console.paths.config_file.write_text(OFF)
        assert console.preview("berkeley").plan.actions


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://events.berkeley.edu/x", True),
        ("http://a.edu", True),
        ("HTTPS://A.EDU", True),
        ("file:///etc/passwd", False),
        ("javascript:alert(1)", False),
        ("x-apple.systempreferences:com.apple.preference", False),
        ("ssh://a.edu", False),
        ("https://", False),
        ("//a.edu/x", False),
        ("", False),
        (None, False),
        ("http://[bad", False),
    ],
)
def test_only_web_links_are_followed(url: str | None, allowed: bool) -> None:
    assert is_web_url(url) is allowed


def test_the_site_cannot_put_a_local_link_on_an_event() -> None:
    from eventsync.sources.livewhale.mapper import _web_url  # noqa: PLC0415

    assert _web_url("file:///Users/x/secret") is None
    assert _web_url(" https://a.edu/e ") == "https://a.edu/e"


@pytest.mark.parametrize(
    "name",
    ["requests_oauthlib", "oauthlib", "google.auth", "google_auth_oauthlib", "urllib3", "httpx"],
)
def test_detailed_logging_never_records_what_signing_in_sends(tmp_path: Path, name: str) -> None:
    configure_logging("DEBUG", tmp_path / "log.txt", to_stderr=False)
    try:
        logger = logging.getLogger(f"{name}.child")
        assert not logger.isEnabledFor(logging.DEBUG)
        assert logging.getLogger("eventsync").isEnabledFor(logging.DEBUG)
    finally:
        root = logging.getLogger()
        for handler in root.handlers[:]:
            root.removeHandler(handler)
            handler.close()


class TestComments:
    def edit(self, tmp_path: Path) -> tuple[SettingsEditor, Path]:
        path = tmp_path / "config.toml"
        path.write_text(SAMPLE_CONFIG)
        return SettingsEditor(path), path

    def test_changing_the_website_keeps_every_comment(self, tmp_path: Path) -> None:
        editor, path = self.edit(tmp_path)
        loaded = editor.load()
        source = loaded.config.sources[0]
        changed = source.model_copy(update={"options": {"base_url": "https://b.edu"}})
        editor.save_source(changed, stamp=loaded.stamp)
        text = path.read_text()
        assert 'base_url = "https://b.edu"' in text
        for line in SAMPLE_CONFIG.splitlines():
            if line.startswith("#"):
                assert line in text

    def test_removing_an_option_keeps_the_rest(self, tmp_path: Path) -> None:
        editor, path = self.edit(tmp_path)
        text = path.read_text().replace(
            'base_url = "https://events.berkeley.edu"',
            'base_url = "https://events.berkeley.edu"\nslice_days = 10',
        )
        path.write_text(text)
        loaded = editor.load()
        source = loaded.config.sources[0]
        changed = source.model_copy(update={"options": {"base_url": source.options["base_url"]}})
        editor.save_source(changed, stamp=loaded.stamp)
        assert "slice_days" not in path.read_text()

    def test_clearing_the_filters_keeps_their_commented_examples(self, tmp_path: Path) -> None:
        editor, path = self.edit(tmp_path)
        loaded = editor.load()
        source = loaded.config.sources[0]
        from eventsync.config import FilterConfig  # noqa: PLC0415

        cleared = source.model_copy(update={"filter": FilterConfig()})
        reloaded = editor.save_source(cleared, stamp=loaded.stamp)
        assert reloaded.config.sources[0].filter == FilterConfig()
        assert '# title_exclude = ["^Open Rec"' in path.read_text()
        assert "Exclude from Main Calendar" not in path.read_text()


def test_restoring_keeps_the_file_it_replaces(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(SAMPLE_CONFIG)
    editor = SettingsEditor(path)
    loaded = editor.load()
    editor.set_log_level("DEBUG")
    assert loaded.stamp
    path.write_text("# hours of careful hand edits, with a typo [[")
    editor.restore_backup()
    assert editor.replaced_path.read_text().startswith("# hours of careful")
    assert editor.load().config.logging.level != "DEBUG"
    assert editor.replaced_path.stat().st_mode & 0o077 == 0


def test_an_undecodable_backup_is_a_plain_error(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(SAMPLE_CONFIG)
    editor = SettingsEditor(path)
    editor.backup_path.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(ConfigError):
        editor.restore_backup()


@pytest.mark.parametrize(
    ("error", "fix"),
    [
        (CalendarGoneError("gone"), FixAction.START_OVER),
        (AuthError("expired"), FixAction.RECONNECT_GOOGLE),
        (SinkUnavailableError("wifi"), FixAction.NONE),
    ],
)
def test_start_over_is_only_offered_when_the_calendar_is_gone(error: Any, fix: FixAction) -> None:
    assert _calendar_fix(error) is fix


class TestAgentFailuresAreVisible:
    def test_a_failure_before_any_run_reaches_the_overview(
        self, console: Console, clock: FakeClock
    ) -> None:
        """Regression: nothing in the history, so the Overview would say all was well."""
        StatusFile(console.paths.status_file).write(
            AgentStatus(
                pid=os.getpid(),
                started_at=clock.now(),
                updated_at=clock.now(),
                jobs=(
                    JobStatus(
                        source_id="berkeley",
                        consecutive_failures=2,
                        last_error="ConfigError: bad time zone",
                    ),
                ),
            )
        )
        overview = console.overview()
        assert overview.level is Level.ATTENTION
        assert any("bad time zone" in p.explanation for p in overview.problems)

    def test_recovering_clears_it(self, clock: FakeClock) -> None:
        import threading  # noqa: PLC0415

        from eventsync.daemon.scheduler import Scheduler  # noqa: PLC0415
        from tests.fakes import RecordingNotifier  # noqa: PLC0415

        results = [(CycleResult.FAILED, "ConfigError: x"), (CycleResult.OK, None)]
        job = Job("a", timedelta(hours=1), lambda: results.pop(0))
        scheduler = Scheduler([job], clock, RecordingNotifier(), threading.Event())
        scheduler._run_job(job)
        assert job.last_error == "ConfigError: x"
        scheduler._run_job(job)
        assert job.last_error is None


class TestSiteOptions:
    def test_an_unknown_time_zone_is_refused(self, console: Console) -> None:
        source = console.load_settings().config.sources[0]
        wrong = source.model_copy(
            update={"options": {**source.options, "timezone": "Mars/Olympus"}}
        )
        problem = console.validate_site_options(wrong)
        assert problem is not None
        assert "Mars/Olympus" in problem

    def test_a_blank_address_is_refused(self, console: Console) -> None:
        source = console.load_settings().config.sources[0]
        assert console.validate_site_options(
            source.model_copy(update={"options": {"base_url": ""}})
        )


class TestChangingCalendars:
    def test_leaving_an_existing_calendar_makes_the_new_one(
        self, console: Console, google: FakeGoogleCalendar
    ) -> None:
        """Regression: it kept writing to "primary", having been told to use a new calendar."""
        google.calendars["primary"] = {"id": "primary"}
        google.events["primary"] = {}
        console.paths.config_file.write_text(
            SAMPLE_CONFIG.replace('calendar_name = "UC Berkeley Events"', 'calendar_id = "primary"')
        )
        scope = "https://www.googleapis.com/auth/calendar.events.owned"
        console.paths.token_file.write_text(
            json.dumps({**TOKEN, "scopes": [scope, *TOKEN["scopes"]]})
        )
        console.sync("berkeley", limit=1)
        assert len(google.live_events("primary")) == 1
        loaded = console.load_settings()
        source = loaded.config.sources[0].model_copy(
            update={"calendar_id": None, "calendar_name": "A New One"}
        )
        console.save_site(source, stamp=loaded.stamp)
        console.sync("berkeley", limit=1)
        created = [c for c in google.calendars if c != "primary"]
        assert len(created) == 1
        assert len(google.live_events(created[0])) == 1

    def test_other_saves_leave_the_remembered_calendar_alone(
        self, console: Console, google: FakeGoogleCalendar
    ) -> None:
        console.sync("berkeley", limit=1)
        loaded = console.load_settings()
        source = loaded.config.sources[0].model_copy(update={"horizon_days": 90})
        console.save_site(source, stamp=loaded.stamp)
        console.sync("berkeley", limit=1)
        assert len(google.calendars) == 1


class TestStoppingWhileReading:
    def test_stopped_before_the_next_request(self, clock: FakeClock) -> None:
        requests: list[str] = []

        def counting(request: httpx.Request) -> httpx.Response:
            requests.append(str(request.url))
            return httpx.Response(200, json={})

        client = HttpClient(clock, transport=httpx.MockTransport(counting), min_interval=0)
        client.get("https://a.edu/1")
        client.should_cancel = lambda: True
        with pytest.raises(StoppedError):
            client.get("https://a.edu/2")
        assert len(requests) == 1
        client.close()

    def test_a_stopped_sync_changes_nothing_and_is_not_a_failure(
        self, console: Console, google: FakeGoogleCalendar
    ) -> None:
        console.sync("berkeley", limit=1)
        before = len(console.events("berkeley"))
        report = console.sync("berkeley", should_stop=lambda: True)
        assert report.outcome == "partial"
        assert report.detail == "stopped on request"
        assert report.plan.actions == ()
        assert len(console.events("berkeley")) == before
        assert console.runs()[0].outcome == "partial"

    def test_a_stopped_preview_says_so(self, console: Console) -> None:
        report = console.preview("berkeley", should_stop=lambda: True)
        assert report.detail == "stopped on request"
        assert report.plan.actions == ()


class TestTokenFile:
    def test_a_token_that_is_not_an_object_is_unreadable_not_a_crash(self, tmp_path: Path) -> None:
        path = tmp_path / "t.json"
        path.write_text("[1, 2]")
        assert inspect_token(path, []) is TokenState.UNREADABLE
        with pytest.raises(AuthError):
            load_credentials(path, [])

    def test_a_refresh_never_overwrites_a_sign_in_that_just_finished(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "t.json"
        path.write_text(json.dumps(TOKEN))
        path.chmod(0o600)
        newer = json.dumps({**TOKEN, "refresh_token": "from the new sign-in"})

        def refresh_while_someone_signs_in(_credentials: Any) -> None:
            path.write_text(newer)

        monkeypatch.setattr(auth, "refresh", refresh_while_someone_signs_in)
        load_credentials(path, TOKEN["scopes"])  # type: ignore[arg-type]
        assert path.read_text() == newer

    def test_a_refresh_saves_when_nothing_else_happened(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "t.json"
        path.write_text(json.dumps(TOKEN))
        path.chmod(0o600)
        saved: list[Any] = []
        monkeypatch.setattr(auth, "refresh", lambda _c: None)
        monkeypatch.setattr(auth, "_save", lambda c, _f: saved.append(c))
        load_credentials(path, TOKEN["scopes"])  # type: ignore[arg-type]
        assert saved


class TestWritingFiles:
    def test_a_symbolic_link_stays_one(self, tmp_path: Path) -> None:
        """Regression: launchd was given the real path, so it never saw the app's edits."""
        real = tmp_path / "dotfiles" / "config.toml"
        real.parent.mkdir()
        real.write_text("old")
        link = tmp_path / "config.toml"
        link.symlink_to(real)
        write_atomically(link, "new")
        assert link.is_symlink()
        assert real.read_text() == "new"

    def test_failure_leaves_nothing_behind(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "f"
        path.write_text("old")

        def fail(_descriptor: int) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(os, "fsync", fail)
        with pytest.raises(OSError, match="disk full"):
            write_atomically(path, "new")
        assert path.read_text() == "old"
        assert [p.name for p in tmp_path.iterdir()] == ["f"]


def test_a_home_folder_that_cannot_be_expanded_is_a_config_error(tmp_path: Path) -> None:
    text = SAMPLE_CONFIG.replace('"client_secret.json"', '"~no-such-user-here/secret.json"')
    with pytest.raises(ConfigError):
        parse_config(text, tmp_path / "c.toml")


def test_a_database_problem_cannot_take_down_the_scheduler(clock: FakeClock) -> None:
    import sqlite3  # noqa: PLC0415

    def broken() -> None:
        raise sqlite3.OperationalError("disk I/O error")

    job = Job("a", timedelta(hours=1), lambda: (None, None), last_success=broken)  # type: ignore[arg-type,return-value]
    assert job.latest_success() is None


def test_the_agent_publishes_a_job_failure_for_the_app_to_read(
    tmp_path: Path, clock: FakeClock
) -> None:
    """The whole path from a failed job to what the app reads, through the real status file."""
    file = StatusFile(tmp_path / "agent-status.json")
    job = Job("berkeley", timedelta(hours=1), lambda: (CycleResult.FAILED, "ConfigError: x"))
    job.last_error = "ConfigError: x"
    job.consecutive_failures = 3
    _publish_jobs(StatusPublisher(file, clock), [job])
    status = file.read()
    assert status is not None
    assert status.jobs[0].last_error == "ConfigError: x"
    assert status.jobs[0].consecutive_failures == 3


def test_a_disabled_calendar_api_is_never_answered_with_signing_in_again(
    console: Console, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    """Found on a real first run: signing in can't fix this, so the Health Check must not offer it.

    The message is the real sink's translation of Google's real answer.
    """
    console.sync("berkeley", limit=1)

    def api_turned_off(*_args: object) -> None:
        raise AuthError(
            "HTTP 403 ['accessNotConfigured']: Google Calendar API has not been used in project 1 "
            "before or it is disabled.; enable the Calendar API: see docs/setup-google.md"
        )

    monkeypatch.setattr("eventsync.control.diagnostics.build_sink", api_turned_off)
    checks = list(
        run_checks(
            lambda: console.load_settings().config,
            console.paths,
            HttpClient(clock, transport=httpx.MockTransport(feed), min_interval=0),
            clock,
        )
    )
    check = next(c for c in checks if c.name == "calendar for berkeley")
    assert not check.passed
    assert check.fix is FixAction.OPEN_URL
    assert check.url == CALENDAR_API_URL
