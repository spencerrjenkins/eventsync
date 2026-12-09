"""Interface problems found by independent review, each reproduced here before being fixed."""

from __future__ import annotations

import sqlite3
import threading
from typing import Any

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QPushButton
from pytestqt.qtbot import QtBot

from eventsync.config import SAMPLE_CONFIG
from eventsync.control.status import Level
from eventsync.gui import main as gui_main
from eventsync.gui.controller import AppController, RunKind, RunResult
from eventsync.gui.main import AppEvents, UnexpectedErrors
from eventsync.gui.pages.run import report_summary
from eventsync.gui.pages.sites import AddSiteDialog
from eventsync.gui.tasks import Task
from eventsync.gui.widgets import open_url, plain_tooltip
from eventsync.state.sqlite import SqliteStateStore
from eventsync.sync.planner import Plan
from eventsync.sync.service import STOPPED_ON_REQUEST, SyncReport
from tests.builders import NOW, event
from tests.gui.conftest import Dialogs, Home, WindowFactory

OFF = SAMPLE_CONFIG.replace('type = "livewhale"', 'type = "livewhale"\nenabled = false')
TWO = (
    SAMPLE_CONFIG
    + """
[[sources]]
id = "other"
type = "livewhale"
calendar_name = "Other Site"
[sources.options]
base_url = "https://other.example.edu"
"""
)


class TestTurnedOffSites:
    def test_nothing_offers_to_sync_one(self, home: Home, make_window: WindowFactory) -> None:
        home.configure(OFF)
        home.add_secrets()
        home.sign_in()
        window = make_window()
        assert window.controller.overview.level is Level.OFF
        assert not window.overview_page.sync_button.isVisible()
        assert not window.sync_action.isEnabled()
        window.show_page(window.run_page)
        assert not window.run_page.sync_button.isEnabled()
        assert window.run_page.site_picker.count() == 0
        window.run_page.sync()
        assert not window.controller.is_running

    def test_the_picker_lists_only_those_turned_on(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure(TWO)
        text = home.paths.config_file.read_text().replace(
            'id = "other"\n', 'id = "other"\nenabled = false\n'
        )
        home.paths.config_file.write_text(text)
        window = make_window()
        picker = window.run_page.site_picker
        assert [picker.itemData(i) for i in range(picker.count())] == ["berkeley"]


class TestLinks:
    def test_a_local_link_from_a_site_is_never_opened(self, opened: list[str]) -> None:
        open_url("file:///etc/passwd")
        open_url("x-unknown-app:do-something")
        assert opened == []
        open_url("https://a.edu")
        assert opened == ["https://a.edu"]

    def test_the_button_is_off_for_an_old_record_with_a_bad_link(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        state = SqliteStateStore(home.paths.state_db)
        state.mark_synced(event("1", url="file:///etc/passwd"), "r", "c", NOW)
        state.close()
        window = make_window()
        page = window.events_page
        window.show_page(page)
        page.table.selectRow(0)
        assert not page.open_button.isEnabled()


def test_tooltips_show_html_as_the_text_it_is() -> None:
    assert (
        plain_tooltip("<img src='x'> & more") == "<p>&lt;img src=&#x27;x&#x27;&gt; &amp; more</p>"
    )


class TestDrafts:
    def test_closing_the_assistant_keeps_a_draft(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        window = make_window()
        window.show_page(window.sites_page)
        editor = window.sites_page.editor
        assert editor is not None
        editor.calendar_name.setText("My draft")
        window.open_assistant()
        assert window._assistant is not None
        window._assistant.reject()
        assert window.sites_page.editor is editor
        assert editor.calendar_name.text() == "My draft"

    def test_changing_a_setting_causes_no_false_conflict(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        """Regression: Settings saved, so the page's next Save said someone else had."""
        home.ready()
        window = make_window()
        window.show_page(window.sites_page)
        editor = window.sites_page.editor
        assert editor is not None
        editor.calendar_name.setText("My draft")
        window.settings_window.present()
        window.settings_window.notify_box.setChecked(False)
        assert window.sites_page.editor is editor
        editor.save_button.click()
        assert dialogs.errors == []
        loaded = home.console.load_settings().config
        assert loaded.sources[0].calendar_name == "My draft"
        assert loaded.notifications.on_failure is False

    def test_a_real_outside_edit_is_still_a_conflict(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        home.ready()
        window = make_window()
        window.show_page(window.sites_page)
        editor = window.sites_page.editor
        assert editor is not None
        editor.calendar_name.setText("My draft")
        home.paths.config_file.write_text(
            home.paths.config_file.read_text().replace("horizon_days = 365", "horizon_days = 90")
        )
        editor.save_button.click()
        assert dialogs.errors[0][0] == "The settings file changed"

    def test_saving_stays_on_the_same_tab(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        window = make_window()
        window.show_page(window.sites_page)
        editor = window.sites_page.editor
        assert editor is not None
        editor.tabs.setCurrentIndex(2)
        editor.calendar_name.setText("Renamed")
        editor.save_button.click()
        assert window.sites_page.editor is not None
        assert window.sites_page.editor.tabs.currentIndex() == 2


class TestAddSite:
    def make(self, home: Home, qtbot: QtBot) -> AddSiteDialog:
        console = home.console
        dialog = AddSiteDialog(
            console.site_types(),
            set(),
            None,  # type: ignore[arg-type]
            check_options=console.validate_site_options,
        )
        qtbot.addWidget(dialog)
        return dialog

    def test_needs_a_usable_address(self, home: Home, qtbot: QtBot) -> None:
        dialog = self.make(home, qtbot)
        add = dialog.buttons.button(QDialogButtonBox.StandardButton.Ok)
        dialog.name.setText("Stanford")
        assert not add.isEnabled()
        assert dialog.error.isHidden()  # Not yet a mistake: they haven't typed an address.
        assert dialog.options_form is not None
        field: Any = dialog.options_form._fields["base_url"]
        field.setText("not a web address")
        assert not add.isEnabled()
        assert not dialog.error.isHidden()
        field.setText("https://events.stanford.edu")
        assert add.isEnabled()

    def test_an_unknown_time_zone_is_refused(self, home: Home, qtbot: QtBot) -> None:
        dialog = self.make(home, qtbot)
        add = dialog.buttons.button(QDialogButtonBox.StandardButton.Ok)
        dialog.name.setText("Stanford")
        assert dialog.options_form is not None
        base: Any = dialog.options_form._fields["base_url"]
        base.setText("https://events.stanford.edu")
        zone: Any = dialog.options_form._fields["timezone"]
        zone.setText("Mars/Olympus")
        assert not add.isEnabled()
        assert "Mars/Olympus" in dialog.error.text()


class TestEventsPage:
    def seed(self, home: Home) -> None:
        from dataclasses import replace  # noqa: PLC0415

        home.configure(TWO)
        state = SqliteStateStore(home.paths.state_db)
        state.record_failure(replace(event("a"), source="berkeley"), "r", "c", "no", NOW)
        state.record_failure(replace(event("b"), source="other"), "r", "c", "no", NOW)
        state.mark_synced(replace(event("c"), source="other"), "r", "c", NOW)
        state.close()

    def test_a_limit_to_one_site_is_shown_and_clears(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        """Regression: the page stayed limited to one site, with no sign of it."""
        self.seed(home)
        window = make_window()
        page = window.events_page
        window.show_page(page)
        page.show_state("refused", "berkeley")
        assert page.proxy.rowCount() == 1
        assert page.count.text() == "1 shown from UC Berkeley Events"
        page.state_picker.setCurrentIndex(0)
        assert page.proxy.rowCount() == 3
        assert page.count.text() == "3 shown"

    def test_a_history_it_cannot_read_says_so(self, home: Home, make_window: WindowFactory) -> None:
        home.ready()
        home.paths.state_db.write_bytes(b"not a database" * 200)
        window = make_window()
        page = window.events_page
        window.show_page(page)
        assert "can't be read" in page.hint.text()

    def test_a_failed_retry_doesnt_claim_success(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        self.seed(home)
        window = make_window()
        page = window.events_page
        window.show_page(page)
        page.show_state("refused", "berkeley")
        page.table.selectRow(0)

        def broken(_source: str, _key: str) -> bool:
            raise sqlite3.OperationalError("database is locked")

        home.console.retry_event = broken  # type: ignore[method-assign,assignment]
        page.retry_button.click()
        assert dialogs.errors[0][0] == "That didn't work"
        assert page.hint.text() != "The next sync will try again."


class TestStopping:
    def test_a_stop_before_the_question_asks_nothing(self, qtbot: QtBot) -> None:
        asked: list[object] = []
        answers: list[bool] = []
        started = threading.Event()
        release = threading.Event()

        def work(task: Task) -> None:
            started.set()
            release.wait(5)
            answers.append(task.ask("really?"))

        def question(value: object) -> bool:
            asked.append(value)
            return True

        task = Task(work, on_question=question)
        task.start()
        started.wait(5)
        task.stop()
        release.set()
        qtbot.waitUntil(lambda: bool(answers))
        qtbot.wait(20)
        assert answers == [False]
        assert asked == []

    def test_stop_works_again_for_a_later_background_sync(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        """Regression: the button stayed disabled after stopping a run from this app."""
        import os  # noqa: PLC0415

        from eventsync.daemon.runtime import ActiveSync, AgentStatus, StatusFile  # noqa: PLC0415

        home.ready()
        window = make_window()
        page = window.run_page
        window.show_page(page)
        page.stop_button.setEnabled(False)
        StatusFile(home.paths.status_file).write(
            AgentStatus(
                pid=os.getpid(),
                started_at=NOW,
                updated_at=NOW,
                active=ActiveSync(source_id="berkeley", started_at=NOW),
            )
        )
        window.controller.refresh()
        assert page.stop_button.isEnabled()

    def test_a_stopped_preview_says_nothing_was_written(self) -> None:
        report = SyncReport("a", "partial", Plan(()), None, detail=STOPPED_ON_REQUEST)  # type: ignore[arg-type]
        title, detail = report_summary(RunResult(RunKind.PREVIEW, "a", report=report))
        assert title == "Preview stopped"
        assert detail == "Nothing has been written."


class TestSigningInFromSettings:
    def block(self, home: Home) -> threading.Event:
        release = threading.Event()
        real = home.console._obtain

        def obtain(*args: Any, **kwargs: Any) -> Any:
            release.wait(10)
            return real(*args, **kwargs)

        home.console._obtain = obtain
        return release

    def test_it_shows_that_it_is_waiting_and_can_be_cancelled(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot, dialogs: Dialogs
    ) -> None:
        """Regression: closing the browser tab left no sign of anything for five minutes."""
        home.ready()
        home.paths.token_file.unlink()
        release = self.block(home)
        window = make_window()
        window.reconnect_google()
        waiting = window.sign_in_dialog
        assert waiting is not None
        assert waiting.isVisible()
        assert "browser" in waiting.labelText()
        cancel = waiting.findChild(QPushButton)
        assert cancel is not None
        cancel.click()
        qtbot.waitUntil(lambda: window.sign_in_dialog is None, timeout=5000)
        assert dialogs.errors == []
        release.set()
        qtbot.waitUntil(lambda: not Task._alive, timeout=5000)
        assert not home.paths.token_file.exists()

    def test_finishing_closes_it(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.configure()
        home.add_secrets()
        window = make_window()
        window.reconnect_google()
        qtbot.waitUntil(lambda: window.sign_in_dialog is None, timeout=5000)
        assert home.paths.token_file.exists()


class TestLargeRunFromTheMenuBar:
    def test_the_question_is_asked_where_it_can_be_seen(
        self, home: Home, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Regression: a sheet on a hidden window would wait, unseen, holding the sync lock."""
        monkeypatch.setattr("eventsync.gui.main_window.needs_approval", lambda _plan: True)
        window = make_window()
        window.controller.update_preferences(show_in_menu_bar=True)
        window.close()
        assert not window.isVisible()
        window._approve_plan("x", Plan(()))
        assert window.isVisible()


class TestTheSystemEndingTheApp:
    def test_nothing_is_asked_and_no_window_refuses(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        """Otherwise a refusal to close would cancel logging out."""
        home.configure()
        window = make_window()
        window.controller.update_preferences(show_in_menu_bar=True)
        window.show_page(window.sites_page)
        assert window.sites_page.editor is not None
        window.sites_page.editor.calendar_name.setText("Draft")
        events = AppEvents(window)
        events.eventFilter(QApplication.instance(), QEvent(QEvent.Type.Quit))  # type: ignore[arg-type]
        assert window.close()
        assert dialogs.confirmations == []

    def test_other_events_do_nothing(self, home: Home, make_window: WindowFactory) -> None:
        window = make_window()
        AppEvents(window).eventFilter(QApplication.instance(), QEvent(QEvent.Type.Timer))  # type: ignore[arg-type]
        assert not window._really_quit

    def test_clicking_the_app_with_no_window_brings_it_back(
        self, make_window: WindowFactory
    ) -> None:
        window = make_window()
        window.controller.update_preferences(show_in_menu_bar=True)
        window.close()
        AppEvents(window).eventFilter(
            QApplication.instance(),  # type: ignore[arg-type]
            QEvent(QEvent.Type.ApplicationActivate),
        )
        assert window.isVisible()


class TestUnexpectedErrors:
    def test_shown_and_logged_not_lost(
        self, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shown: list[tuple[str, str]] = []
        monkeypatch.setattr(gui_main, "show_error", lambda _w, t, m: shown.append((t, m)))
        handler = UnexpectedErrors(make_window())
        error = OSError("disk full")
        handler(OSError, error, None)
        assert shown[0][0] == "Something went wrong"
        assert "disk full" in shown[0][1]

    def test_never_shows_a_second_dialog_over_the_first(
        self, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shown: list[str] = []
        handler = UnexpectedErrors(make_window())

        def nested(_w: object, title: str, _m: str) -> None:
            shown.append(title)
            handler(ValueError, ValueError("second"), None)

        monkeypatch.setattr(gui_main, "show_error", nested)
        handler(ValueError, ValueError("first"), None)
        assert len(shown) == 1

    def test_a_request_to_exit_shows_nothing(
        self, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shown: list[str] = []
        monkeypatch.setattr(gui_main, "show_error", lambda _w, t, _m: shown.append(t))
        UnexpectedErrors(make_window())(KeyboardInterrupt, KeyboardInterrupt(), None)
        assert shown == []


def test_a_failure_while_first_opening_still_opens_the_window(
    home: Home, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise RuntimeError("something nobody foresaw")

    monkeypatch.setattr(home.console, "overview", broken)
    controller = AppController(home.console)
    assert controller.overview.level is Level.ATTENTION
    assert "nobody foresaw" in controller.overview.detail
    controller.shutdown(wait_seconds=1)
