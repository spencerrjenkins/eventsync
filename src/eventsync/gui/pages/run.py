"""Run a sync, preview one, and see exactly what it would change or did change."""

from __future__ import annotations

from PySide6.QtCore import QSortFilterProxyModel, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QProgressBar,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from eventsync.control import format as fmt
from eventsync.control.problems import split_detail
from eventsync.control.status import Overview
from eventsync.gui.controller import (
    TRY_A_FEW_LIMIT,
    AppController,
    RunKind,
    RunResult,
    RunState,
)
from eventsync.gui.widgets import (
    SORT_ROLE,
    Column,
    EmptyState,
    Group,
    Page,
    RowsModel,
    button,
    configure_table,
    label,
)
from eventsync.sync.planner import Action, ActionKind
from eventsync.sync.service import STOPPED_ON_REQUEST, SUCCESS, SyncPhase, SyncReport

ALL_SITES = "__all__"
CHANGE_WORDS = {
    ActionKind.CREATE: "Add",
    ActionKind.UPDATE: "Update",
    ActionKind.RESTORE: "Bring back",
    ActionKind.DELETE: "Remove",
}


def _when(action: Action) -> str:
    if action.event is not None:
        return action.event.starts_at.astimezone().strftime("%a, %b %-d, %Y")
    return ""


def _title(action: Action) -> str:
    return action.event.title if action.event else "(no longer on the site)"


def _place(action: Action) -> str:
    return (action.event.location or "") if action.event else ""


def report_summary(result: RunResult) -> tuple[str, str]:
    """A headline and one line of detail describing how a run ended."""
    if result.busy:
        return (
            "Another sync is already running",
            "The background agent is probably syncing. Its progress appears on the Overview.",
        )
    if result.error:
        _, message = split_detail(result.error)
        return "The sync didn't finish", message
    report = result.report
    assert report is not None  # noqa: S101 - either an error or a report.
    plan = report.plan
    skipped = _skipped_text(report)
    if result.kind is RunKind.PREVIEW:
        if report.detail == STOPPED_ON_REQUEST:
            return "Preview stopped", "Nothing has been written."
        count = len(plan.actions)
        title = f"A sync would make {fmt.plural(count, 'change')}" if count else "Nothing to do"
        detail = "Your calendar is up to date. " if not count else "Nothing has been written. "
        return title, (detail + skipped).strip()
    if result.declined:
        return "Sync cancelled", "Nothing was added to your calendar."
    return _sync_summary(report), _sync_detail(report, skipped)


def _skipped_text(report: SyncReport) -> str:
    plan = report.plan
    parts = []
    if plan.filtered_out:
        parts.append(f"{fmt.plural(plan.filtered_out, 'event')} filtered out")
    if plan.collapsed:
        parts.append(fmt.plural(plan.collapsed, "cross-posted copy", "cross-posted copies"))
    if plan.past:
        parts.append(f"{fmt.plural(plan.past, 'event')} already over")
    if plan.gave_up:
        parts.append(f"{fmt.plural(plan.gave_up, 'event')} Google keeps refusing")
    return f"Not included: {', '.join(parts)}." if parts else ""


def _sync_summary(report: SyncReport) -> str:
    parts = []
    if report.created:
        parts.append(f"added {report.created:,}")
    if report.updated:
        parts.append(f"updated {report.updated:,}")
    if report.deleted:
        parts.append(f"removed {report.deleted:,}")
    if not parts:
        return "Already up to date" if report.outcome == SUCCESS else "Stopped before any changes"
    sentence = ", ".join(parts)
    return sentence[0].upper() + sentence[1:]


def _sync_detail(report: SyncReport, skipped: str) -> str:
    lines = []
    if report.detail == STOPPED_ON_REQUEST:
        lines.append("Stopped as you asked. The rest will be added by the next sync.")
    elif report.outcome != SUCCESS and report.detail:
        _, message = split_detail(report.detail)
        lines.append(f"Stopped early: {message}. The rest will be added by the next sync.")
    if report.failed:
        lines.append(f"Google refused {fmt.plural(report.failed, 'event')}; see Events.")
    if report.user_deleted:
        lines.append(f"Left out {fmt.plural(report.user_deleted, 'event')} you deleted.")
    if skipped:
        lines.append(skipped)
    return " ".join(lines)


class RunPage(Page):
    def __init__(self, controller: AppController) -> None:
        super().__init__("Run", scrolls=False)
        self._controller = controller
        self._site_ids: list[tuple[str, str]] = []

        self.site_picker = QComboBox()
        self.site_picker.setAccessibleName("Site to sync")
        self.sync_button = button("Sync Now", self.sync, primary=True)
        self.sync_button.setToolTip("Add new events and apply changes to your calendar.")
        self.preview_button = button("Preview", self.preview)
        self.preview_button.setToolTip("See what a sync would change. Writes nothing.")
        self.try_button = button(f"Try {TRY_A_FEW_LIMIT} Events", self.try_a_few)
        self.try_button.setToolTip(
            f"Add only the next {TRY_A_FEW_LIMIT} changes, to check how they look."
        )
        controls = QHBoxLayout()
        controls.setSpacing(8)
        controls.addWidget(self.site_picker)
        controls.addStretch(1)
        controls.addWidget(self.try_button)
        controls.addWidget(self.preview_button)
        controls.addWidget(self.sync_button)
        self.content.addLayout(controls)

        self.progress_group = Group()
        progress_widget = QWidget()
        progress_layout = QHBoxLayout(progress_widget)
        progress_layout.setContentsMargins(14, 12, 14, 12)
        progress_text = QVBoxLayout()
        progress_text.setSpacing(6)
        self.progress_title = label("", "RowTitle")
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setAccessibleName("Sync progress")
        self.progress_detail = label("", "Secondary")
        progress_text.addWidget(self.progress_title)
        progress_text.addWidget(self.progress_bar)
        progress_text.addWidget(self.progress_detail)
        progress_layout.addLayout(progress_text, 1)
        self.stop_button = button("Stop", controller.stop_run)
        progress_layout.addWidget(self.stop_button)
        self.progress_group.add(progress_widget)
        self.progress_group.hide()
        self.content.addWidget(self.progress_group)

        self.result_group = Group()
        result_widget = QWidget()
        result_layout = QVBoxLayout(result_widget)
        result_layout.setContentsMargins(14, 12, 14, 12)
        result_layout.setSpacing(3)
        self.result_title = label("", "SectionTitle")
        self.result_detail = label("", "Secondary")
        result_layout.addWidget(self.result_title)
        result_layout.addWidget(self.result_detail)
        self.result_group.add(result_widget)
        self.result_group.hide()
        self.content.addWidget(self.result_group)

        self.model = RowsModel[Action](
            [
                Column("Change", lambda a: CHANGE_WORDS[a.kind]),
                Column("Date", _when, lambda a: a.event.starts_at if a.event else ""),
                Column("Event", _title),
                Column("Place", _place),
            ]
        )
        self.proxy = QSortFilterProxyModel()
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(SORT_ROLE)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(1, Qt.SortOrder.AscendingOrder)
        configure_table(self.table, stretch=2, name="Changes", fixed={0: 90, 1: 130, 3: 200})
        self.table_group = Group()
        self.table_group.add(self.table)
        self.table_group.hide()
        self.content.addWidget(self.table_group, 1)

        self.empty = EmptyState(
            "arrow.triangle.2.circlepath",
            "Nothing has run yet",
            "Preview shows what a sync would change and writes nothing. "
            "Sync Now makes those changes on your calendar.",
        )
        self.content.addWidget(self.empty, 1)

        controller.run_changed.connect(self.show_run)
        controller.run_finished.connect(self.show_result)
        controller.overview_changed.connect(self.show_overview)
        self.show_overview(controller.overview)
        self.show_run(controller.run_state)

    def _selected(self) -> str | None:
        value = self.site_picker.currentData()
        return value if isinstance(value, str) else None

    def _single_site(self) -> str | None:
        selected = self._selected()
        if selected == ALL_SITES:
            cards = [c.source_id for c in self._controller.overview.sources if c.enabled]
            return cards[0] if cards else None
        return selected

    def sync(self) -> None:
        if self._selected() == ALL_SITES:
            self._controller.start_sync_all()
        elif (site := self._selected()) is not None:
            self._controller.start_sync(site)

    def preview(self) -> None:
        if (site := self._single_site()) is not None:
            self._controller.start_preview(site)

    def try_a_few(self) -> None:
        if (site := self._single_site()) is not None:
            self._controller.start_sync(site, limit=TRY_A_FEW_LIMIT)

    def show_overview(self, overview: Overview) -> None:
        sites = [(c.source_id, c.name) for c in overview.sources if c.enabled]
        if sites != self._site_ids:
            self._site_ids = sites
            current = self.site_picker.currentData()
            self.site_picker.blockSignals(True)
            self.site_picker.clear()
            if len(sites) > 1:
                self.site_picker.addItem("All sites", ALL_SITES)
            for source_id, name in sites:
                self.site_picker.addItem(name, source_id)
            index = self.site_picker.findData(current)
            self.site_picker.setCurrentIndex(max(index, 0))
            self.site_picker.blockSignals(False)
        self.site_picker.setVisible(len(sites) > 1)
        self._update_enabled(overview)
        if self._controller.run_state is None:
            self._show_agent_run(overview)

    def _update_enabled(self, overview: Overview) -> None:
        idle = self._controller.run_state is None and overview.active is None
        for widget in (self.sync_button, self.preview_button, self.try_button):
            widget.setEnabled(idle and bool(self._site_ids))

    def _show_agent_run(self, overview: Overview) -> None:
        active = overview.active
        self.progress_group.setVisible(active is not None)
        if active is None:
            return
        self.stop_button.setEnabled(True)
        name = next(
            (c.name for c in overview.sources if c.source_id == active.source_id),
            active.source_id,
        )
        self.progress_title.setText(f"Background sync of {name}")
        if active.total:
            self.progress_bar.setRange(0, active.total)
            self.progress_bar.setValue(active.done)
            self.progress_detail.setText(
                f"{active.done:,} of {active.total:,}: {active.title or ''}"
            )
        else:
            self.progress_bar.setRange(0, 0)
            self.progress_detail.setText("Reading the latest events from the website…")

    def show_run(self, state: RunState | None) -> None:
        self._update_enabled(self._controller.overview)
        if state is None:
            if self._controller.overview.active is None:
                self.progress_group.hide()
            return
        self.empty.hide()
        self.progress_group.show()
        self.stop_button.setEnabled(not state.stopping)
        names = dict(self._site_ids)
        name = names.get(state.source_id, state.source_id)
        verb = "Previewing" if state.kind is RunKind.PREVIEW else "Syncing"
        self.progress_title.setText(f"{verb} {name}")
        progress = state.progress
        if state.stopping:
            self.progress_detail.setText("Stopping safely after the current step…")
        elif progress is None or progress.phase is SyncPhase.READING:
            self.progress_bar.setRange(0, 0)
            self.progress_detail.setText("Reading the latest events from the website…")
        else:
            self.progress_bar.setRange(0, progress.total)
            self.progress_bar.setValue(progress.done)
            self.progress_detail.setText(
                f"{progress.done:,} of {progress.total:,}: {progress.title or ''}"
            )

    def show_result(self, result: RunResult) -> None:
        self.empty.hide()
        title, detail = report_summary(result)
        self.result_title.setText(title)
        self.result_detail.setText(detail)
        self.result_group.show()
        actions = result.report.plan.actions if result.report else ()
        self.model.set_rows(list(actions))
        self.table_group.setVisible(bool(actions))
        if result.limit is not None and result.report is not None:
            self.table_group.setVisible(False)


__all__ = ["RunPage", "report_summary"]
