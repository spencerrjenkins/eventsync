"""The first page: is it working, and if not, what should I do?"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QPushButton, QVBoxLayout, QWidget

from eventsync.control import format as fmt
from eventsync.control.problems import Problem, Severity
from eventsync.control.status import Level, Overview, SourceCard
from eventsync.gui import theme
from eventsync.gui.controller import AppController
from eventsync.gui.widgets import Group, Page, Row, SymbolLabel, button, label, plain_tooltip

LEVEL_SYMBOLS = {
    Level.OK: "checkmark.circle.fill",
    Level.SYNCING: "arrow.triangle.2.circlepath",
    Level.PAUSED: "pause.circle.fill",
    Level.WARNING: "exclamationmark.triangle.fill",
    Level.ATTENTION: "exclamationmark.octagon.fill",
    Level.OFF: "moon.circle.fill",
    Level.SETUP: "sparkles",
}
LEVEL_WORDS = {
    Level.OK: "Working normally",
    Level.SYNCING: "Syncing",
    Level.PAUSED: "Paused",
    Level.WARNING: "Warning",
    Level.ATTENTION: "Needs attention",
    Level.OFF: "Off",
    Level.SETUP: "Not set up",
}
SEVERITY_SYMBOLS = {
    Severity.ERROR: "exclamationmark.octagon.fill",
    Severity.WARNING: "exclamationmark.triangle.fill",
    Severity.INFO: "info.circle.fill",
}


class OverviewPage(Page):
    def __init__(
        self,
        controller: AppController,
        *,
        on_fix: Callable[[Problem], None],
        on_sync: Callable[[], None],
        on_stop: Callable[[], None],
        on_toggle_agent: Callable[[bool], bool],
        on_resume: Callable[[], None],
        on_show_site: Callable[[str], None],
    ) -> None:
        super().__init__("Overview")
        self._controller = controller
        self._on_fix = on_fix
        self._on_toggle_agent = on_toggle_agent
        self._on_resume = on_resume
        self._on_show_site = on_show_site
        self._shown_problems: tuple[Problem, ...] | None = None
        self._site_rows: dict[str, Row] = {}

        # Status.
        self.hero = Group()
        hero_widget = QWidget()
        hero_layout = QHBoxLayout(hero_widget)
        hero_layout.setContentsMargins(18, 16, 18, 16)
        hero_layout.setSpacing(14)
        self.status_symbol = SymbolLabel("checkmark.circle.fill", theme.tokens().green, size=36)
        hero_layout.addWidget(self.status_symbol)
        text = QVBoxLayout()
        text.setSpacing(3)
        self.headline = label("", "Headline")
        self.headline.setAccessibleName("Status")
        self.detail = label("", "Secondary")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.setAccessibleName("Sync progress")
        self.progress.hide()
        text.addWidget(self.headline)
        text.addWidget(self.detail)
        text.addWidget(self.progress)
        hero_layout.addLayout(text, 1)
        self.sync_button = button("Sync Now", on_sync, primary=True)
        self.stop_button = button("Stop", on_stop)
        self.stop_button.hide()
        self.hero_fix = button("", self._fix_headline_problem, primary=True)
        self.hero_fix.hide()
        self._headline_problem: Problem | None = None
        hero_layout.addWidget(self.hero_fix)
        hero_layout.addWidget(self.sync_button)
        hero_layout.addWidget(self.stop_button)
        self.hero.add(hero_widget)
        self.content.addWidget(self.hero)

        # Problems.
        self.problems_title = label("Needs Your Attention", "SectionTitle")
        self.problems_group = Group()
        self.content.addWidget(self.problems_title)
        self.content.addWidget(self.problems_group)

        # Sites.
        self.sites_title = label("Sites", "SectionTitle")
        self.sites_group = Group()
        self.content.addWidget(self.sites_title)
        self.content.addWidget(self.sites_group)

        # Background sync.
        self.agent_button = button("Turn On", self._toggle_agent)
        self.resume_button = button("Resume", on_resume)
        self.resume_button.hide()
        self.agent_row = Row(
            "Background sync",
            "",
            [self.resume_button, self.agent_button],
        )
        agent_group = Group()
        agent_group.add(self.agent_row)
        self.content.addWidget(agent_group)
        self.content.addStretch(1)

        controller.overview_changed.connect(self.show_overview)
        self.show_overview(controller.overview)

    def _fix_headline_problem(self) -> None:
        if self._headline_problem is not None:
            self._on_fix(self._headline_problem)

    def _toggle_agent(self) -> None:
        self._on_toggle_agent(not self._controller.overview.agent_installed)

    def show_overview(self, overview: Overview) -> None:
        color = theme.level_color(overview.level)
        self.status_symbol.set_symbol(
            LEVEL_SYMBOLS[overview.level], color, size=36, description=LEVEL_WORDS[overview.level]
        )
        self.headline.setText(overview.headline)
        self.detail.setText(overview.detail)

        active = overview.active
        syncing = active is not None
        # The problem in the headline gets its fix beside it, and isn't listed a second time.
        first = overview.problems[0] if overview.problems else None
        headline_problem = first if first and first.title == overview.headline else None
        if overview.level is Level.SETUP:
            headline_problem = first
        self._headline_problem = headline_problem
        fix_label = headline_problem.action_label if headline_problem else None
        self.hero_fix.setText(fix_label or "")
        self.hero_fix.setVisible(bool(fix_label) and not syncing)
        self.sync_button.setVisible(
            not syncing and overview.level not in (Level.SETUP, Level.OFF) and not fix_label
        )
        self.stop_button.setVisible(syncing)
        self.progress.setVisible(syncing)
        if active is not None:
            if active.total:
                self.progress.setRange(0, active.total)
                self.progress.setValue(active.done)
            else:
                self.progress.setRange(0, 0)

        self._show_problems(overview.problems[1:] if headline_problem else overview.problems)
        self._show_sites(overview)
        self._show_agent(overview)

    def _show_problems(self, problems: tuple[Problem, ...]) -> None:
        # Rebuilt only on a change, so a click in progress is never interrupted.
        if problems == self._shown_problems:
            return
        self._shown_problems = problems
        self.problems_group.clear()
        for problem in problems:
            self.problems_group.add(self._problem_row(problem))
        visible = bool(problems)
        self.problems_title.setVisible(visible)
        self.problems_group.setVisible(visible)

    def _problem_row(self, problem: Problem) -> Row:
        trailing: list[QPushButton] = []
        if problem.action_label:
            fix = button(problem.action_label, partial(self._on_fix, problem))
            trailing.append(fix)
        symbol = SymbolLabel(
            SEVERITY_SYMBOLS[problem.severity],
            theme.severity_color(problem.severity),
            description=problem.severity.value,
        )
        row = Row(problem.title, problem.explanation, trailing, leading=symbol)
        if problem.technical:
            row.setToolTip(plain_tooltip(problem.technical))
        return row

    def _show_sites(self, overview: Overview) -> None:
        visible = bool(overview.sources)
        self.sites_title.setVisible(visible)
        self.sites_group.setVisible(visible)
        if set(self._site_rows) != {card.source_id for card in overview.sources}:
            self.sites_group.clear()
            self._site_rows = {card.source_id: self._site_row(card) for card in overview.sources}
            for row in self._site_rows.values():
                self.sites_group.add(row)
        for card in overview.sources:
            row = self._site_rows[card.source_id]
            row.title.setText(card.name)
            calendar = fmt.plural(card.on_calendar, "event") + " on your calendar"
            row.set_detail(f"{card.summary} · {calendar}" if card.enabled else card.summary)

    def _site_row(self, card: SourceCard) -> Row:
        edit = button("Edit…", partial(self._on_show_site, card.source_id))
        edit.setAccessibleName(f"Edit {card.name}")
        symbol = SymbolLabel("globe", theme.tokens().secondary, description="Site")
        return Row(card.name, "", [edit], leading=symbol)

    def _show_agent(self, overview: Overview) -> None:
        self.agent_button.setText("Turn Off" if overview.agent_installed else "Turn On")
        self.agent_button.setAccessibleName(
            "Turn off background sync" if overview.agent_installed else "Turn on background sync"
        )
        self.resume_button.setVisible(overview.paused)
        if overview.paused and overview.paused_until is not None:
            now = self._controller.console.clock.now()
            state = f"Paused until {fmt.when(overview.paused_until, now)}."
        elif overview.paused:
            state = "Paused until you resume it."
        elif overview.agent_running:
            state = "On. Syncing continues when this window is closed, and after a restart."
        elif overview.agent_installed:
            state = "Turned on, but not running at the moment. macOS will restart it shortly."
        else:
            state = "Off. Events are added only when you click Sync Now."
        self.agent_row.set_detail(state)
