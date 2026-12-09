"""Decide what gets added, seeing the effect at once on the real list of events."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from PySide6.QtCore import QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from eventsync import config as config_module
from eventsync.config import FilterConfig, SourceConfig
from eventsync.control import format as fmt
from eventsync.control.filter_preview import Decision, FilterPreview, PreviewRow, facet_values
from eventsync.domain.models import EventRecord, SourceSnapshot
from eventsync.gui.widgets import Column, Group, RowsModel, button, configure_table, label

_DEBOUNCE_MS = 200
INCLUDE = "Only these"
EXCLUDE = "Never"


def facet_title(name: str) -> str:
    return name.replace("_", " ").capitalize()


def _folded(values: list[str]) -> set[str]:
    return {value.casefold() for value in values}


class FilterEditor(QWidget):
    """Edits a ``FilterConfig``. Shows counts once events have been supplied."""

    changed = Signal()

    def __init__(
        self,
        rules: FilterConfig,
        *,
        evaluate: Callable[[FilterConfig], FilterPreview] | None = None,
    ) -> None:
        super().__init__()
        self._include = {k: list(v) for k, v in rules.include.items()}
        self._exclude = {k: list(v) for k, v in rules.exclude.items()}
        self._evaluate = evaluate
        self._snapshot: SourceSnapshot | None = None
        self._facets: dict[str, list[tuple[str, int]]] = {}
        self._updating = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(10)

        self.summary = label("", "SectionTitle")
        self.note = label("", "Secondary")
        self.load_button = button("Load Events")
        self.load_button.setToolTip("Reads the current events from the website. Writes nothing.")
        summary_row = QHBoxLayout()
        summary_text = QVBoxLayout()
        summary_text.setSpacing(2)
        summary_text.addWidget(self.summary)
        summary_text.addWidget(self.note)
        summary_row.addLayout(summary_text, 1)
        summary_row.addWidget(self.load_button)
        outer.addLayout(summary_row)

        columns = QHBoxLayout()
        columns.setSpacing(12)

        # Left: the categories and rules.
        left = QVBoxLayout()
        left.setSpacing(6)
        self.facet_picker = QComboBox()
        self.facet_picker.setAccessibleName("Category")
        self.value_search = QLineEdit()
        self.value_search.setPlaceholderText("Search")
        self.value_search.setClearButtonEnabled(True)
        self.value_search.setAccessibleName("Search values")
        pick_row = QHBoxLayout()
        pick_row.addWidget(self.facet_picker)
        pick_row.addWidget(self.value_search, 1)
        left.addLayout(pick_row)

        self.values_model = RowsModel[tuple[str, int, str]](
            [
                Column("Value", lambda r: r[0]),
                Column("Events", lambda r: r[1] if r[1] else ""),
                Column("Rule", lambda r: r[2]),
            ]
        )
        self.values_proxy = QSortFilterProxyModel()
        self.values_proxy.setSourceModel(self.values_model)
        self.values_proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.values_proxy.setFilterKeyColumn(0)
        self.values_table = QTableView()
        self.values_table.setModel(self.values_proxy)
        self.values_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        configure_table(self.values_table, stretch=0, name="Category values", fixed={1: 56, 2: 76})
        values_group = Group()
        values_group.add(self.values_table)
        left.addWidget(values_group, 1)

        self.only_button = button("Only These", lambda: self._set_rule(INCLUDE))
        self.only_button.setToolTip("Add only events with one of the selected values.")
        self.never_button = button("Never", lambda: self._set_rule(EXCLUDE))
        self.never_button.setToolTip("Never add events with any of the selected values.")
        self.clear_button = button("Clear", lambda: self._set_rule(""))
        self.clear_button.setToolTip("Remove the rule from the selected values.")
        rule_buttons = QHBoxLayout()
        rule_buttons.setSpacing(6)
        rule_buttons.addWidget(self.only_button)
        rule_buttons.addWidget(self.never_button)
        rule_buttons.addWidget(self.clear_button)
        rule_buttons.addStretch(1)
        left.addLayout(rule_buttons)

        left.addWidget(label("Never add titles matching (one per line):", "Secondary"))
        self.patterns = QPlainTextEdit("\n".join(rules.title_exclude))
        self.patterns.setAccessibleName("Title patterns to exclude")
        self.patterns.setPlaceholderText("^Open Rec\nPractice$")
        self.patterns.setFixedHeight(64)
        self.patterns.setTabChangesFocus(True)
        left.addWidget(self.patterns)
        self.pattern_error = label("", "Error")
        self.pattern_error.hide()
        left.addWidget(self.pattern_error)
        columns.addLayout(left, 1)

        # Right: the effect.
        right = QVBoxLayout()
        right.setSpacing(6)
        self.decision_picker = QComboBox()
        self.decision_picker.setAccessibleName("Show events")
        self.decision_picker.addItem("All events", None)
        for decision in Decision:
            self.decision_picker.addItem(decision.value, decision)
        self.event_search = QLineEdit()
        self.event_search.setPlaceholderText("Search titles")
        self.event_search.setClearButtonEnabled(True)
        self.event_search.setAccessibleName("Search titles")
        event_tools = QHBoxLayout()
        event_tools.addWidget(self.decision_picker)
        event_tools.addWidget(self.event_search, 1)
        right.addLayout(event_tools)
        self.events_model = RowsModel[PreviewRow](
            [
                Column("Event", lambda r: r.event.title),
                Column("Result", lambda r: r.decision.value),
            ]
        )
        self.events_proxy = QSortFilterProxyModel()
        self.events_proxy.setSourceModel(self.events_model)
        self.events_proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.events_proxy.setFilterKeyColumn(0)
        self.result_proxy = QSortFilterProxyModel()
        self.result_proxy.setSourceModel(self.events_proxy)
        self.result_proxy.setFilterKeyColumn(1)
        self.events_table = QTableView()
        self.events_table.setModel(self.result_proxy)
        configure_table(self.events_table, stretch=0, name="Effect on events", fixed={1: 130})
        events_group = Group()
        events_group.add(self.events_table)
        right.addWidget(events_group, 1)
        columns.addLayout(right, 1)
        outer.addLayout(columns, 1)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(_DEBOUNCE_MS)
        self._debounce.timeout.connect(self.refresh_preview)

        self.facet_picker.currentIndexChanged.connect(lambda _i: self._show_values())
        self.value_search.textChanged.connect(self.values_proxy.setFilterFixedString)
        self.event_search.textChanged.connect(self.events_proxy.setFilterFixedString)
        self.decision_picker.currentIndexChanged.connect(lambda _i: self._filter_decisions())
        self.patterns.textChanged.connect(self._patterns_changed)
        self.values_table.selectionModel().selectionChanged.connect(
            lambda *_: self._update_rule_buttons()
        )

        self._refill_facets()
        self._update_rule_buttons()
        self._show_summary(None)

    # The rules.

    def rules(self) -> FilterConfig:
        return FilterConfig(
            include={k: list(v) for k, v in self._include.items() if v},
            exclude={k: list(v) for k, v in self._exclude.items() if v},
            title_exclude=[
                line.strip() for line in self.patterns.toPlainText().splitlines() if line.strip()
            ],
        )

    def is_valid(self) -> bool:
        return self._pattern_problem() is None

    def _pattern_problem(self) -> str | None:
        lines = [line.strip() for line in self.patterns.toPlainText().splitlines() if line.strip()]
        try:
            config_module.FilterConfig(title_exclude=lines)
        except ValueError as exc:
            errors = getattr(exc, "errors", None)
            message = errors()[0]["msg"] if errors else str(exc)
            return str(message).removeprefix("Value error, ")
        return None

    def _patterns_changed(self) -> None:
        problem = self._pattern_problem()
        self.pattern_error.setText(problem or "")
        self.pattern_error.setVisible(problem is not None)
        self._rules_changed()

    def _rule_for(self, facet: str, value: str) -> str:
        folded = value.casefold()
        if folded in _folded(self._exclude.get(facet, [])):
            return EXCLUDE
        if folded in _folded(self._include.get(facet, [])):
            return INCLUDE
        return ""

    def _set_rule(self, rule: str) -> None:
        facet = self.facet_picker.currentData()
        if not isinstance(facet, str):
            return
        selected = {
            index.siblingAtColumn(0).data(Qt.ItemDataRole.DisplayRole)
            for index in self.values_table.selectionModel().selectedRows()
        }
        for value in selected:
            self._remove(self._include, facet, value)
            self._remove(self._exclude, facet, value)
            if rule == INCLUDE:
                self._include.setdefault(facet, []).append(value)
            elif rule == EXCLUDE:
                self._exclude.setdefault(facet, []).append(value)
        self._show_values(keep_selection=selected)
        self._rules_changed()

    @staticmethod
    def _remove(rules: dict[str, list[str]], facet: str, value: str) -> None:
        folded = value.casefold()
        if facet in rules:
            rules[facet] = [v for v in rules[facet] if v.casefold() != folded]
            if not rules[facet]:
                del rules[facet]

    def _rules_changed(self) -> None:
        self._debounce.start()
        self.changed.emit()

    # The events.

    def set_snapshot(
        self, snapshot: SourceSnapshot, evaluate: Callable[[FilterConfig], FilterPreview]
    ) -> None:
        self._snapshot = snapshot
        self._evaluate = evaluate
        self._facets = facet_values(snapshot)
        self._refill_facets()
        self.refresh_preview()

    def set_loading(self, loading: bool, message: str = "") -> None:
        self.load_button.setEnabled(not loading)
        if loading:
            self.summary.setText("Reading events from the website…")
            self.note.setText("This can take a minute. It changes nothing.")
        elif message:
            self.summary.setText("The events couldn't be read")
            self.note.setText(message)

    def _refill_facets(self) -> None:
        names = sorted(set(self._facets) | set(self._include) | set(self._exclude))
        current = self.facet_picker.currentData()
        self.facet_picker.blockSignals(True)
        self.facet_picker.clear()
        for name in names:
            self.facet_picker.addItem(facet_title(name), name)
        # Event type is the most useful place to begin, on any site that has one.
        preferred = (
            current if current in names else ("event_type" if "event_type" in names else None)
        )
        if preferred is not None:
            self.facet_picker.setCurrentIndex(self.facet_picker.findData(preferred))
        self.facet_picker.setEnabled(bool(names))
        self.facet_picker.blockSignals(False)
        self._show_values()

    def _show_values(self, keep_selection: set[str] | None = None) -> None:
        facet = self.facet_picker.currentData()
        if not isinstance(facet, str):
            self.values_model.set_rows([])
            return
        counted = dict(self._facets.get(facet, []))
        # Rules for values no longer on the site still appear, so they can be removed.
        for rules in (self._include, self._exclude):
            for value in rules.get(facet, []):
                if not any(value.casefold() == known.casefold() for known in counted):
                    counted[value] = 0
        ordered = sorted(counted.items(), key=lambda item: (-item[1], item[0].casefold()))
        self.values_model.set_rows(
            [(value, count, self._rule_for(facet, value)) for value, count in ordered]
        )
        if keep_selection:
            selection = self.values_table.selectionModel()
            for row in range(self.values_proxy.rowCount()):
                index = self.values_proxy.index(row, 0)
                if index.data(Qt.ItemDataRole.DisplayRole) in keep_selection:
                    selection.select(
                        index,
                        selection.SelectionFlag.Select | selection.SelectionFlag.Rows,
                    )
        self._update_rule_buttons()

    def _update_rule_buttons(self) -> None:
        any_selected = self.values_table.selectionModel().hasSelection()
        for widget in (self.only_button, self.never_button, self.clear_button):
            widget.setEnabled(any_selected)

    def refresh_preview(self) -> None:
        if self._snapshot is None or self._evaluate is None or not self.is_valid():
            if self._snapshot is None:
                self._show_summary(None)
            return
        preview = self._evaluate(self.rules())
        self.events_model.set_rows(list(preview.rows))
        self._show_summary(preview)

    def _filter_decisions(self) -> None:
        decision = self.decision_picker.currentData()
        self.result_proxy.setFilterFixedString(decision.value if decision else "")

    def _show_summary(self, preview: FilterPreview | None) -> None:
        if preview is None:
            self.summary.setText("See the effect of your choices")
            self.note.setText(
                "Load the current events to see how many each choice affects. Rules apply "
                "the next time events are added."
            )
            return
        add = preview.count(Decision.ADD)
        hidden = preview.count(Decision.HIDDEN)
        self.summary.setText(f"{fmt.plural(add, 'event')} will be added · {hidden:,} filtered out")
        copies = fmt.plural(
            preview.count(Decision.COPY), "cross-posted copy", "cross-posted copies"
        )
        notes = [f"{preview.count(Decision.ON_CALENDAR):,} already on your calendar, {copies}."]
        if preview.kept_though_filtered:
            notes.append(
                f"{fmt.plural(preview.kept_though_filtered, 'event')} already on your calendar "
                "would now be filtered out, but will stay: filters only affect new events."
            )
        self.note.setText(" ".join(notes))


def make_evaluator(
    snapshot: SourceSnapshot,
    records: Mapping[str, EventRecord],
    source: SourceConfig,
    evaluate: Callable[..., FilterPreview],
) -> Callable[[FilterConfig], FilterPreview]:
    """Bind a list of events to a preview function, leaving the rules to vary."""

    def run(rules: FilterConfig) -> FilterPreview:
        return evaluate(snapshot, source.model_copy(update={"filter": rules}), dict(records))

    return run
