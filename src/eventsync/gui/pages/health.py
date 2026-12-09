"""Test every prerequisite for real, and say how to fix what fails."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6.QtWidgets import QPushButton

from eventsync.control import diagnostics
from eventsync.control.problems import FIX_LABELS, FixAction
from eventsync.gui import theme
from eventsync.gui.controller import AppController
from eventsync.gui.tasks import Task
from eventsync.gui.widgets import EmptyState, Group, Page, Row, SymbolLabel, button, label

_PLAIN_NAMES = {
    "config": "Settings file",
    "source types": "Available kinds of site",
    "client secrets": "Google credentials file",
    "google token": "Google sign-in",
    "background agent": "Background sync",
}
_PLAIN_FAILURES = {
    "client secrets": "The file isn't there yet. The Setup Assistant shows how to get it.",
    "google token": "Not signed in, or the sign-in is no longer accepted.",
    "background agent": "Not running. Events are added only when you click Sync Now.",
}


def plain_name(check: diagnostics.Check) -> str:
    if check.name in _PLAIN_NAMES:
        return _PLAIN_NAMES[check.name]
    if check.name.startswith("source "):
        return f"Reading the website for {check.name.removeprefix('source ')}"
    if check.name.startswith("calendar for "):
        return f"The calendar for {check.name.removeprefix('calendar for ')}"
    return check.name


def plain_detail(check: diagnostics.Check) -> str:
    if not check.passed and check.name in _PLAIN_FAILURES:
        return _PLAIN_FAILURES[check.name]
    return check.detail


class HealthPage(Page):
    def __init__(
        self,
        controller: AppController,
        *,
        on_fix: Callable[[diagnostics.Check], None],
    ) -> None:
        super().__init__(
            "Health Check",
            subtitle="Tests each thing eventsync depends on, for real. It changes nothing.",
        )
        self._controller = controller
        self._on_fix = on_fix
        self._task: Task | None = None
        self.run_button = button("Run Check", self.run_check, primary=True)
        self.header.addWidget(self.run_button)
        self.summary = label("", "SectionTitle")
        self.summary.hide()
        self.content.addWidget(self.summary)
        self.group = Group()
        self.group.hide()
        self.content.addWidget(self.group)
        self.empty = EmptyState(
            "stethoscope",
            "Not checked yet",
            "Run this if something seems wrong, or to confirm that everything works.",
        )
        self.content.addWidget(self.empty)
        self.content.addStretch(1)
        self._failures = 0
        self._count = 0

    def run_check(self) -> None:
        if self._task is not None:
            return
        self.group.clear()
        self.group.show()
        self.empty.hide()
        self.summary.setText("Checking…")
        self.summary.show()
        self.run_button.setEnabled(False)
        self._failures = 0
        self._count = 0

        def work(task: Task) -> None:
            for check in self._controller.console.checks():
                if task.should_stop():
                    return
                task.progress(check)

        self._task = Task(
            work,
            on_progress=self._add_check,
            on_error=self._crashed,
            on_finished=self._finished,
            parent=self,
        )
        self._task.start()

    def _add_check(self, check: diagnostics.Check) -> None:
        tokens = theme.tokens()
        if check.passed:
            symbol = SymbolLabel("checkmark.circle.fill", tokens.green, description="Passed")
        elif check.advisory:
            symbol = SymbolLabel("info.circle.fill", tokens.blue, description="For information")
        else:
            symbol = SymbolLabel("xmark.circle.fill", tokens.red, description="Failed")
        self._count += 1
        if not check.passed and not check.advisory:
            self._failures += 1
        trailing: list[QPushButton] = []
        if not check.passed and check.fix is not FixAction.NONE:
            fix = button(FIX_LABELS[check.fix], partial(self._on_fix, check))
            trailing.append(fix)
        self.group.add(Row(plain_name(check), plain_detail(check), trailing, leading=symbol))

    def _crashed(self, error: Exception) -> None:
        self._failures += 1
        symbol = SymbolLabel("xmark.circle.fill", theme.tokens().red, description="Failed")
        self.group.add(Row("The check couldn't finish", str(error), leading=symbol))

    def _finished(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.deleteLater()
        self.run_button.setEnabled(True)
        if self._failures:
            word = "problem" if self._failures == 1 else "problems"
            self.summary.setText(f"Found {self._failures} {word}.")
        else:
            self.summary.setText("Everything is working.")


__all__ = ["HealthPage"]
