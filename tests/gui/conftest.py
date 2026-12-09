"""A real app against real files and engine, with a stub site and a fake Google."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from eventsync.config import SAMPLE_CONFIG, AppPaths
from eventsync.control.console import Console
from eventsync.control.preferences import Preferences, PreferencesFile
from eventsync.daemon.launchd import LaunchdService
from eventsync.gui import main_window, settings_window
from eventsync.gui.collector import MainThreadCollector
from eventsync.gui.controller import AppController
from eventsync.gui.main_window import MainWindow
from eventsync.gui.pages import events as events_page
from eventsync.gui.pages import sites as sites_page
from eventsync.support.http import HttpClient
from tests.fakes import FakeClock, FakeGoogleCalendar

FIXTURE = Path(__file__).parent.parent / "fixtures" / "livewhale_rows.json"
GOOD_SECRETS = '{"installed": {"client_id": "id", "client_secret": "secret"}}'
TOKEN = json.dumps(
    {
        "client_id": "a",
        "client_secret": "b",
        "refresh_token": "c",
        "token": "d",
        "scopes": ["https://www.googleapis.com/auth/calendar.app.created"],
    }
)


def feed(_request: httpx.Request) -> httpx.Response:
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return httpx.Response(200, json={"meta": {"total_pages": 1}, "data": rows})


@pytest.fixture(scope="session", autouse=True)
def _collect_on_the_interface_thread(qapp: QApplication) -> Iterator[None]:
    """The same arrangement as the real app, whose absence caused intermittent aborts here."""
    collector = MainThreadCollector()
    collector.start()
    yield
    collector.stop()


@dataclass
class Launchctl:
    """Stands in for launchctl, so tests can't change the real login items."""

    commands: list[list[str]] = field(default_factory=list)
    fail_bootstrap: bool = False

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(list(command))
        if self.fail_bootstrap and command[1] == "bootstrap":
            return subprocess.CompletedProcess(command, 1, "", "denied")
        return subprocess.CompletedProcess(command, 0, "", "")


@dataclass
class Dialogs:
    """Stands in for modal dialogs. Each confirmation records what it said."""

    answer: bool = True
    confirmations: list[tuple[str, str, str]] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)

    def confirm(self, _parent: object, title: str, text: str, action: str, **_kw: Any) -> bool:
        self.confirmations.append((title, text, action))
        return self.answer

    def show_error(self, _parent: object, title: str, text: str) -> None:
        self.errors.append((title, text))


@pytest.fixture
def dialogs(monkeypatch: pytest.MonkeyPatch) -> Dialogs:
    double = Dialogs()
    for module in (main_window, sites_page, settings_window):
        monkeypatch.setattr(module, "confirm", double.confirm)
    for module in (main_window, sites_page, settings_window, events_page):
        monkeypatch.setattr(module, "show_error", double.show_error)
    return double


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """URLs and paths the app tried to open."""
    urls: list[str] = []

    def record(url: QUrl) -> bool:
        urls.append(url.toString())
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", record)
    return urls


@dataclass
class Home:
    paths: AppPaths
    console: Console
    clock: FakeClock
    launchctl: Launchctl
    google: FakeGoogleCalendar
    sign_ins: list[list[str]]

    def preferences(self) -> Preferences:
        return PreferencesFile(self.paths.preferences_file).load()

    def configure(self, text: str = SAMPLE_CONFIG) -> None:
        self.paths.config_file.write_text(text, encoding="utf-8")

    def add_secrets(self) -> None:
        self.paths.config_file.with_name("client_secret.json").write_text(GOOD_SECRETS)

    def sign_in(self) -> None:
        self.paths.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.paths.token_file.write_text(TOKEN)

    def ready(self) -> None:
        self.configure()
        self.add_secrets()
        self.sign_in()


class _FakeCredentials:
    def to_json(self) -> str:
        return TOKEN


@pytest.fixture
def home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, google: FakeGoogleCalendar
) -> Iterator[Home]:
    monkeypatch.setenv("EVENTSYNC_HOME", str(tmp_path))
    monkeypatch.setattr("eventsync.app.google_service", lambda _paths, _scopes: google.service())
    paths = AppPaths.default()
    tmp_path.mkdir(exist_ok=True)
    clock = FakeClock()
    launchctl = Launchctl()
    sign_ins: list[list[str]] = []

    def obtain(_secrets: Path, scopes: list[str], **_kw: Any) -> _FakeCredentials:
        sign_ins.append(scopes)
        return _FakeCredentials()

    def http(the_clock: Any) -> HttpClient:
        return HttpClient(the_clock, transport=httpx.MockTransport(feed), min_interval=0)

    console = Console(
        paths,
        clock=clock,
        launchd=LaunchdService(agents_dir=tmp_path / "agents", runner=launchctl, uid=501),
        http_factory=http,
        obtain=obtain,
    )
    yield Home(paths, console, clock, launchctl, google, sign_ins)


@pytest.fixture
def controller(home: Home, qtbot: QtBot) -> Iterator[AppController]:
    the_controller = AppController(home.console)
    yield the_controller
    the_controller.shutdown(wait_seconds=10)


WindowFactory = Callable[[], MainWindow]


@pytest.fixture
def make_window(
    home: Home, qtbot: QtBot, dialogs: Dialogs, opened: list[str]
) -> Iterator[WindowFactory]:
    """Opens the real main window. Call after arranging the files, as a launch would find them."""
    made: list[tuple[AppController, MainWindow]] = []

    def build() -> MainWindow:
        controller = AppController(home.console)
        window = MainWindow(controller)
        qtbot.addWidget(window)
        window.show()
        made.append((controller, window))
        return window

    yield build
    for controller, window in made:
        controller.shutdown(wait_seconds=10)
        window._really_quit = True
        window.settings_window.close()
