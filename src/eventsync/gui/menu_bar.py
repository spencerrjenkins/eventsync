"""The menu bar item: status at a glance, and the common commands, in a plain menu."""

from __future__ import annotations

from datetime import datetime
from functools import partial

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from eventsync.control.status import Level, Overview, pause_choices
from eventsync.gui import icons
from eventsync.gui.main_window import MainWindow

_SYMBOLS = {
    Level.OK: "calendar",
    Level.SYNCING: "arrow.triangle.2.circlepath",
    Level.PAUSED: "pause.circle",
    Level.WARNING: "exclamationmark.triangle",
    Level.ATTENTION: "exclamationmark.triangle",
    Level.OFF: "calendar",
    Level.SETUP: "calendar",
}


class MenuBarItem:
    def __init__(self, window: MainWindow) -> None:
        self._window = window
        self._controller = window.controller
        self.tray = QSystemTrayIcon(window)
        self.menu = QMenu()
        self.status_action = QAction("", self.menu)
        self.status_action.setEnabled(False)
        self.detail_action = QAction("", self.menu)
        self.detail_action.setEnabled(False)
        self.menu.addAction(self.status_action)
        self.menu.addAction(self.detail_action)
        self.menu.addSeparator()
        self.menu.addAction(window.sync_action)
        self.pause_menu = QMenu("Pause")
        self.pause_menu.aboutToShow.connect(self._fill_pause)
        self.menu.addMenu(self.pause_menu)
        self.menu.addAction(window.resume_action)
        self.menu.addSeparator()
        self.menu.addAction(window.open_action)
        self.menu.addAction(window.calendar_action)
        self.settings_action = QAction("Settings…", self.menu)
        self.settings_action.triggered.connect(lambda _c=False: window.settings_window.present())
        self.menu.addAction(self.settings_action)
        self.menu.addSeparator()
        self.quit_action = QAction("Quit eventsync", self.menu)
        self.quit_action.setToolTip("Background sync keeps running after you quit.")
        self.quit_action.triggered.connect(lambda _c=False: window.quit_app())
        self.menu.addAction(self.quit_action)
        self.tray.setContextMenu(self.menu)
        self._level: Level | None = None
        self._controller.overview_changed.connect(self.show_overview)
        self.show_overview(self._controller.overview)

    def set_visible(self, visible: bool) -> None:
        self.tray.setVisible(visible)

    def _fill_pause(self) -> None:
        self.pause_menu.clear()
        for text, until in pause_choices(self._controller.console.clock.now()):
            action = self.pause_menu.addAction(text)
            action.triggered.connect(partial(self._pause, until))

    def _pause(self, until: datetime | None, _checked: bool = False) -> None:
        self._controller.pause(until)

    def show_overview(self, overview: Overview) -> None:
        self.status_action.setText(overview.headline)
        self.detail_action.setText(overview.detail)
        self.detail_action.setVisible(bool(overview.detail))
        self.pause_menu.menuAction().setVisible(not overview.paused)
        self.tray.setToolTip(f"eventsync: {overview.headline}")
        if overview.level is not self._level:
            self._level = overview.level
            self.tray.setIcon(icons.menu_bar_icon(_SYMBOLS[overview.level]))
