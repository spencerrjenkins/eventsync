"""Each page, driven through its real widgets and backed by the real engine."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton
from pytestqt.qtbot import QtBot

from eventsync.control.problems import FixAction
from eventsync.control.status import Level
from eventsync.daemon.lock import FileLock
from eventsync.daemon.runtime import ActiveSync, AgentStatus, JobStatus, StatusFile
from eventsync.domain.models import Event, RecordState, Timed
from eventsync.domain.ports import RunSummary
from eventsync.gui.controller import (
    CONFIRM_ABOVE,
    RunKind,
    RunResult,
    approval_text,
    needs_approval,
)
from eventsync.gui.main_window import MainWindow
from eventsync.gui.pages.activity import filter_log
from eventsync.gui.pages.run import report_summary
from eventsync.gui.widgets import Row
from eventsync.state.sqlite import SqliteStateStore
from eventsync.sync.planner import Action, ActionKind, Plan
from eventsync.sync.service import SyncReport
from tests.builders import NOW, event, timed
from tests.gui.conftest import Dialogs, Home, WindowFactory

SITE = "berkeley"


def site_event(key: str, **kwargs: Any) -> Event:
    """An event from the site in the sample settings, so that it counts in the overview."""
    return replace(event(key, **kwargs), source=SITE)


def click(qtbot: QtBot, widget: QPushButton) -> None:
    assert widget.isEnabled(), f"{widget.text()} is disabled"
    qtbot.mouseClick(widget, Qt.MouseButton.LeftButton)  # type: ignore[no-untyped-call]


def visible_buttons(window: MainWindow) -> list[str]:
    return [b.text() for b in window.overview_page.findChildren(QPushButton) if b.isVisible()]


def store(home: Home) -> SqliteStateStore:
    return SqliteStateStore(home.paths.state_db)


class TestOverview:
    def test_first_launch_offers_setup(self, make_window: WindowFactory) -> None:
        window = make_window()
        assert window.controller.overview.level is Level.SETUP
        assert window.overview_page.headline.text() == "Welcome to eventsync"
        assert "Open Setup Assistant…" in visible_buttons(window)
        assert "Sync Now" not in visible_buttons(window)

    def test_a_signed_out_app_offers_sign_in_only_once(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        home.add_secrets()
        window = make_window()
        assert window.overview_page.headline.text() == "Google Calendar isn't connected"
        assert visible_buttons(window).count("Sign In with Google…") == 1
        assert window.overview_page.problems_group.isHidden()

    def test_a_broken_config_still_opens_and_explains(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure("this is [[ not toml")
        window = make_window()
        assert window.overview_page.headline.text() == "The settings file has a problem"
        assert "Show Settings File" in visible_buttons(window)
        assert window.sites_page.add_button.isEnabled() is False

    def test_a_corrupt_database_still_opens_and_explains(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.ready()
        home.paths.state_db.write_bytes(b"this is not a database at all" * 100)
        window = make_window()
        assert window.controller.overview.level is Level.ATTENTION
        assert window.overview_page.headline.text() == "The sync history can't be read"
        window.show_page(window.events_page)
        window.show_page(window.activity_page)

    def test_a_running_agent_shows_progress_and_stop_asks_it(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.ready()
        StatusFile(home.paths.status_file).write(
            AgentStatus(
                pid=os.getpid(),
                started_at=NOW,
                updated_at=NOW,
                jobs=(JobStatus(source_id="berkeley", next_due=None),),
                active=ActiveSync(source_id="berkeley", started_at=NOW, done=5, total=20),
            )
        )
        window = make_window()
        page = window.overview_page
        assert page.headline.text() == "Syncing UC Berkeley Events"
        assert page.progress.maximum() == 20
        assert page.progress.value() == 5
        assert page.stop_button.isVisible()
        assert not page.sync_button.isVisible()
        page.stop_button.click()
        assert home.console._control.read().stop_requested_at == home.clock.now()

    def test_turning_background_sync_on_and_off(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.ready()
        window = make_window()
        page = window.overview_page
        assert page.agent_button.text() == "Turn On"
        page.agent_button.click()
        assert home.console.launchd.is_installed
        assert page.agent_button.text() == "Turn Off"
        page.agent_button.click()
        assert not home.console.launchd.is_installed

    def test_a_failure_to_turn_on_is_reported(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        home.ready()
        home.launchctl.fail_bootstrap = True
        make_window().overview_page.agent_button.click()
        assert dialogs.errors[0][0] == "Background sync couldn't be changed"

    def test_resume(self, home: Home, make_window: WindowFactory) -> None:
        home.ready()
        window = make_window()
        window.controller.pause(None)
        page = window.overview_page
        assert page.resume_button.isVisible()
        page.resume_button.click()
        assert not window.controller.overview.paused
        assert not page.resume_button.isVisible()

    def test_refreshing_does_not_rebuild_a_problem_row_under_the_pointer(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.ready()
        with_failures = store(home)
        with_failures.record_failure(site_event("1"), "r", "c", "no", NOW)
        with_failures.finish_run(
            with_failures.begin_run(SITE, NOW),
            RunSummary("failed", detail="SourceError: the site is down"),
            NOW,
        )
        with_failures.close()
        window = make_window()
        page = window.overview_page
        row = page.problems_group.findChildren(QPushButton)[0]
        window.controller.refresh()
        assert page.problems_group.findChildren(QPushButton)[0] is row

    def test_following_refused_events_opens_them_filtered(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.ready()
        with_failures = store(home)
        with_failures.mark_synced(site_event("0"), "r0", "c", NOW)
        with_failures.record_failure(site_event("1"), "r", "c", "no", NOW)
        with_failures.close()
        window = make_window()
        problem = next(
            p for p in window.controller.overview.problems if p.action is FixAction.SHOW_REFUSED
        )
        window.fix_problem(problem)
        assert window.stack.currentWidget() is window.events_page
        assert window.events_page.proxy.rowCount() == 1


class TestRunPage:
    def test_preview_lists_changes_and_writes_nothing(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.configure()
        window = make_window()
        window.show_page(window.run_page)
        click(qtbot, window.run_page.preview_button)
        page = window.run_page
        qtbot.waitUntil(page.result_group.isVisible, timeout=10_000)
        assert page.model.rowCount() > 0
        assert "Nothing has been written" in page.result_detail.text()
        assert home.google.requests == []

    def test_sync_adds_to_the_calendar_and_records_a_run(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.ready()
        window = make_window()
        window.show_page(window.run_page)
        click(qtbot, window.run_page.sync_button)
        page = window.run_page
        qtbot.waitUntil(page.result_group.isVisible, timeout=10_000)
        calendar = next(iter(home.google.calendars))
        assert len(home.google.live_events(calendar)) > 0
        assert page.result_title.text().startswith("Added")
        assert home.console.runs()[0].outcome == "success"

    def test_trying_a_few_stops_at_the_limit(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.ready()
        window = make_window()
        window.show_page(window.run_page)
        click(qtbot, window.run_page.try_button)
        qtbot.waitUntil(window.run_page.result_group.isVisible, timeout=10_000)
        calendar = next(iter(home.google.calendars))
        assert len(home.google.live_events(calendar)) == 5

    def test_a_large_run_is_confirmed_first_and_declining_writes_nothing(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot, dialogs: Dialogs,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        monkeypatch.setattr("eventsync.gui.controller.CONFIRM_ABOVE", 0)
        home.ready()
        dialogs.answer = False
        window = make_window()
        window.show_page(window.run_page)
        click(qtbot, window.run_page.sync_button)
        qtbot.waitUntil(window.run_page.result_group.isVisible, timeout=10_000)
        assert dialogs.confirmations[0][2] == "Add to Calendar"
        assert "This takes about" in dialogs.confirmations[0][1]
        assert window.run_page.result_title.text() == "Sync cancelled"
        assert home.google.requests == []

    def test_a_small_run_asks_nobody(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot, dialogs: Dialogs
    ) -> None:
        home.ready()
        window = make_window()
        window.show_page(window.run_page)
        click(qtbot, window.run_page.sync_button)
        qtbot.waitUntil(window.run_page.result_group.isVisible, timeout=10_000)
        assert dialogs.confirmations == []

    def test_another_sync_running_is_explained_not_a_failure(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.ready()
        window = make_window()
        window.show_page(window.run_page)
        with FileLock(home.paths.sync_lock):
            click(qtbot, window.run_page.sync_button)
            qtbot.waitUntil(window.run_page.result_group.isVisible, timeout=10_000)
        assert window.run_page.result_title.text() == "Another sync is already running"
        assert home.google.requests == []

    def test_a_failed_sync_shows_a_plain_message(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.configure()
        window = make_window()
        window.show_page(window.run_page)
        home.google.fail_next(401, "authError", times=5)
        click(qtbot, window.run_page.sync_button)
        qtbot.waitUntil(window.run_page.result_group.isVisible, timeout=10_000)
        assert window.run_page.result_title.text() == "The sync didn't finish"
        assert "AuthError" not in window.run_page.result_detail.text()

    def test_buttons_are_disabled_during_a_run_and_return_afterwards(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.ready()
        window = make_window()
        page = window.run_page
        window.show_page(page)
        click(qtbot, page.preview_button)
        assert not page.sync_button.isEnabled()
        assert page.progress_group.isVisible()
        assert not window.sync_action.isEnabled()
        qtbot.waitUntil(page.result_group.isVisible, timeout=10_000)
        assert page.sync_button.isEnabled()
        assert page.progress_group.isHidden()

    def test_stop_ends_a_sync_early_and_keeps_what_was_added(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.ready()
        window = make_window()
        stopped: list[bool] = []
        real_sleep = home.clock.sleep

        def stop_after_first_write(seconds: float) -> None:
            if not stopped:
                stopped.append(True)
                window.controller._run_task.stop()  # type: ignore[union-attr]
            real_sleep(seconds)

        home.clock.sleep = stop_after_first_write  # type: ignore[method-assign]
        window.show_page(window.run_page)
        click(qtbot, window.run_page.sync_button)
        qtbot.waitUntil(window.run_page.result_group.isVisible, timeout=10_000)
        assert "Stopped as you asked" in window.run_page.result_detail.text()
        assert home.console.runs()[0].outcome == "partial"

    def test_sorted_by_real_date_not_by_text(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        window = make_window()
        page = window.run_page
        snapshot_plan = Plan(
            actions=tuple(
                Action(ActionKind.CREATE, str(hours), event(str(hours), schedule=_at(hours)))
                for hours in (24 * 30, 24, 24 * 60, 24 * 3)
            )
        )
        result = RunResult(
            RunKind.PREVIEW,
            "berkeley",
            report=SyncReport("berkeley", "success", snapshot_plan, None),  # type: ignore[arg-type]
        )
        page.show_result(result)
        order = [page.proxy.index(i, 1).data() for i in range(4)]
        starts = [
            datetime.strptime(text, "%a, %b %d, %Y")  # noqa: DTZ007 - comparing dates only.
            for text in order
        ]
        assert starts == sorted(starts)


def _at(hours: float) -> Timed:
    return timed(hours)


class TestApproval:
    def _plan(self, count: int) -> Plan:
        return Plan(
            actions=tuple(Action(ActionKind.CREATE, str(i), event(str(i))) for i in range(count))
        )

    def test_threshold(self) -> None:
        assert not needs_approval(self._plan(CONFIRM_ABOVE))
        assert needs_approval(self._plan(CONFIRM_ABOVE + 1))

    def test_wording_states_the_count_and_time(self) -> None:
        title, text = approval_text(self._plan(1464), 2.0)
        assert "1,464 changes" in title
        assert "12 minutes" in text


class TestRunSummaries:
    def test_error_hides_the_type_name(self) -> None:
        title, detail = report_summary(
            RunResult(RunKind.SYNC, "a", error="SinkUnavailableError: connection reset")
        )
        assert title == "The sync didn't finish"
        assert detail == "connection reset"

    def test_preview_with_nothing_to_do(self) -> None:
        title, detail = report_summary(
            RunResult(RunKind.PREVIEW, "a", report=SyncReport("a", "success", Plan(()), None))  # type: ignore[arg-type]
        )
        assert title == "Nothing to do"
        assert detail == "Your calendar is up to date."

    def test_counts_are_pluralized_and_zeros_are_left_out(self) -> None:
        plan = Plan((), collapsed=1, filtered_out=3)
        _title, detail = report_summary(
            RunResult(RunKind.PREVIEW, "a", report=SyncReport("a", "success", plan, None))  # type: ignore[arg-type]
        )
        assert "3 events filtered out" in detail
        assert "1 cross-posted copy" in detail
        assert "already over" not in detail

    def test_a_stopped_sync_says_the_rest_comes_later(self) -> None:
        report = SyncReport("a", "partial", Plan(()), None, created=2, detail="RateLimitedError: x")  # type: ignore[arg-type]
        title, detail = report_summary(RunResult(RunKind.SYNC, "a", report=report))
        assert title == "Added 2"
        assert "next sync" in detail


class TestEventsPage:
    def seed(self, home: Home) -> None:
        state = store(home)
        state.mark_synced(site_event("a", title="Physics Talk", location="LeConte"), "ra", "c", NOW)
        state.mark_synced(site_event("b", title="Concert", url="https://e/b"), "rb", "c", NOW)
        state.mark_user_deleted(site_event("c", title="Deleted one"), "rc", "c", NOW)
        state.record_failure(site_event("d", title="Bad one"), "rd", "c", "Refused because", NOW)
        state.mark_duplicate(site_event("e", title="Copy"), "a", NOW)
        state.close()

    def test_shows_everything_with_plain_status(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        self.seed(home)
        window = make_window()
        page = window.events_page
        window.show_page(page)
        assert page.proxy.rowCount() == 5
        assert page.count.text() == "5 shown"
        statuses = {page.proxy.index(i, 3).data() for i in range(5)}
        assert statuses == {
            "On your calendar", "Deleted by you", "Refused by Google", "Cross-posted copy",
        }  # fmt: skip

    def test_search_matches_title_and_place(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        self.seed(home)
        window = make_window()
        page = window.events_page
        window.show_page(page)
        page.search.setText("leconte")
        assert page.proxy.rowCount() == 1
        page.search.setText("concert")
        assert page.proxy.rowCount() == 1
        page.search.setText("zzz")
        assert page.proxy.rowCount() == 0

    def test_the_state_filter(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        self.seed(home)
        window = make_window()
        page = window.events_page
        window.show_page(page)
        page.show_state("refused")
        assert page.proxy.rowCount() == 1
        page.show_state(RecordState.USER_DELETED.value)
        assert page.proxy.rowCount() == 1

    def test_retry(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        self.seed(home)
        window = make_window()
        page = window.events_page
        window.show_page(page)
        page.show_state("refused")
        assert not page.retry_button.isEnabled()
        page.table.selectRow(0)
        assert page.retry_button.isEnabled()
        assert page.hint.text() == "Refused because"
        page.retry_button.click()
        checked = store(home)
        record = checked.records(SITE)["d"]
        checked.close()
        assert (record.failure_count, record.last_error) == (0, None)

    def test_allow_back(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        self.seed(home)
        window = make_window()
        page = window.events_page
        window.show_page(page)
        page.show_state(RecordState.USER_DELETED.value)
        page.table.selectRow(0)
        assert page.back_button.isEnabled()
        page.back_button.click()
        checked = store(home)
        assert checked.records(SITE)["c"].state is RecordState.REMOVED
        checked.close()

    def test_open_on_website(
        self, home: Home, make_window: WindowFactory, opened: list[str]
    ) -> None:
        home.configure()
        self.seed(home)
        window = make_window()
        page = window.events_page
        window.show_page(page)
        page.search.setText("concert")
        page.table.selectRow(0)
        page.open_button.click()
        assert opened == ["https://e/b"]

    def test_empty_state(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        window = make_window()
        window.show_page(window.events_page)
        assert window.events_page.empty.isVisible()
        assert not window.events_page.table_group.isVisible()

    def test_sorted_by_real_date_not_by_text(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        state = store(home)
        for number, hours in enumerate((24 * 40, 24 * 2, 24 * 20)):
            state.mark_synced(event(str(number), schedule=_at(hours)), "r", "c", NOW)
        state.close()
        window = make_window()
        page = window.events_page
        window.show_page(page)
        dates = [
            datetime.strptime(page.proxy.index(i, 0).data(), "%a, %b %d, %Y")  # noqa: DTZ007
            for i in range(3)
        ]
        assert dates == sorted(dates)


class TestActivityPage:
    def test_shows_runs_with_the_site_name(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        state = store(home)
        run = state.begin_run("berkeley", NOW)
        state.finish_run(
            run,
            RunSummary("partial", created=3, detail="RateLimitedError: slow down"),
            NOW + timedelta(seconds=40),
        )
        state.close()
        window = make_window()
        page = window.activity_page
        window.show_page(page)
        model = page.runs_model
        row = [model.index(0, c).data() for c in range(model.columnCount())]
        assert row[1] == "UC Berkeley Events"
        assert row[2] == "Stopped early"
        assert row[3] == "3"
        assert row[7] == "40s"
        assert row[8] == "slow down"

    def test_a_run_from_a_removed_site_still_appears(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        state = store(home)
        state.begin_run("gone", NOW)
        state.close()
        window = make_window()
        window.show_page(window.activity_page)
        assert window.activity_page.runs_model.index(0, 1).data() == "gone"

    def test_log_view_and_filters(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        home.paths.log_file.parent.mkdir(parents=True, exist_ok=True)
        home.paths.log_file.write_text(
            "2026 INFO a started\n2026 WARNING b refused\n2026 INFO c finished\n"
        )
        window = make_window()
        page = window.activity_page
        window.show_page(page)
        page.tabs.setCurrentIndex(1)
        assert "started" in page.log_view.toPlainText()
        page.log_problems.setChecked(True)
        assert page.log_view.toPlainText() == "2026 WARNING b refused"
        page.log_problems.setChecked(False)
        page.log_search.setText("FINISHED")
        assert page.log_view.toPlainText() == "2026 INFO c finished"

    def test_log_keeps_the_place_of_someone_reading_back(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        home.paths.log_file.parent.mkdir(parents=True, exist_ok=True)
        home.paths.log_file.write_text("".join(f"line {i}\n" for i in range(2000)))
        window = make_window()
        page = window.activity_page
        window.show_page(page)
        page.tabs.setCurrentIndex(1)
        bar = page.log_view.verticalScrollBar()
        assert bar.value() == bar.maximum()
        bar.setValue(10)
        with home.paths.log_file.open("a") as handle:
            handle.write("new line\n")
        page._refresh_log()
        assert bar.value() == 10

    def test_filter_log_alone(self) -> None:
        text = "x INFO a\nx ERROR b\nx CRITICAL c\n"
        assert filter_log(text, problems_only=True) == "x ERROR b\nx CRITICAL c"
        assert filter_log(text, query="info") == "x INFO a"
        assert filter_log("", problems_only=True) == ""


class TestHealthPage:
    def test_reports_each_result_and_a_summary(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.configure()
        window = make_window()
        page = window.health_page
        window.show_page(page)
        click(qtbot, page.run_button)
        qtbot.waitUntil(page.run_button.isEnabled, timeout=10_000)
        assert page.summary.text().startswith("Found ")
        titles = [row.title.text() for row in page.group.findChildren(Row)]
        assert "Settings file" in titles
        assert "Google sign-in" in titles
        assert any(t.startswith("Reading the website") for t in titles)

    def test_failures_offer_a_fix(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.configure()
        window = make_window()
        page = window.health_page
        window.show_page(page)
        click(qtbot, page.run_button)
        qtbot.waitUntil(page.run_button.isEnabled, timeout=10_000)
        labels = {b.text() for b in page.group.findChildren(QPushButton)}
        assert "Sign In with Google…" in labels

    def test_an_invalid_config_is_reported_not_raised(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.configure("nope [[")
        window = make_window()
        page = window.health_page
        window.show_page(page)
        click(qtbot, page.run_button)
        qtbot.waitUntil(page.run_button.isEnabled, timeout=10_000)
        assert page.summary.text() == "Found 1 problem."
