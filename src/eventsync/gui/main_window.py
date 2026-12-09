"""The main window, its menus, and how problems get fixed."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import datetime
from functools import partial

from PySide6.QtCore import QByteArray, QEvent, Qt, Signal
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from eventsync import __version__
from eventsync.control import diagnostics
from eventsync.control.console import GOOGLE_CALENDAR_URL, CancelledError
from eventsync.control.problems import FixAction, Problem
from eventsync.control.settings import ConfigConflictError
from eventsync.control.status import pause_choices
from eventsync.domain.errors import ConfigError
from eventsync.gui import icons, theme
from eventsync.gui.assistant import SetupAssistant
from eventsync.gui.controller import (
    AppController,
    approval_text,
    needs_approval,
)
from eventsync.gui.pages.activity import ActivityPage
from eventsync.gui.pages.events import REFUSED, EventsPage
from eventsync.gui.pages.health import HealthPage
from eventsync.gui.pages.overview import OverviewPage
from eventsync.gui.pages.run import RunPage
from eventsync.gui.pages.sites import SitesPage
from eventsync.gui.settings_window import SettingsWindow
from eventsync.gui.tasks import Task
from eventsync.gui.widgets import Page, confirm, open_url, reveal, show_error
from eventsync.sync.planner import Plan

_PAGES = (
    ("Overview", "gauge.with.needle"),
    ("Run", "arrow.triangle.2.circlepath"),
    ("Events", "calendar"),
    ("Sites", "globe"),
    ("Activity", "clock.arrow.circlepath"),
    ("Health Check", "stethoscope"),
)
_DOCS_URL = "https://support.google.com/cloud/answer/15544987"
_MIN_WIDTH = 880
_MIN_HEIGHT = 560
_EXIT_WAIT_SECONDS = 1.0


class MainWindow(QMainWindow):
    closed_to_background = Signal()
    visibility_changed = Signal(bool)

    def __init__(
        self,
        controller: AppController,
        *,
        login_item_command: Callable[[], list[str]] = list,
        on_menu_bar_changed: Callable[[bool], None] = lambda _on: None,
    ) -> None:
        super().__init__()
        self.controller = controller
        self.console = controller.console
        self._login_item_command = login_item_command
        self._on_menu_bar_changed = on_menu_bar_changed
        self._assistant: SetupAssistant | None = None
        self._connect_task: Task | None = None
        self.sign_in_dialog: QProgressDialog | None = None
        self._really_quit = False
        self.setWindowTitle("eventsync")
        self.setMinimumSize(_MIN_WIDTH, _MIN_HEIGHT)
        self.resize(1000, 680)
        self.setWindowIcon(icons.app_icon())
        self.setUnifiedTitleAndToolBarOnMac(False)
        controller.approver = self._approve_plan

        root = QWidget()
        root.setObjectName("Page")
        root.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setCentralWidget(root)

        sidebar_panel = QWidget()
        sidebar_panel.setObjectName("SidebarPanel")
        sidebar_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        sidebar_panel.setFixedWidth(190)
        sidebar_layout = QVBoxLayout(sidebar_panel)
        sidebar_layout.setContentsMargins(0, 8, 0, 0)
        self.sidebar = QListWidget()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setAccessibleName("Pages")
        self.sidebar.setIconSize(icons.symbol("calendar").actualSize(self.sidebar.iconSize()))
        sidebar_layout.addWidget(self.sidebar)
        layout.addWidget(sidebar_panel)

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)

        self.overview_page = OverviewPage(
            controller,
            on_fix=self.fix_problem,
            on_sync=self.sync_now,
            on_stop=controller.stop_run,
            on_toggle_agent=self.set_agent,
            on_resume=controller.resume,
            on_show_site=self.show_site,
        )
        self.run_page = RunPage(controller)
        self.events_page = EventsPage(controller)
        self.sites_page = SitesPage(controller, parent_window=self)
        self.activity_page = ActivityPage(controller)
        self.health_page = HealthPage(controller, on_fix=self.fix_check)
        self.pages: list[Page] = [
            self.overview_page,
            self.run_page,
            self.events_page,
            self.sites_page,
            self.activity_page,
            self.health_page,
        ]
        for page, (name, symbol_name) in zip(self.pages, _PAGES, strict=True):
            self.stack.addWidget(page)
            self.sidebar.addItem(QListWidgetItem(icons.symbol(symbol_name), name))
        self.sidebar.setCurrentRow(0)
        self.sidebar.currentRowChanged.connect(self._page_selected)
        self._current_page = 0

        self.settings_window = SettingsWindow(
            controller,
            on_toggle_agent=self.set_agent,
            on_reconnect=self.reconnect_google,
            on_menu_bar_changed=self._menu_bar_changed,
            on_login_item_changed=self._login_item_changed,
        )
        self._build_actions()
        self._build_menus()
        controller.overview_changed.connect(self._update_actions)
        controller.run_changed.connect(lambda _state: self._update_actions())
        controller.run_finished.connect(lambda _result: self._update_actions())
        self._update_actions()
        self.apply_theme()
        self._restore_geometry()

    # Structure.

    def _build_actions(self) -> None:
        self.sync_action = QAction("Sync Now", self)
        self.sync_action.setShortcut(QKeySequence("Ctrl+R"))
        self.sync_action.triggered.connect(lambda _c=False: self.sync_now())
        self.preview_action = QAction("Preview", self)
        self.preview_action.setShortcut(QKeySequence("Ctrl+Shift+R"))
        self.preview_action.triggered.connect(lambda _c=False: self.preview())
        self.stop_action = QAction("Stop", self)
        self.stop_action.setShortcut(QKeySequence("Ctrl+."))
        self.stop_action.triggered.connect(lambda _c=False: self.controller.stop_run())
        self.resume_action = QAction("Resume", self)
        self.resume_action.triggered.connect(lambda _c=False: self.controller.resume())
        self.pause_menu = QMenu("Pause", self)
        self.pause_menu.aboutToShow.connect(self._fill_pause_menu)
        self.settings_action = QAction("Settings…", self)
        self.settings_action.setMenuRole(QAction.MenuRole.PreferencesRole)
        self.settings_action.setShortcut(QKeySequence.StandardKey.Preferences)
        self.settings_action.triggered.connect(lambda _c=False: self.settings_window.present())
        self.about_action = QAction("About eventsync", self)
        self.about_action.setMenuRole(QAction.MenuRole.AboutRole)
        self.about_action.triggered.connect(lambda _c=False: self.show_about())
        self.quit_action = QAction("Quit eventsync", self)
        self.quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        self.quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        self.quit_action.triggered.connect(lambda _c=False: self.quit_app())
        self.assistant_action = QAction("Setup Assistant…", self)
        self.assistant_action.triggered.connect(lambda _c=False: self.open_assistant())
        self.add_site_action = QAction("Add Site…", self)
        self.add_site_action.setShortcut(QKeySequence.StandardKey.New)
        self.add_site_action.triggered.connect(lambda _c=False: self._add_site())
        self.calendar_action = QAction("Open Google Calendar", self)
        self.calendar_action.triggered.connect(lambda _c=False: open_url(GOOGLE_CALENDAR_URL))
        self.open_action = QAction("Open eventsync", self)
        self.open_action.triggered.connect(lambda _c=False: self.present())

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("File")
        file_menu.addAction(self.add_site_action)
        file_menu.addSeparator()
        close = file_menu.addAction("Close Window")
        close.setShortcut(QKeySequence.StandardKey.Close)
        close.triggered.connect(lambda _c=False: self.close())
        file_menu.addSeparator()
        file_menu.addAction(self.settings_action)
        file_menu.addAction(self.quit_action)
        file_menu.addAction(self.about_action)

        edit_menu = bar.addMenu("Edit")
        for text, key in (
            ("Cut", QKeySequence.StandardKey.Cut),
            ("Copy", QKeySequence.StandardKey.Copy),
            ("Paste", QKeySequence.StandardKey.Paste),
            ("Select All", QKeySequence.StandardKey.SelectAll),
        ):
            action = edit_menu.addAction(text)
            action.setShortcut(key)
            action.triggered.connect(partial(self._edit_command, text))

        sync_menu = bar.addMenu("Sync")
        sync_menu.addAction(self.sync_action)
        sync_menu.addAction(self.preview_action)
        sync_menu.addAction(self.stop_action)
        sync_menu.addSeparator()
        sync_menu.addMenu(self.pause_menu)
        sync_menu.addAction(self.resume_action)
        sync_menu.addSeparator()
        sync_menu.addAction(self.calendar_action)

        view_menu = bar.addMenu("View")
        for index, (name, _symbol) in enumerate(_PAGES):
            action = view_menu.addAction(name)
            action.setShortcut(QKeySequence(f"Ctrl+{index + 1}"))
            action.triggered.connect(partial(self._go_to_row, index))

        window_menu = bar.addMenu("Window")
        minimize = window_menu.addAction("Minimize")
        minimize.setShortcut(QKeySequence("Ctrl+M"))
        minimize.triggered.connect(lambda _c=False: self.showMinimized())

        help_menu = bar.addMenu("Help")
        help_menu.addAction(self.assistant_action)
        health = help_menu.addAction("Run Health Check")
        health.triggered.connect(lambda _c=False: self._run_health_check())
        logs = help_menu.addAction("Show Log Folder")
        logs.triggered.connect(lambda _c=False: reveal(str(self.console.paths.log_file.parent)))
        guide = help_menu.addAction("Google Setup Guide")
        guide.triggered.connect(lambda _c=False: open_url(_DOCS_URL))

    def _edit_command(self, name: str, _checked: bool = False) -> None:
        widget = QApplication.focusWidget()
        method = {"Cut": "cut", "Copy": "copy", "Paste": "paste", "Select All": "selectAll"}[name]
        target = getattr(widget, method, None)
        if callable(target):
            target()

    def _fill_pause_menu(self) -> None:
        self.pause_menu.clear()
        for text, until in pause_choices(self.console.clock.now()):
            action = self.pause_menu.addAction(text)
            action.triggered.connect(partial(self._pause, until))

    def _pause(self, until: datetime | None, _checked: bool = False) -> None:
        self.controller.pause(until)

    def _update_actions(self) -> None:
        overview = self.controller.overview
        running = self.controller.is_running or overview.active is not None
        has_sites = any(card.enabled for card in overview.sources)
        self.sync_action.setEnabled(has_sites and not running)
        self.preview_action.setEnabled(has_sites and not running)
        self.stop_action.setEnabled(running)
        self.resume_action.setVisible(overview.paused)
        self.pause_menu.menuAction().setVisible(not overview.paused)

    def apply_theme(self) -> None:
        sheet = theme.style_sheet()
        self.setStyleSheet(sheet)
        self.settings_window.setStyleSheet(sheet)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        if event.type() == QEvent.Type.ApplicationPaletteChange:
            self.apply_theme()
        super().changeEvent(event)

    # Navigation.

    def _go_to_row(self, index: int, _checked: bool = False) -> None:
        self.sidebar.setCurrentRow(index)

    def _page_selected(self, index: int) -> None:
        if index == self._current_page:
            return
        leaving_sites = self.pages[self._current_page] is self.sites_page
        if leaving_sites and not self.sites_page.confirm_leave():
            self.sidebar.blockSignals(True)
            self.sidebar.setCurrentRow(self._current_page)
            self.sidebar.blockSignals(False)
            return
        self._current_page = index
        self.stack.setCurrentIndex(index)
        self.pages[index].on_shown()

    def show_page(self, page: Page) -> None:
        self.sidebar.setCurrentRow(self.pages.index(page))

    def show_site(self, source_id: str) -> None:
        self.show_page(self.sites_page)
        if self.pages[self._current_page] is self.sites_page:
            self.sites_page.select_site(source_id)

    def present(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self.visibility_changed.emit(True)
        self.controller.set_foreground(True)

    # Commands.

    def sync_now(self) -> None:
        self.show_page(self.run_page)
        if self.pages[self._current_page] is self.run_page:
            self.run_page.sync()

    def preview(self) -> None:
        self.show_page(self.run_page)
        if self.pages[self._current_page] is self.run_page:
            self.run_page.preview()

    def _add_site(self) -> None:
        self.show_page(self.sites_page)
        if self.pages[self._current_page] is self.sites_page:
            self.sites_page.add_site()

    def _run_health_check(self) -> None:
        self.show_page(self.health_page)
        self.health_page.run_check()

    def _approve_plan(self, source_id: str, plan: Plan) -> bool:
        """Ask first if a run would make a lot of changes. Called while the run waits."""
        if not needs_approval(plan):
            return True
        self.present()  # It may have been started from the menu bar, with no window showing.
        rate = 2.0
        with contextlib.suppress(ConfigError):
            rate = self.console.load_settings().config.google.writes_per_second
        title, text = approval_text(plan, rate)
        return confirm(self, title, text, "Add to Calendar")

    def set_agent(self, on: bool) -> bool:
        """Turn background sync on or off. True if it worked."""
        try:
            if on:
                self.console.start_agent()
            else:
                self.console.stop_agent()
        except (ConfigError, RuntimeError, OSError) as exc:
            show_error(self, "Background sync couldn't be changed", str(exc))
            self.controller.refresh()
            return False
        self.controller.refresh()
        return True

    def reconnect_google(self) -> None:
        if self._connect_task is not None:
            return

        def work(task: Task) -> None:
            self.console.connect_google(should_stop=task.should_stop)

        def failed(error: Exception) -> None:
            if not isinstance(error, CancelledError):
                show_error(self, "Sign-in didn't finish", str(error))

        def finished() -> None:
            task, self._connect_task = self._connect_task, None
            if task is not None:
                task.deleteLater()
            waiting.close()
            waiting.deleteLater()
            self.sign_in_dialog = None
            self.settings_window.reload()
            self.controller.refresh()

        self._connect_task = Task(work, on_error=failed, on_finished=finished, parent=self)
        # Without this, abandoning the browser tab would look like nothing at all for minutes.
        waiting = QProgressDialog(
            "Approve the request in your browser…", "Cancel Sign-In", 0, 0, self
        )
        waiting.setWindowTitle("Sign In with Google")
        waiting.setWindowModality(Qt.WindowModality.WindowModal)
        waiting.setMinimumDuration(0)
        waiting.setAutoClose(False)
        waiting.setAutoReset(False)
        waiting.canceled.connect(self._connect_task.stop)
        self.sign_in_dialog = waiting
        self.present()
        waiting.show()
        self._connect_task.start()

    def open_assistant(self) -> None:
        if self._assistant is not None:
            self._assistant.raise_()
            self._assistant.activateWindow()
            return
        self.present()
        self._assistant = SetupAssistant(
            self.controller, on_start_agent=lambda: self.set_agent(True), parent=self
        )
        self._assistant.setWindowModality(Qt.WindowModality.WindowModal)

        def finished(_result: int) -> None:
            assistant, self._assistant = self._assistant, None
            if assistant is not None:
                assistant.deleteLater()
            self.sites_page.settings_saved_elsewhere()
            self.settings_window.reload()
            self.controller.refresh()

        self._assistant.finished.connect(finished)
        self._assistant.open()

    def show_about(self) -> None:
        QMessageBox.about(
            self,
            "About eventsync",
            f"eventsync {__version__}\n\nKeeps event listings from websites on your Google "
            "Calendar.",
        )

    def _menu_bar_changed(self, on: bool) -> None:
        self.controller.update_preferences(show_in_menu_bar=on)
        self._on_menu_bar_changed(on)

    def _login_item_changed(self, on: bool) -> None:
        try:
            self.console.set_open_at_login(on, self._login_item_command() if on else None)
        except OSError as exc:
            show_error(self.settings_window, "That couldn't be changed", str(exc))

    # Fixing problems.

    def fix_problem(self, problem: Problem) -> None:
        self._fix(problem.action, problem.source_id, problem.url)

    def fix_check(self, check: diagnostics.Check) -> None:
        self._fix(check.fix, check.source_id, check.url)

    def _fix(self, action: FixAction, source_id: str | None, url: str | None) -> None:
        match action:
            case FixAction.OPEN_ASSISTANT:
                self.open_assistant()
            case FixAction.RECONNECT_GOOGLE:
                self.reconnect_google()
            case FixAction.OPEN_URL if url:
                open_url(url)
            case FixAction.OPEN_CONFIG:
                reveal(str(self.console.paths.config_file.parent))
            case FixAction.START_OVER if source_id:
                self.sites_page.start_over(source_id)
            case FixAction.START_AGENT:
                self.set_agent(True)
            case FixAction.SHOW_REFUSED:
                self.show_page(self.events_page)
                self.events_page.show_state(REFUSED, source_id)
            case FixAction.RESTORE_CONFIG:
                self._restore_config()
            case _:
                pass

    def _restore_config(self) -> None:
        if not confirm(
            self,
            "Go back to the earlier settings?",
            "This replaces the settings file with the version from before the last save made "
            "by this app. The current file is kept beside it, as config.toml.replaced.",
            "Restore",
        ):
            return
        try:
            self.console.settings.restore_backup()
        except (ConfigError, ConfigConflictError, OSError) as exc:
            show_error(self, "That didn't work", str(exc))
        self.sites_page.reload()
        self.controller.refresh()

    # Closing.

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self._really_quit:
            event.accept()
            return
        # Either way the window goes through ``quit_app`` or stays open: all questions are
        # asked once, there, or here, and never on the way out.
        event.ignore()
        if not self.controller.preferences.show_in_menu_bar:
            self.quit_app()
            return
        if not self.sites_page.confirm_leave():
            return
        self._save_geometry()
        # The menu bar item stays, so the app keeps running with no window.
        self.hide()
        self.visibility_changed.emit(False)
        self.controller.set_foreground(False)
        self.closed_to_background.emit()

    def prepare_to_exit(self) -> None:
        """The system is ending the app, by Dock Quit or logging out, so nothing may delay it.

        If a window refused to close, macOS would cancel the logout. Unsaved site changes are
        lost, as they would be with any app that the system ends.
        """
        if self._really_quit:
            return
        self._save_geometry()
        self._really_quit = True
        self.controller.shutdown(wait_seconds=_EXIT_WAIT_SECONDS)

    def quit_app(self) -> None:
        """Quit the app. Background sync, being a separate program, carries on."""
        if self.controller.is_running and not confirm(
            self,
            "A sync is running",
            "Quitting stops it safely after the current event. What was added stays, and the "
            "next sync adds the rest.",
            "Quit",
        ):
            return
        if not self.sites_page.confirm_leave():
            return
        self._save_geometry()
        self._really_quit = True
        self.controller.shutdown()
        self.settings_window.close()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _save_geometry(self) -> None:
        self.controller.update_preferences(
            window_geometry=bytes(self.saveGeometry().toBase64().data()).decode("ascii")
        )

    def _restore_geometry(self) -> None:
        saved = self.controller.preferences.window_geometry
        if saved:
            self.restoreGeometry(QByteArray.fromBase64(saved.encode("ascii")))
