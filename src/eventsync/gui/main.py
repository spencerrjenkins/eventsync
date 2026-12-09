"""Start the app: one instance, one window, one menu bar item."""

from __future__ import annotations

import hashlib
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from PySide6.QtCore import QEvent, QLockFile, QObject
from PySide6.QtGui import QAction
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu

from eventsync.config import AppPaths
from eventsync.control.bundle import APP_NAME, default_bundle_path
from eventsync.control.console import Console
from eventsync.gui import icons, mac
from eventsync.gui.collector import MainThreadCollector
from eventsync.gui.controller import AppController
from eventsync.gui.main_window import MainWindow
from eventsync.gui.menu_bar import MenuBarItem
from eventsync.gui.widgets import show_error

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT_MS = 500


def _socket_name(lock_path: Path) -> str:
    """A short name unique to this data folder, as socket paths have a low length limit."""
    digest = hashlib.sha256(str(lock_path).encode()).hexdigest()[:16]
    return f"eventsync-{digest}"


class SingleInstance:
    """Lets the first process run, and makes any later one bring it forward and exit."""

    def __init__(self, lock_path: Path, on_activated: object = None) -> None:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._name = _socket_name(lock_path)
        self._lock = QLockFile(str(lock_path))
        self._lock.setStaleLockTime(0)
        self._server: QLocalServer | None = None
        self.acquired = self._lock.tryLock(0)
        self.on_activated = on_activated

    def notify_existing(self) -> bool:
        socket = QLocalSocket()
        socket.connectToServer(self._name)
        if not socket.waitForConnected(_CONNECT_TIMEOUT_MS):
            return False
        socket.write(b"show")
        socket.flush()
        socket.waitForBytesWritten(_CONNECT_TIMEOUT_MS)
        socket.disconnectFromServer()
        return True

    def listen(self, parent: QObject) -> None:
        QLocalServer.removeServer(self._name)
        self._server = QLocalServer(parent)
        self._server.newConnection.connect(self._connected)
        if not self._server.listen(self._name):
            logger.warning("instance_server_failed error=%s", self._server.errorString())

    def _connected(self) -> None:
        assert self._server is not None  # noqa: S101 - only connected after being set.
        connection = self._server.nextPendingConnection()
        if connection is not None:
            connection.disconnected.connect(connection.deleteLater)
        if callable(self.on_activated):
            self.on_activated()

    def release(self) -> None:
        if self._server is not None:
            self._server.close()
        self._lock.unlock()


@dataclass(slots=True)
class Shell:
    """Everything that makes up the running app."""

    controller: AppController
    window: MainWindow
    menu_bar: MenuBarItem
    dock_menu: QMenu


class AppEvents(QObject):
    """Respond to the system: reopening from the Dock or Finder, and being told to quit."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self._window = window

    def eventFilter(self, _watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Quit:
            self._window.prepare_to_exit()
        elif (
            event.type() == QEvent.Type.ApplicationActivate
            and not self._window.isVisible()
            and not self._window.settings_window.isVisible()
        ):
            self._window.present()
        return False


class UnexpectedErrors:
    """The last line of defense, for an error that nothing else expected.

    Qt can't pass an exception through its event loop, so one raised in a button's handler would
    otherwise disappear, leaving a button that seems to do nothing.
    """

    def __init__(self, window: MainWindow) -> None:
        self._window = window
        self._showing = False

    def __call__(
        self,
        kind: type[BaseException],
        error: BaseException,
        traceback: TracebackType | None,
    ) -> None:
        logger.error("unexpected_error", exc_info=(kind, error, traceback))
        if not isinstance(error, Exception) or self._showing:
            return
        self._showing = True
        try:
            show_error(
                self._window,
                "Something went wrong",
                f"{error}\n\nThe details are in the log.",
            )
        finally:
            self._showing = False


def login_item_command() -> list[str]:
    """How to start at login. Prefers the bundle, so it has the right name and icon."""
    bundle = default_bundle_path()
    if bundle.exists():
        return ["/usr/bin/open", "-g", str(bundle), "--args", "--background"]
    return [sys.executable, "-m", "eventsync", "gui", "--background"]


def build_shell(console: Console) -> Shell:
    """Create the windows. Separate from ``run_app`` so tests can drive the real thing."""
    controller = AppController(console)
    menu_bar_holder: list[MenuBarItem] = []

    def menu_bar_changed(on: bool) -> None:
        for item in menu_bar_holder:
            item.set_visible(on)

    window = MainWindow(
        controller, login_item_command=login_item_command, on_menu_bar_changed=menu_bar_changed
    )
    menu_bar = MenuBarItem(window)
    menu_bar_holder.append(menu_bar)
    menu_bar.set_visible(controller.preferences.show_in_menu_bar)

    dock_menu = QMenu()
    dock_menu.addAction(window.sync_action)
    dock_menu.addAction(window.resume_action)
    open_calendar: QAction = window.calendar_action
    dock_menu.addAction(open_calendar)
    dock_menu.setAsDockMenu()
    return Shell(controller, window, menu_bar, dock_menu)


def run_app(paths: AppPaths, *, start_hidden: bool = False) -> int:
    mac.set_application_name(APP_NAME)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    assert isinstance(app, QApplication)  # noqa: S101 - no other kind is created here.
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setWindowIcon(icons.app_icon())
    app.setQuitOnLastWindowClosed(False)

    collector = MainThreadCollector(app)
    collector.start()

    instance = SingleInstance(paths.app_lock)
    if not instance.acquired:
        if instance.notify_existing():
            return 0
        print(  # noqa: T201 - there is no window to report this in.
            "eventsync appears to be open already, but isn't responding.", file=sys.stderr
        )
        return 1

    console = Console(paths)
    console.configure_app_logging()
    shell = build_shell(console)
    instance.on_activated = shell.window.present
    instance.listen(app)
    app_events = AppEvents(shell.window)
    app.installEventFilter(app_events)
    sys.excepthook = UnexpectedErrors(shell.window)
    shell.window.visibility_changed.connect(mac.set_dock_visible)

    if not start_hidden or not shell.controller.preferences.show_in_menu_bar:
        shell.window.present()
        setup = console.setup_state()
        if not setup.complete and not shell.controller.preferences.assistant_finished:
            shell.window.open_assistant()
    else:
        mac.set_dock_visible(False)
        shell.controller.set_foreground(False)
    try:
        return app.exec()
    finally:
        instance.release()
