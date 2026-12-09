"""What has happened: every run, and the log."""

from __future__ import annotations

import sqlite3

from PySide6.QtCore import QTimer
from PySide6.QtGui import QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QStackedWidget,
    QTabBar,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from eventsync.control import format as fmt
from eventsync.control.problems import split_detail
from eventsync.domain.ports import RunRow
from eventsync.gui.controller import AppController
from eventsync.gui.widgets import (
    Column,
    EmptyState,
    Group,
    Page,
    RowsModel,
    button,
    configure_table,
    label,
    reveal,
)
from eventsync.sync.service import FAILED, PARTIAL, SUCCESS

_LOG_REFRESH_MS = 2_000
_OUTCOME_WORDS = {SUCCESS: "Finished", PARTIAL: "Stopped early", FAILED: "Failed"}
_PROBLEM_MARKERS = (" WARNING ", " ERROR ", " CRITICAL ")


def outcome_words(run: RunRow) -> str:
    if run.outcome is None:
        return "Running" if run.finished_at is None else "Unknown"
    return _OUTCOME_WORDS.get(run.outcome, run.outcome)


def _started(run: RunRow) -> str:
    return run.started_at.astimezone().strftime("%b %-d, %-I:%M %p")


def _took(run: RunRow) -> str:
    return fmt.short_duration(run.finished_at - run.started_at) if run.finished_at else ""


def _detail(run: RunRow) -> str:
    return split_detail(run.detail)[1] if run.detail else ""


def filter_log(text: str, *, query: str = "", problems_only: bool = False) -> str:
    lines = text.splitlines()
    if problems_only:
        lines = [line for line in lines if any(mark in line for mark in _PROBLEM_MARKERS)]
    if query:
        folded = query.casefold()
        lines = [line for line in lines if folded in line.casefold()]
    return "\n".join(lines)


class ActivityPage(Page):
    def __init__(self, controller: AppController) -> None:
        super().__init__("Activity", scrolls=False)
        self._controller = controller
        self._raw_log = ""

        self.tabs = QTabBar()
        self.tabs.addTab("Runs")
        self.tabs.addTab("Log")
        self.tabs.setDrawBase(False)
        self.tabs.setAccessibleName("Show runs or log")
        self.header.insertWidget(1, self.tabs)

        self.stack = QStackedWidget()
        self.content.addWidget(self.stack, 1)

        # Runs.
        self.runs_model = RowsModel[RunRow](
            [
                Column("Started", _started),
                Column("Site", self._site_name),
                Column("Result", outcome_words),
                Column("Added", lambda r: r.created),
                Column("Updated", lambda r: r.updated),
                Column("Removed", lambda r: r.deleted),
                Column("Refused", lambda r: r.failed),
                Column("Took", _took),
                Column("Note", _detail),
            ]
        )
        self.runs_table = QTableView()
        self.runs_table.setModel(self.runs_model)
        configure_table(
            self.runs_table,
            stretch=8,
            name="Run history",
            fixed={0: 130, 1: 130, 2: 100, 3: 56, 4: 62, 5: 66, 6: 62, 7: 56},
        )
        self.runs_group = Group()
        self.runs_group.add(self.runs_table)
        self.runs_empty = EmptyState(
            "clock.arrow.circlepath",
            "No runs yet",
            "Each sync appears here with what it changed.",
        )
        runs_panel = QWidget()
        runs_layout = QVBoxLayout(runs_panel)
        runs_layout.setContentsMargins(0, 0, 0, 0)
        runs_layout.addWidget(self.runs_group)
        runs_layout.addWidget(self.runs_empty)
        self.stack.addWidget(runs_panel)

        # Log.
        log_panel = QWidget()
        log_layout = QVBoxLayout(log_panel)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.setSpacing(8)
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("Search the log")
        self.log_search.setClearButtonEnabled(True)
        self.log_search.setAccessibleName("Search the log")
        self.log_problems = QCheckBox("Problems only")
        self.reveal_button = button(
            "Show in Finder", lambda: reveal(str(controller.console.paths.log_file.parent))
        )
        log_tools = QHBoxLayout()
        log_tools.setSpacing(8)
        log_tools.addWidget(self.log_search, 1)
        log_tools.addWidget(self.log_problems)
        log_tools.addWidget(self.reveal_button)
        log_layout.addLayout(log_tools)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log_view.setAccessibleName("Log")
        self.log_view.setPlaceholderText("Nothing has been logged yet.")
        log_layout.addWidget(self.log_view, 1)
        self.stack.addWidget(log_panel)

        self.tabs.currentChanged.connect(self.stack.setCurrentIndex)
        self.tabs.currentChanged.connect(lambda _index: self.on_shown())
        self.log_search.textChanged.connect(lambda _text: self._render_log())
        self.log_problems.toggled.connect(lambda _on: self._render_log())
        self._timer = QTimer(self)
        self._timer.setInterval(_LOG_REFRESH_MS)
        self._timer.timeout.connect(self._refresh_log)
        controller.data_changed.connect(self.reload_runs)
        self.status = label("", "Secondary")
        self.content.addWidget(self.status)
        self.status.hide()
        self.reload_runs()

    def _site_name(self, run: RunRow) -> str:
        for card in self._controller.overview.sources:
            if card.source_id == run.source:
                return card.name
        return run.source  # A site since removed.

    def on_shown(self) -> None:
        self.reload_runs()
        self._refresh_log()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()

    def reload_runs(self) -> None:
        try:
            runs = self._controller.console.runs()
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            self.status.setText(f"The history can't be read: {exc}")
            self.status.show()
            runs = []
        else:
            self.status.hide()
        self.runs_model.set_rows(runs)
        self.runs_group.setVisible(bool(runs))
        self.runs_empty.setVisible(not runs)

    def _refresh_log(self) -> None:
        if self.tabs.currentIndex() != 1:
            return
        raw = self._controller.console.log_tail()
        if raw != self._raw_log:
            self._raw_log = raw
            self._render_log()

    def _render_log(self) -> None:
        bar = self.log_view.verticalScrollBar()
        following = bar.value() >= bar.maximum() - 2
        position = bar.value()
        self.log_view.setPlainText(
            filter_log(
                self._raw_log,
                query=self.log_search.text().strip(),
                problems_only=self.log_problems.isChecked(),
            )
        )
        # Follow new lines, unless the person has scrolled back to read something.
        bar.setValue(bar.maximum() if following else position)
