"""The Setup Assistant, from nothing to a working sync."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot

from eventsync.gui.assistant import (
    ChooseStep,
    CredentialsStep,
    FinishStep,
    SetupAssistant,
    SignInStep,
    SiteStep,
    TryStep,
    WelcomeStep,
)
from eventsync.gui.controller import AppController
from eventsync.gui.tasks import Task
from tests.gui.conftest import GOOD_SECRETS, Dialogs, Home


@pytest.fixture
def agent_starts() -> list[bool]:
    return []


@pytest.fixture
def wizard(
    controller: AppController, qtbot: QtBot, agent_starts: list[bool], dialogs: Dialogs
) -> SetupAssistant:
    def start_agent() -> bool:
        agent_starts.append(True)
        return True

    dialog = SetupAssistant(controller, on_start_agent=start_agent)
    qtbot.addWidget(dialog)
    dialog.show()
    return dialog


def good_file(tmp_path: Path) -> Path:
    path = tmp_path / "download.json"
    path.write_text(GOOD_SECRETS)
    return path


def go_to(wizard: SetupAssistant, kind: type) -> None:
    index = next(i for i, step in enumerate(wizard.steps) if isinstance(step, kind))
    wizard._go_to(index)


def test_the_whole_journey(
    wizard: SetupAssistant, home: Home, qtbot: QtBot, tmp_path: Path, agent_starts: list[bool]
) -> None:
    assert isinstance(wizard.current, WelcomeStep)
    assert not wizard.back_button.isEnabled()
    wizard.continue_button.click()

    assert isinstance(wizard.current, SiteStep)
    assert not home.paths.config_file.exists()
    wizard.continue_button.click()
    assert home.console.load_settings().config.sources[0].id == "berkeley"

    step = wizard.current
    assert isinstance(step, CredentialsStep)
    assert not wizard.continue_button.isEnabled()
    step.use_file(good_file(tmp_path))
    assert step.status.text() == "Credentials are in place."
    assert wizard.continue_button.isEnabled()
    wizard.continue_button.click()

    sign_in = wizard.current
    assert isinstance(sign_in, SignInStep)
    assert not wizard.continue_button.isEnabled()
    sign_in.connect_button.click()
    qtbot.waitUntil(wizard.continue_button.isEnabled, timeout=5000)
    assert sign_in.status.text() == "Signed in."
    assert home.paths.token_file.is_file()
    wizard.continue_button.click()

    choose = wizard.current
    assert isinstance(choose, ChooseStep)
    assert choose.editor is not None
    qtbot.waitUntil(lambda: choose.editor.events_model.rowCount() > 0, timeout=10_000)  # type: ignore[union-attr]
    assert home.google.requests == []
    wizard.continue_button.click()

    trial = wizard.current
    assert isinstance(trial, TryStep)
    assert not wizard.continue_button.isEnabled()
    assert wizard.skip_button.isVisible()
    trial.try_button.click()
    qtbot.waitUntil(wizard.continue_button.isEnabled, timeout=10_000)
    calendar = next(iter(home.google.calendars))
    assert len(home.google.live_events(calendar)) == 5
    assert trial.status.text() == "Added 5 events."
    assert not trial.open_calendar.isHidden()
    wizard.continue_button.click()

    assert isinstance(wizard.current, FinishStep)
    assert wizard.continue_button.text() == "Turn On Background Sync"
    wizard.continue_button.click()
    assert agent_starts == [True]
    assert wizard.result() == SetupAssistant.DialogCode.Accepted
    assert home.preferences().assistant_finished


class TestSiteStep:
    def test_needs_both_fields(self, wizard: SetupAssistant) -> None:
        go_to(wizard, SiteStep)
        step = wizard.current
        assert isinstance(step, SiteStep)
        step.url.setText("")
        assert not wizard.continue_button.isEnabled()
        step.url.setText("https://events.berkeley.edu")
        assert wizard.continue_button.isEnabled()

    def test_a_bad_address_stays_on_the_step_with_a_reason(
        self, wizard: SetupAssistant, home: Home
    ) -> None:
        go_to(wizard, SiteStep)
        step = wizard.current
        assert isinstance(step, SiteStep)
        step.url.setText("not a url")
        before = wizard.index
        wizard.continue_button.click()
        assert wizard.index == before
        assert not step.error.isHidden()
        assert "website address" in step.error.text()

    def test_going_through_twice_updates_rather_than_duplicates(
        self, wizard: SetupAssistant, home: Home
    ) -> None:
        go_to(wizard, SiteStep)
        wizard.continue_button.click()
        wizard.go_back()
        step = wizard.current
        assert isinstance(step, SiteStep)
        step.calendar_name.setText("Different")
        wizard.continue_button.click()
        sources = home.console.load_settings().config.sources
        assert [s.calendar_name for s in sources] == ["Different"]

    def test_an_existing_config_is_shown_and_kept(self, home: Home, wizard: SetupAssistant) -> None:
        home.configure()
        before = home.paths.config_file.read_text()
        go_to(wizard, SiteStep)
        step = wizard.current
        assert isinstance(step, SiteStep)
        assert step.calendar_name.text() == "UC Berkeley Events"
        wizard.continue_button.click()
        assert home.paths.config_file.read_text() == before

    def test_someone_using_an_existing_calendar_keeps_it(
        self, home: Home, wizard: SetupAssistant
    ) -> None:
        home.configure(
            '[[sources]]\nid = "x"\ntype = "livewhale"\ncalendar_id = "primary"\n'
            '[sources.options]\nbase_url = "https://a.edu"\n'
        )
        go_to(wizard, SiteStep)
        wizard.continue_button.click()
        source = home.console.load_settings().config.sources[0]
        assert source.calendar_id == "primary"
        assert source.calendar_name is None


class TestCredentialsStep:
    def test_a_wrong_file_is_explained_and_blocks_continuing(
        self, home: Home, wizard: SetupAssistant, tmp_path: Path
    ) -> None:
        home.configure()
        go_to(wizard, CredentialsStep)
        step = wizard.current
        assert isinstance(step, CredentialsStep)
        wrong = tmp_path / "wrong.json"
        wrong.write_text('{"web": {"client_id": "x"}}')
        step.use_file(wrong)
        assert "Desktop app" in step.status.text()
        assert not wizard.continue_button.isEnabled()

    def test_finished_step_is_found_finished_when_reopened(
        self, home: Home, wizard: SetupAssistant
    ) -> None:
        home.configure()
        home.add_secrets()
        go_to(wizard, CredentialsStep)
        step = wizard.current
        assert isinstance(step, CredentialsStep)
        assert step.status.text() == "Credentials are in place."
        assert step.choose_button.text() == "Replace…"
        assert wizard.continue_button.isEnabled()

    def test_the_file_dialog_cancelled_changes_nothing(
        self, home: Home, wizard: SetupAssistant, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home.configure()
        go_to(wizard, CredentialsStep)
        step = wizard.current
        assert isinstance(step, CredentialsStep)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_k: ("", ""))
        step.choose_button.click()
        assert step.status.text() == "No file chosen yet."


class TestSignInStep:
    def _blocking_sign_in(self, home: Home) -> threading.Event:
        release = threading.Event()
        real = home.console._obtain

        def obtain(*args: Any, **kwargs: Any) -> Any:
            release.wait(10)
            return real(*args, **kwargs)

        home.console._obtain = obtain
        return release

    def test_cancel_returns_at_once_and_discards_a_late_result(
        self, home: Home, wizard: SetupAssistant, qtbot: QtBot
    ) -> None:
        home.configure()
        home.add_secrets()
        release = self._blocking_sign_in(home)
        go_to(wizard, SignInStep)
        step = wizard.current
        assert isinstance(step, SignInStep)
        step.connect_button.click()
        assert not step.cancel_button.isHidden()
        assert step.connect_button.isHidden()
        step.cancel_button.click()
        qtbot.waitUntil(lambda: not step.connect_button.isHidden(), timeout=5000)
        assert step.status.text() == "Not signed in yet."
        assert not wizard.continue_button.isEnabled()
        release.set()
        qtbot.wait(100)
        assert not home.paths.token_file.exists()

    def test_a_failure_is_shown_and_can_be_retried(
        self, home: Home, wizard: SetupAssistant, qtbot: QtBot
    ) -> None:
        from eventsync.domain.errors import AuthError  # noqa: PLC0415

        home.configure()
        home.add_secrets()
        real = home.console._obtain

        def refuse(*_a: Any, **_k: Any) -> None:
            raise AuthError("You declined access")

        home.console._obtain = refuse
        go_to(wizard, SignInStep)
        step = wizard.current
        assert isinstance(step, SignInStep)
        step.connect_button.click()
        qtbot.waitUntil(lambda: "didn't finish" in step.status.text(), timeout=5000)
        home.console._obtain = real
        qtbot.waitUntil(lambda: not step.connect_button.isHidden(), timeout=5000)
        step.connect_button.click()
        qtbot.waitUntil(wizard.continue_button.isEnabled, timeout=5000)

    def test_clicking_twice_starts_one_sign_in(
        self, home: Home, wizard: SetupAssistant, qtbot: QtBot
    ) -> None:
        home.configure()
        home.add_secrets()
        release = self._blocking_sign_in(home)
        go_to(wizard, SignInStep)
        step = wizard.current
        assert isinstance(step, SignInStep)
        step.connect_google()
        step.connect_google()
        release.set()
        qtbot.waitUntil(wizard.continue_button.isEnabled, timeout=5000)
        assert len(home.sign_ins) == 1

    def test_closing_during_sign_in_leaves_no_token_and_no_crash(
        self, home: Home, wizard: SetupAssistant, qtbot: QtBot
    ) -> None:
        home.configure()
        home.add_secrets()
        release = self._blocking_sign_in(home)
        go_to(wizard, SignInStep)
        step = wizard.current
        assert isinstance(step, SignInStep)
        step.connect_button.click()
        wizard.later_button.click()
        assert wizard.result() == SetupAssistant.DialogCode.Rejected
        release.set()
        qtbot.waitUntil(lambda: not Task._alive, timeout=5000)
        assert not home.paths.token_file.exists()


class TestChooseStep:
    def test_saves_the_chosen_rules(self, home: Home, wizard: SetupAssistant, qtbot: QtBot) -> None:
        home.ready()
        go_to(wizard, ChooseStep)
        step = wizard.current
        assert isinstance(step, ChooseStep)
        assert step.editor is not None
        step.editor.patterns.setPlainText("^Open Rec")
        wizard.continue_button.click()
        saved = home.console.load_settings().config.sources[0].filter
        assert saved.title_exclude == ["^Open Rec"]
        qtbot.waitUntil(lambda: not Task._alive, timeout=10_000)

    def test_a_bad_pattern_blocks_continuing(
        self, home: Home, wizard: SetupAssistant, qtbot: QtBot
    ) -> None:
        home.ready()
        go_to(wizard, ChooseStep)
        step = wizard.current
        assert isinstance(step, ChooseStep)
        assert step.editor is not None
        step.editor.patterns.setPlainText("(bad")
        assert not wizard.continue_button.isEnabled()
        qtbot.waitUntil(lambda: not Task._alive, timeout=10_000)

    def test_a_site_changed_by_going_back_is_read_again(
        self, home: Home, wizard: SetupAssistant, qtbot: QtBot
    ) -> None:
        """Regression: the list stayed that of the previous website."""
        home.ready()
        go_to(wizard, ChooseStep)
        qtbot.waitUntil(lambda: not Task._alive, timeout=10_000)
        previews: list[str] = []
        real = home.console.preview

        def counting(source_id: str, **kwargs: Any) -> Any:
            previews.append(source_id)
            return real(source_id, **kwargs)

        home.console.preview = counting  # type: ignore[method-assign]
        wizard._go_to(wizard.index)
        assert previews == []
        go_to(wizard, SiteStep)
        step = wizard.current
        assert isinstance(step, SiteStep)
        step.url.setText("https://other.example.edu")
        wizard.continue_button.click()
        go_to(wizard, ChooseStep)
        qtbot.waitUntil(lambda: bool(previews), timeout=5000)
        qtbot.waitUntil(lambda: not Task._alive, timeout=10_000)


class TestTryStep:
    def test_a_failure_is_shown_and_blocks_only_continue_not_skip(
        self, home: Home, wizard: SetupAssistant, qtbot: QtBot
    ) -> None:
        home.ready()
        home.google.fail_next(401, "authError", times=5)
        go_to(wizard, TryStep)
        step = wizard.current
        assert isinstance(step, TryStep)
        step.try_button.click()
        qtbot.waitUntil(step.try_button.isEnabled, timeout=10_000)
        assert step.status.text() == "The sync didn't finish"
        assert not wizard.continue_button.isEnabled()
        wizard.skip_button.click()
        assert isinstance(wizard.current, FinishStep)

    def test_ignores_runs_it_did_not_start(
        self, home: Home, wizard: SetupAssistant, controller: AppController, qtbot: QtBot
    ) -> None:
        home.ready()
        go_to(wizard, TryStep)
        step = wizard.current
        assert isinstance(step, TryStep)
        assert controller.start_preview("berkeley")
        qtbot.waitUntil(lambda: not controller.is_running, timeout=10_000)
        assert not wizard.continue_button.isEnabled()
        assert step.status.text() == "Nothing added yet."

    def test_found_finished_when_a_sync_has_already_happened(
        self, home: Home, wizard: SetupAssistant
    ) -> None:
        home.ready()
        home.console.sync("berkeley", limit=1)
        go_to(wizard, TryStep)
        assert wizard.continue_button.isEnabled()


class TestFinish:
    def test_skipping_background_sync_still_finishes(
        self, wizard: SetupAssistant, agent_starts: list[bool], home: Home
    ) -> None:
        go_to(wizard, FinishStep)
        wizard.skip_button.click()
        assert agent_starts == []
        assert wizard.result() == SetupAssistant.DialogCode.Accepted
        assert home.preferences().assistant_finished

    def test_a_failure_to_start_stays_on_the_step(
        self, controller: AppController, qtbot: QtBot
    ) -> None:
        dialog = SetupAssistant(controller, on_start_agent=lambda: False)
        qtbot.addWidget(dialog)
        dialog.show()
        go_to(dialog, FinishStep)
        dialog.continue_button.click()
        assert isinstance(dialog.current, FinishStep)
        assert dialog.isVisible()


def test_finish_later_keeps_what_was_done_and_doesnt_mark_it_finished(
    wizard: SetupAssistant, home: Home
) -> None:
    go_to(wizard, SiteStep)
    wizard.continue_button.click()
    wizard.later_button.click()
    assert home.paths.config_file.exists()
    assert not home.preferences().assistant_finished


def test_the_current_step_is_marked_in_the_list(wizard: SetupAssistant) -> None:
    wizard.continue_button.click()
    names = [widget.objectName() for widget in wizard.step_labels]
    assert names[1] == "StepCurrent"
    assert names.count("StepCurrent") == 1
