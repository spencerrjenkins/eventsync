"""Everything the program remembers, why each thing is as it is, and what can be done."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLineEdit, QTableView

from eventsync.domain.models import RecordState
from eventsync.domain.ports import EventRow
from eventsync.domain.urls import is_web_url
from eventsync.gui.controller import AppController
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
    open_url,
    show_error,
)

STATE_WORDS = {
    RecordState.SYNCED: "On your calendar",
    RecordState.PENDING: "Waiting to be added",
    RecordState.REMOVED: "Removed (left the site)",
    RecordState.USER_DELETED: "Deleted by you",
    RecordState.DUPLICATE: "Cross-posted copy",
}
REFUSED = "refused"
ALL = "all"


def state_words(row: EventRow) -> str:
    if row.record.failure_count:
        return "Refused by Google"
    return STATE_WORDS[row.record.state]


def _date(row: EventRow) -> str:
    return row.record.starts_at.astimezone().strftime("%a, %b %-d, %Y")


def _title(row: EventRow) -> str:
    return row.title or f"(Details appear after the next sync: {row.record.key})"


def _reason(row: EventRow) -> str:
    return row.record.last_error or ""


class _EventFilter(QSortFilterProxyModel):
    """Filters by state and text. Text matches the title or the place."""

    def __init__(self) -> None:
        super().__init__()
        self.state = ALL
        self.text = ""
        self.source_id: str | None = None

    def change(self, **values: object) -> None:
        """Set filter values, then filter again."""
        self.beginFilterChange()
        for name, value in values.items():
            setattr(self, name, value)
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(  # noqa: N802
        self, source_row: int, source_parent: QModelIndex | QPersistentModelIndex
    ) -> bool:
        model = self.sourceModel()
        assert isinstance(model, RowsModel)  # noqa: S101 - set in this module.
        row: EventRow = model.rows[source_row]
        if self.source_id and row.record.source != self.source_id:
            return False
        if self.state == REFUSED and not row.record.failure_count:
            return False
        if self.state not in (ALL, REFUSED) and row.record.state.value != self.state:
            return False
        if self.text:
            haystack = f"{row.title or ''} {row.location or ''}".casefold()
            return self.text.casefold() in haystack
        return True


class EventsPage(Page):
    def __init__(self, controller: AppController) -> None:
        super().__init__("Events", scrolls=False)
        self._controller = controller

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search titles and places")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Search events")
        self.search.setMaximumWidth(260)
        self.state_picker = QComboBox()
        self.state_picker.setAccessibleName("Show events")
        self.state_picker.addItem("All events", ALL)
        self.state_picker.addItem("On your calendar", RecordState.SYNCED.value)
        self.state_picker.addItem("Refused by Google", REFUSED)
        self.state_picker.addItem("Deleted by you", RecordState.USER_DELETED.value)
        self.state_picker.addItem("Cross-posted copies", RecordState.DUPLICATE.value)
        self.state_picker.addItem("Removed", RecordState.REMOVED.value)
        self.count = label("", "Secondary", wrap=False)
        filters = QHBoxLayout()
        filters.setSpacing(8)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.state_picker)
        filters.addWidget(self.count)
        filters.addStretch(1)
        self.content.addLayout(filters)

        self.model = RowsModel[EventRow](
            [
                Column("Date", _date, lambda r: r.record.starts_at),
                Column("Event", _title),
                Column("Place", lambda r: r.location or ""),
                Column("Status", state_words),
                Column("Reason", _reason),
            ]
        )
        self.proxy = _EventFilter()
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(SORT_ROLE)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        configure_table(
            self.table, stretch=1, name="Remembered events", fixed={0: 130, 2: 180, 3: 150, 4: 120}
        )
        self.table_group = Group()
        self.table_group.add(self.table)
        self.content.addWidget(self.table_group, 1)

        self.empty = EmptyState(
            "calendar",
            "No events yet",
            "Events appear here once a sync has run. Use Preview on the Run page to see what "
            "would be added.",
        )
        self.content.addWidget(self.empty, 1)

        self.retry_button = button("Try Again", self.retry)
        self.retry_button.setToolTip("Clear the failure, so the next sync tries this event again.")
        self.back_button = button("Allow Back", self.allow_back)
        self.back_button.setToolTip("You deleted this event. Let the next sync add it again.")
        self.open_button = button("Open on Website", self.open_selected)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.hint = label("", "Secondary")
        actions.addWidget(self.hint, 1)
        actions.addWidget(self.retry_button)
        actions.addWidget(self.back_button)
        actions.addWidget(self.open_button)
        self.content.addLayout(actions)

        self.search.textChanged.connect(self._text_changed)
        self.state_picker.currentIndexChanged.connect(self._state_changed)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._update_actions())
        self._load_error: str | None = None
        controller.data_changed.connect(self.reload)
        self.reload()

    def show_state(self, state: str, source_id: str | None = None) -> None:
        """Jump to a state, for example when following a fix from the Overview."""
        index = self.state_picker.findData(state)
        self.state_picker.setCurrentIndex(max(index, 0))
        self.proxy.change(source_id=source_id)
        self._update_count()

    def on_shown(self) -> None:
        self.reload()

    def reload(self) -> None:
        if not self.isVisible() and self.model.rows:
            return  # Reloaded when shown. Loading thousands of rows unseen is wasted effort.
        try:
            rows = self._controller.console.events()
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            self._load_error = f"The event history can't be read: {exc}"
            rows = []
        else:
            self._load_error = None
        selected = {r.record.key for r in self._selected_rows()}
        self.model.set_rows(rows)
        has_rows = bool(rows)
        self.table_group.setVisible(has_rows)
        self.empty.setVisible(not has_rows)
        self.search.setEnabled(has_rows)
        self.state_picker.setEnabled(has_rows)
        self._restore_selection(selected)
        self._update_count()
        self._update_actions()

    def _restore_selection(self, keys: set[str]) -> None:
        if not keys:
            return
        for row in range(self.proxy.rowCount()):
            index = self.proxy.index(row, 0)
            item = index.data(Qt.ItemDataRole.UserRole)
            if isinstance(item, EventRow) and item.record.key in keys:
                self.table.selectRow(row)
                return

    def _text_changed(self, text: str) -> None:
        self.proxy.change(text=text.strip())
        self._update_count()

    def _state_changed(self) -> None:
        # Choosing what to show starts afresh, including any limit to the site a fix came from.
        self.proxy.change(state=str(self.state_picker.currentData()), source_id=None)
        self._update_count()

    def _update_count(self) -> None:
        shown = f"{self.proxy.rowCount():,} shown"
        if self.proxy.source_id:
            names = {c.source_id: c.name for c in self._controller.overview.sources}
            shown += f" from {names.get(self.proxy.source_id, self.proxy.source_id)}"
        self.count.setText(shown)

    def _selected_rows(self) -> list[EventRow]:
        rows: list[EventRow] = []
        for index in self.table.selectionModel().selectedRows():
            item = index.data(Qt.ItemDataRole.UserRole)
            if isinstance(item, EventRow):
                rows.append(item)
        return rows

    def _update_actions(self) -> None:
        rows = self._selected_rows()
        self.retry_button.setEnabled(any(r.record.failure_count for r in rows))
        self.back_button.setEnabled(any(r.record.state is RecordState.USER_DELETED for r in rows))
        self.open_button.setEnabled(any(is_web_url(r.url) for r in rows))
        if self._load_error:
            self.hint.setText(self._load_error)
        elif len(rows) == 1 and rows[0].record.last_error:
            self.hint.setText(rows[0].record.last_error)
        elif len(rows) == 1 and rows[0].record.state is RecordState.USER_DELETED:
            self.hint.setText("You deleted this from your calendar, so it won't be added again.")
        elif len(rows) == 1 and rows[0].record.state is RecordState.DUPLICATE:
            self.hint.setText(
                "Another group posted the same event, and that copy is on your calendar."
            )
        else:
            self.hint.setText("")

    def retry(self) -> None:
        if self._apply(
            self._controller.console.retry_event, lambda r: bool(r.record.failure_count)
        ):
            self.hint.setText("The next sync will try again.")

    def allow_back(self) -> None:
        if self._apply(
            self._controller.console.allow_back,
            lambda r: r.record.state is RecordState.USER_DELETED,
        ):
            self.hint.setText("The next sync will add this again.")

    def _apply(
        self, operation: Callable[[str, str], bool], wanted: Callable[[EventRow], bool]
    ) -> bool:
        worked = True
        try:
            for row in self._selected_rows():
                if wanted(row):
                    operation(row.record.source, row.record.key)
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            show_error(self, "That didn't work", str(exc))
            worked = False
        self.reload()
        return worked

    def open_selected(self) -> None:
        for row in self._selected_rows():
            if is_web_url(row.url):
                open_url(str(row.url))
                return
