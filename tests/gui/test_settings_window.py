"""The Settings window. Changes apply immediately, and never to anything but this test's files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from eventsync.gui.main_window import MainWindow
from eventsync.gui.settings_window import SettingsWindow
from tests.gui.conftest import GOOD_SECRETS, Dialogs, Home, WindowFactory


@pytest.fixture
def settings(home: Home, make_window: WindowFactory) -> tuple[MainWindow, SettingsWindow]:
    home.ready()
    window = make_window()
    window.settings_window.present()
    return window, window.settings_window


class TestGeneral:
    def test_shows_the_current_state(
        self, settings: tuple[MainWindow, SettingsWindow], home: Home
    ) -> None:
        _window, pane = settings
        assert pane.agent_box.isChecked() is False
        assert pane.login_box.isChecked() is False
        assert pane.notify_box.isChecked() is True

    def test_background_sync_toggle_installs_the_agent(
        self, settings: tuple[MainWindow, SettingsWindow], home: Home
    ) -> None:
        _window, pane = settings
        pane.agent_box.setChecked(True)
        assert home.console.launchd.is_installed
        assert pane.agent_box.isChecked()
        pane.agent_box.setChecked(False)
        assert not home.console.launchd.is_installed

    def test_a_failure_puts_the_checkbox_back(
        self, settings: tuple[MainWindow, SettingsWindow], home: Home, dialogs: Dialogs
    ) -> None:
        _window, pane = settings
        home.launchctl.fail_bootstrap = True
        pane.agent_box.setChecked(True)
        assert dialogs.errors
        assert not pane.agent_box.isChecked()

    def test_notifications_are_written_to_the_file(
        self, settings: tuple[MainWindow, SettingsWindow], home: Home
    ) -> None:
        _window, pane = settings
        pane.notify_box.setChecked(False)
        assert home.console.load_settings().config.notifications.on_failure is False
        assert "# eventsync configuration." in home.paths.config_file.read_text()

    def test_menu_bar_preference_is_remembered_and_applied(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.ready()
        window = make_window()
        seen: list[bool] = []
        window._on_menu_bar_changed = seen.append
        window.settings_window.present()
        window.settings_window.menu_bar_box.setChecked(False)
        assert seen == [False]
        assert window.controller.preferences.show_in_menu_bar is False
        assert home.preferences().show_in_menu_bar is False

    def test_opening_at_login_uses_a_login_item(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.ready()
        window = make_window()
        window._login_item_command = lambda: ["/usr/bin/true"]
        window.settings_window.present()
        window.settings_window.login_box.setChecked(True)
        assert home.console.open_at_login()
        window.settings_window.login_box.setChecked(False)
        assert not home.console.open_at_login()

    def test_reload_itself_changes_nothing(
        self, settings: tuple[MainWindow, SettingsWindow], home: Home
    ) -> None:
        """Loading values into checkboxes must not be mistaken for the person changing them."""
        _window, pane = settings
        before = home.paths.config_file.read_text()
        pane.reload()
        assert home.paths.config_file.read_text() == before
        assert not home.launchctl.commands


class TestGoogle:
    def test_disconnect_needs_confirmation_and_keeps_the_calendar(
        self, settings: tuple[MainWindow, SettingsWindow], home: Home, dialogs: Dialogs
    ) -> None:
        _window, pane = settings
        pane.show_pane("Google")
        dialogs.answer = False
        pane.disconnect_button.click()
        assert home.paths.token_file.exists()
        dialogs.answer = True
        pane.disconnect_button.click()
        assert not home.paths.token_file.exists()
        assert not pane.disconnect_button.isEnabled()
        assert pane.reconnect_button.text() == "Connect…"
        assert home.google.requests == []

    def test_connect_is_unavailable_without_credentials(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        window = make_window()
        window.settings_window.present()
        assert not window.settings_window.reconnect_button.isEnabled()

    def test_reconnecting_signs_in_again(
        self, settings: tuple[MainWindow, SettingsWindow], home: Home, qtbot: QtBot
    ) -> None:
        _window, pane = settings
        pane.reconnect_button.click()
        qtbot.waitUntil(lambda: bool(home.sign_ins), timeout=5000)

    def test_replacing_credentials(
        self, settings: tuple[MainWindow, SettingsWindow], tmp_path: Path, home: Home
    ) -> None:
        _window, pane = settings
        download = tmp_path / "download.json"
        new = {"installed": {"client_id": "new", "client_secret": "s"}}
        download.write_text(json.dumps(new))
        pane.install_credentials(str(download))
        assert json.loads(home.console.client_secrets_path().read_text()) == new

    def test_a_wrong_file_is_refused_and_nothing_changes(
        self, settings: tuple[MainWindow, SettingsWindow], tmp_path: Path, home: Home,
        dialogs: Dialogs,
    ) -> None:  # fmt: skip
        _window, pane = settings
        wrong = tmp_path / "wrong.json"
        wrong.write_text("{}")
        pane.install_credentials(str(wrong))
        assert dialogs.errors[0][0] == "That file can't be used"
        assert home.console.client_secrets_path().read_text() == GOOD_SECRETS


class TestAdvanced:
    def test_log_level(self, settings: tuple[MainWindow, SettingsWindow], home: Home) -> None:
        _window, pane = settings
        pane.show_pane("Advanced")
        pane.log_level.setCurrentIndex(pane.log_level.findData("DEBUG"))
        assert home.console.load_settings().config.logging.level == "DEBUG"

    def test_write_rate(self, settings: tuple[MainWindow, SettingsWindow], home: Home) -> None:
        _window, pane = settings
        pane.write_rate.setValue(1.5)
        assert home.console.load_settings().config.google.writes_per_second == 1.5

    def test_broken_settings_disable_only_what_depends_on_them(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure("[[broken")
        window = make_window()
        pane = window.settings_window
        pane.present()
        assert not pane.log_level.isEnabled()
        assert not pane.notify_box.isEnabled()
        assert pane.menu_bar_box.isEnabled()

    def test_a_config_broken_while_open_is_reported_and_kept(
        self, settings: tuple[MainWindow, SettingsWindow], home: Home, dialogs: Dialogs
    ) -> None:
        _window, pane = settings
        home.paths.config_file.write_text("[[broken")
        pane.write_rate.setValue(1.0)
        assert dialogs.errors[0][0] == "That couldn't be saved"
        assert home.paths.config_file.read_text() == "[[broken"
