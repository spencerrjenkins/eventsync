"""The window as a whole: navigation, menus, shortcuts, closing and quitting."""

from __future__ import annotations

import base64
import signal
import subprocess
import sys
from typing import Any

import pytest
from PySide6.QtCore import QByteArray
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QApplication, QLineEdit
from pytestqt.qtbot import QtBot

from eventsync.control.problems import FixAction, Problem, Severity
from eventsync.control.status import Level
from eventsync.gui.main import SingleInstance, build_shell, login_item_command
from eventsync.gui.main_window import MainWindow
from eventsync.gui.menu_bar import MenuBarItem
from tests.gui.conftest import Dialogs, Home, WindowFactory


def menu_actions(window: Any) -> dict[str, list[QAction]]:
    return {
        action.text(): action.menu().actions()
        for action in window.menuBar().actions()
        if action.menu() is not None
    }


class TestStructure:
    def test_the_standard_menus_are_in_the_standard_order(self, make_window: WindowFactory) -> None:
        names = [a.text() for a in make_window().menuBar().actions()]
        assert names == ["File", "Edit", "Sync", "View", "Window", "Help"]

    def test_mac_menu_roles_put_items_in_the_application_menu(
        self, make_window: WindowFactory
    ) -> None:
        window = make_window()
        assert window.settings_action.menuRole() is QAction.MenuRole.PreferencesRole
        assert window.about_action.menuRole() is QAction.MenuRole.AboutRole
        assert window.quit_action.menuRole() is QAction.MenuRole.QuitRole

    def test_shortcuts_are_the_standard_ones_and_unique(self, make_window: WindowFactory) -> None:
        window = make_window()
        assert window.settings_action.shortcut().matches(
            QKeySequence(QKeySequence.StandardKey.Preferences)
        )
        shortcuts: list[str] = []
        for actions in menu_actions(window).values():
            shortcuts += [a.shortcut().toString() for a in actions if not a.shortcut().isEmpty()]
        assert len(shortcuts) == len(set(shortcuts)), shortcuts

    def test_every_page_is_reachable_from_the_view_menu(self, make_window: WindowFactory) -> None:
        window = make_window()
        view = menu_actions(window)["View"]
        assert [a.text() for a in view] == [
            "Overview", "Run", "Events", "Sites", "Activity", "Health Check",
        ]  # fmt: skip
        for index, action in enumerate(view):
            action.trigger()
            assert window.stack.currentIndex() == index

    def test_edit_commands_reach_the_focused_field(
        self, make_window: WindowFactory, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        window = make_window()
        field = QLineEdit("some text")
        qtbot.addWidget(field)
        monkeypatch.setattr(QApplication, "focusWidget", staticmethod(lambda: field))
        window._edit_command("Select All")
        assert field.selectedText() == "some text"

    def test_edit_commands_with_no_field_do_nothing(
        self, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(QApplication, "focusWidget", staticmethod(lambda: None))
        make_window()._edit_command("Copy")


class TestActions:
    def test_commands_needing_a_site_are_disabled_without_one(
        self, make_window: WindowFactory
    ) -> None:
        window = make_window()
        assert not window.sync_action.isEnabled()
        assert not window.preview_action.isEnabled()
        assert not window.stop_action.isEnabled()

    def test_sync_action_runs_a_sync_and_shows_it(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.ready()
        window = make_window()
        window.sync_action.trigger()
        assert window.stack.currentWidget() is window.run_page
        assert window.stop_action.isEnabled()
        qtbot.waitUntil(lambda: not window.controller.is_running, timeout=10_000)
        assert home.console.runs()
        assert window.sync_action.isEnabled()

    def test_the_sync_action_won_t_leave_unsaved_site_changes_behind(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        home.ready()
        window = make_window()
        window.show_page(window.sites_page)
        assert window.sites_page.editor is not None
        window.sites_page.editor.calendar_name.setText("Draft")
        dialogs.answer = False
        window.sync_action.trigger()
        assert window.stack.currentWidget() is window.sites_page
        assert not window.controller.is_running

    def test_pause_menu_offers_durations_and_pausing_shows_resume(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.ready()
        window = make_window()
        assert window.resume_action.isVisible() is False
        window._fill_pause_menu()
        texts = [a.text() for a in window.pause_menu.actions()]
        assert len(texts) >= 3
        window.pause_menu.actions()[0].trigger()
        assert window.controller.overview.paused
        assert window.resume_action.isVisible()
        assert window.controller.overview.level is Level.PAUSED
        window.resume_action.trigger()
        assert not window.controller.overview.paused

    def test_help_links_open_in_the_browser(
        self, make_window: WindowFactory, opened: list[str]
    ) -> None:
        window = make_window()
        window.calendar_action.trigger()
        assert opened == ["https://calendar.google.com/"] or opened[0].startswith(
            "https://calendar"
        )


class TestLargeRunApproval:
    def test_below_the_threshold_asks_nothing(
        self, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        from eventsync.sync.planner import Plan  # noqa: PLC0415

        assert make_window()._approve_plan("x", Plan(()))
        assert dialogs.confirmations == []


class TestFixes:
    @pytest.mark.parametrize(
        ("action", "expected_url"),
        [(FixAction.OPEN_URL, "https://example.com/fix")],
    )
    def test_url_fix(
        self, make_window: WindowFactory, opened: list[str], action: FixAction, expected_url: str
    ) -> None:
        window = make_window()
        window.fix_problem(Problem(Severity.ERROR, "t", "d", action, url=expected_url))
        assert opened == [expected_url]

    def test_start_agent_fix(self, home: Home, make_window: WindowFactory) -> None:
        home.ready()
        window = make_window()
        window.fix_problem(Problem(Severity.WARNING, "t", "d", FixAction.START_AGENT))
        assert home.console.launchd.is_installed

    def test_config_fix_reveals_the_folder_not_the_contents(
        self, home: Home, make_window: WindowFactory, opened: list[str]
    ) -> None:
        window = make_window()
        window.fix_problem(Problem(Severity.ERROR, "t", "d", FixAction.OPEN_CONFIG))
        assert opened[0].endswith(str(home.paths.config_file.parent))

    def test_restore_settings_after_confirmation(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        home.configure()
        original = home.paths.config_file.read_text()
        window = make_window()
        window.show_page(window.sites_page)
        assert window.sites_page.editor is not None
        window.sites_page.editor.calendar_name.setText("Renamed")
        window.sites_page.editor.save_button.click()
        assert home.paths.config_file.read_text() != original
        window._fix(FixAction.RESTORE_CONFIG, None, None)
        assert dialogs.confirmations[-1][2] == "Restore"
        assert home.paths.config_file.read_text() == original

    def test_opening_the_assistant_twice_keeps_one(self, make_window: WindowFactory) -> None:
        window = make_window()
        window.open_assistant()
        first = window._assistant
        window.open_assistant()
        assert window._assistant is first
        assert first is not None
        first.reject()
        assert window._assistant is None


class TestClosing:
    def test_with_a_menu_bar_item_closing_keeps_the_app_running(
        self, make_window: WindowFactory
    ) -> None:
        window = make_window()
        window.controller.update_preferences(show_in_menu_bar=True)
        foreground: list[bool] = []
        window.visibility_changed.connect(foreground.append)
        window.close()
        assert not window.isVisible()
        assert foreground == [False]
        assert not window._really_quit

    def test_reopening_brings_it_back(self, make_window: WindowFactory) -> None:
        window = make_window()
        window.controller.update_preferences(show_in_menu_bar=True)
        window.close()
        window.present()
        assert window.isVisible()

    def test_without_a_menu_bar_item_closing_quits(
        self, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        window = make_window()
        window.controller.update_preferences(show_in_menu_bar=False)
        quits: list[bool] = []
        monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: quits.append(True)))
        window.close()
        assert quits == [True]

    def test_unsaved_changes_are_asked_about_exactly_once_on_quit(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        """Regression: the same question used to appear up to three times."""
        home.configure()
        window = make_window()
        window.show_page(window.sites_page)
        assert window.sites_page.editor is not None
        window.sites_page.editor.calendar_name.setText("Draft")
        monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: None))
        window.quit_app()
        assert len(dialogs.confirmations) == 1

    def test_unsaved_changes_are_asked_about_exactly_once_on_closing_to_the_menu_bar(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        home.configure()
        window = make_window()
        window.controller.update_preferences(show_in_menu_bar=True)
        window.show_page(window.sites_page)
        assert window.sites_page.editor is not None
        window.sites_page.editor.calendar_name.setText("Draft")
        window.close()
        assert len(dialogs.confirmations) == 1
        assert not window.isVisible()

    def test_refusing_to_discard_keeps_the_window_open(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        home.configure()
        window = make_window()
        window.show_page(window.sites_page)
        assert window.sites_page.editor is not None
        window.sites_page.editor.calendar_name.setText("Draft")
        dialogs.answer = False
        quits: list[bool] = []
        monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: quits.append(True)))
        window.controller.update_preferences(show_in_menu_bar=False)
        window.close()
        assert window.isVisible()
        assert quits == []

    def test_quitting_during_a_sync_asks_and_can_be_declined(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs, qtbot: QtBot,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        home.ready()
        window = make_window()
        quits: list[bool] = []
        monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: quits.append(True)))
        window.controller.start_preview("berkeley")
        dialogs.answer = False
        window.quit_app()
        assert quits == []
        assert dialogs.confirmations[0][0] == "A sync is running"
        qtbot.waitUntil(lambda: not window.controller.is_running, timeout=10_000)

    def test_quitting_really_closes_rather_than_going_to_the_menu_bar(
        self, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        window = make_window()
        window.controller.update_preferences(show_in_menu_bar=True)
        monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: None))
        to_background: list[bool] = []
        window.closed_to_background.connect(lambda: to_background.append(True))
        window.quit_app()
        assert not window.isVisible()
        assert to_background == []

    def test_quitting_leaves_background_sync_alone(
        self, home: Home, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home.ready()
        window = make_window()
        window.set_agent(True)
        commands_before = len(home.launchctl.commands)
        monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: None))
        window.quit_app()
        assert home.console.launchd.is_installed
        assert len(home.launchctl.commands) == commands_before

    def test_window_position_is_remembered(
        self, home: Home, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        window = make_window()
        window.controller.update_preferences(show_in_menu_bar=True)
        window.close()
        saved = home.preferences().window_geometry
        assert saved
        restored: list[bytes] = []
        real = MainWindow.restoreGeometry

        def recording(self: MainWindow, geometry: QByteArray) -> bool:
            restored.append(bytes(geometry.data()))
            return real(self, geometry)

        monkeypatch.setattr(MainWindow, "restoreGeometry", recording)
        make_window()
        assert restored == [base64.b64decode(saved)]

    def test_a_damaged_window_position_is_ignored(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.paths.preferences_file.parent.mkdir(parents=True, exist_ok=True)
        home.paths.preferences_file.write_text('{"window_geometry": "not*base64!"}')
        assert make_window().isVisible()


class TestMenuBarItem:
    def test_shows_the_status_and_shares_the_commands(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.ready()
        window = make_window()
        item = MenuBarItem(window)
        assert item.status_action.text() == window.controller.overview.headline
        assert not item.status_action.isEnabled()
        assert window.sync_action in item.menu.actions()
        assert item.tray.toolTip().startswith("eventsync: ")

    def test_follows_status_changes(self, home: Home, make_window: WindowFactory) -> None:
        home.ready()
        window = make_window()
        item = MenuBarItem(window)
        window.controller.pause(None)
        assert item.status_action.text() == window.controller.overview.headline
        assert item.pause_menu.menuAction().isVisible() is False

    def test_pause_choices_come_from_one_place(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.ready()
        window = make_window()
        item = MenuBarItem(window)
        item._fill_pause()
        window._fill_pause_menu()
        assert [a.text() for a in item.pause_menu.actions()] == [
            a.text() for a in window.pause_menu.actions()
        ]
        item.pause_menu.actions()[0].trigger()
        assert window.controller.overview.paused

    def test_every_level_has_an_icon(self, home: Home, make_window: WindowFactory) -> None:
        from eventsync.gui.menu_bar import _SYMBOLS  # noqa: PLC0415

        assert set(_SYMBOLS) == set(Level)


class TestShell:
    def test_builds_everything_together(self, home: Home, qtbot: QtBot, dialogs: Dialogs) -> None:
        shell = build_shell(home.console)
        qtbot.addWidget(shell.window)
        assert shell.window.controller is shell.controller
        shell.window.settings_window.menu_bar_box.setChecked(False)
        assert shell.menu_bar.tray.isVisible() is False
        shell.controller.shutdown(wait_seconds=5)

    def test_login_command_prefers_the_installed_app(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from eventsync.gui import main  # noqa: PLC0415

        bundle = tmp_path / "eventsync.app"
        monkeypatch.setattr(main, "default_bundle_path", lambda: bundle)
        assert "gui" in login_item_command()
        bundle.mkdir()
        command = login_item_command()
        assert str(bundle) in command
        assert "--background" in command


class TestSingleInstance:
    def test_the_second_is_refused_and_brings_the_first_forward(
        self, tmp_path: Any, qtbot: QtBot
    ) -> None:
        from PySide6.QtCore import QObject  # noqa: PLC0415

        lock = tmp_path / "data" / "app.lock"
        activated: list[bool] = []
        first = SingleInstance(lock, on_activated=lambda: activated.append(True))
        assert first.acquired
        holder = QObject()
        first.listen(holder)
        second = SingleInstance(lock)
        assert not second.acquired
        assert second.notify_existing()
        qtbot.waitUntil(lambda: bool(activated), timeout=3000)
        first.release()
        third = SingleInstance(lock)
        assert third.acquired
        third.release()

    def test_no_response_from_a_stuck_first_instance_is_reported(self, tmp_path: Any) -> None:
        lock = tmp_path / "app.lock"
        first = SingleInstance(lock)
        second = SingleInstance(lock)
        assert not second.notify_existing()
        first.release()


def test_a_crash_does_not_stop_the_app_opening_again(tmp_path: Any) -> None:
    """A process killed outright leaves its lock file behind."""
    lock = tmp_path / "app.lock"
    script = (
        "import os, signal, sys\n"
        "from PySide6.QtCore import QCoreApplication\n"
        "from eventsync.gui.main import SingleInstance\n"
        "app = QCoreApplication([])\n"
        "held = SingleInstance(__import__('pathlib').Path(sys.argv[1]))\n"
        "assert held.acquired\n"
        "os.kill(os.getpid(), signal.SIGKILL)\n"
    )
    result = subprocess.run(  # noqa: S603 - the script above.
        [sys.executable, "-c", script, str(lock)], capture_output=True, timeout=60, check=False
    )
    assert result.returncode == -signal.SIGKILL, result.stderr
    assert lock.exists()
    after = SingleInstance(lock)
    assert after.acquired
    after.release()
