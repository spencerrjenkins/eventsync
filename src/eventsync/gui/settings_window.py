"""The Settings window (Command-Comma): a few options that aren't about any one site."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QMainWindow,
    QStackedWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from eventsync.control.console import GOOGLE_PERMISSIONS_URL
from eventsync.control.settings import LoadedConfig
from eventsync.domain.errors import ConfigError
from eventsync.gui import icons, theme
from eventsync.gui.controller import AppController
from eventsync.gui.widgets import (
    Group,
    Row,
    button,
    confirm,
    label,
    open_url,
    reveal,
    show_error,
)

_WIDTH = 560


class SettingsWindow(QMainWindow):
    def __init__(
        self,
        controller: AppController,
        *,
        on_toggle_agent: Callable[[bool], bool],
        on_reconnect: Callable[[], None],
        on_menu_bar_changed: Callable[[bool], None],
        on_login_item_changed: Callable[[bool], None],
    ) -> None:
        super().__init__()
        self._controller = controller
        self._on_toggle_agent = on_toggle_agent
        self._on_login_item_changed = on_login_item_changed
        self._loading = False
        # Settings windows can't be minimized or zoomed.
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.CustomizeWindowHint
        )
        self.setFixedWidth(_WIDTH)
        self.setUnifiedTitleAndToolBarOnMac(True)

        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        toolbar = QToolBar("Settings")
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.addToolBar(toolbar)
        self._panes = QActionGroup(self)
        self.pane_actions: dict[str, QAction] = {}

        # General.
        self.agent_box = QCheckBox("Keep syncing in the background")
        self.agent_box.setAccessibleName("Keep syncing in the background")
        self.agent_note = label(
            "Runs even when this app is closed, and starts when you log in.", "Secondary"
        )
        self.menu_bar_box = QCheckBox("Show eventsync in the menu bar")
        self.login_box = QCheckBox("Open eventsync at login")
        self.login_box.setToolTip("Puts the menu bar item back after a restart.")
        self.notify_box = QCheckBox("Notify me if syncing starts failing")
        general = self._pane(
            self.agent_box,
            self.agent_note,
            self.menu_bar_box,
            self.login_box,
            self.notify_box,
        )
        self.agent_box.toggled.connect(self._agent_toggled)
        self.menu_bar_box.toggled.connect(
            lambda on: None if self._loading else on_menu_bar_changed(on)
        )
        self.login_box.toggled.connect(self._login_toggled)
        self.notify_box.toggled.connect(self._notify_toggled)
        self._add_pane("General", "gearshape", general, toolbar)

        # Google.
        self.reconnect_button = button("Connect…", on_reconnect)
        self.disconnect_button = button("Disconnect…", self.disconnect_google)
        self.connection_row = Row(
            "Google account", "", [self.reconnect_button, self.disconnect_button]
        )
        self.choose_button = button("Replace…", self.choose_credentials)
        self.secrets_row = Row("Credentials file", "", [self.choose_button])
        permissions = button("Open", lambda: open_url(GOOGLE_PERMISSIONS_URL))
        permissions.setAccessibleName("Open Google account permissions")
        permissions_row = Row(
            "Google account permissions",
            "To revoke access entirely, remove eventsync on Google's page.",
            [permissions],
        )
        google_group = Group()
        for row in (self.connection_row, self.secrets_row, permissions_row):
            google_group.add(row)
        self._add_pane("Google", "person.crop.circle", self._pane(google_group), toolbar)

        # Advanced.
        form_widget = QWidget()
        form = QFormLayout(form_widget)
        form.setContentsMargins(0, 0, 0, 0)
        self.log_level = QComboBox()
        self.log_level.setAccessibleName("Log detail")
        for text, value in (
            ("Normal", "INFO"),
            ("Detailed, for troubleshooting", "DEBUG"),
            ("Warnings only", "WARNING"),
            ("Errors only", "ERROR"),
        ):
            self.log_level.addItem(text, value)
        form.addRow("Log detail:", self.log_level)
        self.write_rate = QDoubleSpinBox()
        self.write_rate.setAccessibleName("Writes per second")
        self.write_rate.setRange(0.1, 10.0)
        self.write_rate.setSingleStep(0.5)
        self.write_rate.setDecimals(1)
        self.write_rate.setSuffix(" per second")
        form.addRow("Google Calendar writes:", self.write_rate)
        rate_note = label(
            "The default of 2 stays well inside Google's limits. Lower it only if Google "
            "reports rate limits.",
            "Secondary",
        )
        files_group = Group()
        show_config = button(
            "Show", lambda: reveal(str(controller.console.paths.config_file.parent))
        )
        show_config.setAccessibleName("Show settings file")
        show_data = button("Show", lambda: reveal(str(controller.console.paths.state_db.parent)))
        show_data.setAccessibleName("Show data folder")
        files_group.add(
            Row("Settings file", str(controller.console.paths.config_file), [show_config])
        )
        files_group.add(
            Row("Data folder", str(controller.console.paths.state_db.parent), [show_data])
        )
        self.log_level.currentIndexChanged.connect(self._log_level_changed)
        # Saved on each completed change, so nothing is lost if the window simply closes.
        self.write_rate.setKeyboardTracking(False)
        self.write_rate.valueChanged.connect(lambda _value: self._write_rate_changed())
        self._add_pane(
            "Advanced",
            "slider.horizontal.3",
            self._pane(form_widget, rate_note, files_group),
            toolbar,
        )

        self.error = label("", "Error")
        self.pane_actions["General"].setChecked(True)
        self.setWindowTitle("General")
        self.reload()
        self.setStyleSheet(theme.style_sheet())

    def _pane(self, *widgets: QWidget) -> QWidget:
        pane = QWidget()
        pane.setObjectName("Page")
        pane.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(12)
        for widget in widgets:
            layout.addWidget(widget)
        layout.addStretch(1)
        return pane

    def _add_pane(self, name: str, symbol_name: str, pane: QWidget, toolbar: QToolBar) -> None:
        action = QAction(icons.symbol(symbol_name), name, self)
        action.setCheckable(True)
        self._panes.addAction(action)
        toolbar.addAction(action)
        self.stack.addWidget(pane)
        self.pane_actions[name] = action

        def select(_checked: bool = False, index: int = self.stack.count() - 1) -> None:
            self.stack.setCurrentIndex(index)
            self.setWindowTitle(name)

        action.triggered.connect(select)

    def show_pane(self, name: str) -> None:
        self.pane_actions[name].trigger()

    def present(self) -> None:
        self.reload()
        self.resize(_WIDTH, 460)
        self.show()
        self.raise_()
        self.activateWindow()

    def reload(self) -> None:
        console = self._controller.console
        self._loading = True
        try:
            self.agent_box.setChecked(console.launchd.is_installed)
            self.menu_bar_box.setChecked(self._controller.preferences.show_in_menu_bar)
            self.login_box.setChecked(console.open_at_login())
            try:
                loaded = console.load_settings()
            except ConfigError:
                loaded = None
            self._show_config(loaded)
            self._show_google()
        finally:
            self._loading = False

    def _show_config(self, loaded: LoadedConfig | None) -> None:
        available = loaded is not None
        for widget in (self.notify_box, self.log_level, self.write_rate):
            widget.setEnabled(available)
        if loaded is None:
            return
        self.notify_box.setChecked(loaded.config.notifications.on_failure)
        self.log_level.setCurrentIndex(self.log_level.findData(loaded.config.logging.level))
        self.write_rate.setValue(loaded.config.google.writes_per_second)

    def _show_google(self) -> None:
        console = self._controller.console
        path = console.client_secrets_path()
        problem = console.credentials_problem()
        self.secrets_row.set_detail(problem or str(path))
        connected = console.has_google_token()
        self.connection_row.set_detail("Connected" if connected else "Not connected")
        self.reconnect_button.setText("Reconnect…" if connected else "Connect…")
        self.reconnect_button.setEnabled(problem is None)
        self.disconnect_button.setEnabled(connected)

    # Changes take effect at once, as is usual for a Settings window.

    def _agent_toggled(self, on: bool) -> None:
        if not self._loading:
            self._on_toggle_agent(on)
            self.reload()

    def _login_toggled(self, on: bool) -> None:
        if not self._loading:
            self._on_login_item_changed(on)

    def _notify_toggled(self, on: bool) -> None:
        if not self._loading:
            self._apply(lambda: self._controller.console.settings.set_notifications(on_failure=on))

    def _log_level_changed(self) -> None:
        if not self._loading:
            level = str(self.log_level.currentData())
            self._apply(lambda: self._controller.console.settings.set_log_level(level))

    def _write_rate_changed(self) -> None:
        if not self._loading:
            rate = round(self.write_rate.value(), 1)
            self._apply(lambda: self._controller.console.settings.set_write_rate(rate))

    def _apply(self, change: Callable[[], LoadedConfig]) -> None:
        try:
            change()
        except (ConfigError, OSError) as exc:
            show_error(self, "That couldn't be saved", str(exc))
            self.reload()
            return
        self._controller.settings_changed.emit()

    def disconnect_google(self) -> None:
        if not confirm(
            self,
            "Disconnect from Google?",
            "eventsync forgets its sign-in on this Mac and stops adding events until you "
            "reconnect. Your calendar and its events aren't changed.",
            "Disconnect",
            destructive=True,
        ):
            return
        self._controller.console.disconnect_google()
        self._show_google()
        self._controller.refresh()

    def choose_credentials(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, "Choose Your Credentials File", "", "JSON files (*.json)"
        )
        if not path:
            return
        self.install_credentials(path)

    def install_credentials(self, path: str) -> None:

        try:
            self._controller.console.install_credentials(Path(path))
        except (ConfigError, OSError) as exc:
            show_error(self, "That file can't be used", str(exc))
            return
        self._show_google()


__all__ = ["SettingsWindow"]
