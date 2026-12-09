"""Add, remove and configure sites. Changes are a private draft until Save."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QRadioButton,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from eventsync.config import SourceConfig
from eventsync.control import format as fmt
from eventsync.control.console import BusyError, SiteType
from eventsync.control.settings import ConfigConflictError, LoadedConfig
from eventsync.domain.errors import ConfigError, EventSyncError
from eventsync.gui.controller import AppController
from eventsync.gui.filter_editor import FilterEditor, make_evaluator
from eventsync.gui.schema_form import SchemaForm
from eventsync.gui.tasks import Task
from eventsync.gui.widgets import (
    EmptyState,
    Group,
    Page,
    Row,
    button,
    confirm,
    label,
    show_error,
)
from eventsync.sync.service import SyncReport

INTERVALS = (
    ("Every 30 minutes", timedelta(minutes=30)),
    ("Every hour", timedelta(hours=1)),
    ("Every 3 hours", timedelta(hours=3)),
    ("Every 6 hours", timedelta(hours=6)),
    ("Every 12 hours", timedelta(hours=12)),
    ("Every day", timedelta(days=1)),
)
HORIZONS = (
    ("1 month ahead", 30),
    ("3 months ahead", 90),
    ("6 months ahead", 180),
    ("1 year ahead", 365),
    ("2 years ahead", 730),
)


def _seconds(interval: timedelta) -> int:
    return int(interval.total_seconds())


def validation_message(error: ValidationError) -> str:
    first = error.errors()[0]
    where = ".".join(str(part) for part in first["loc"])
    message = str(first["msg"]).removeprefix("Value error, ")
    words = {
        "set exactly one of calendar_name or calendar_id": "Choose a calendar.",
        "String should match pattern": "Use lowercase letters, numbers and hyphens.",
    }
    for key, plain in words.items():
        if message.startswith(key):
            return plain
    return f"{where}: {message}" if where else message


def slugify(text: str) -> str:
    """Turn a name into a valid site id."""
    cleaned = "".join(c if c.isalnum() else "-" for c in text.casefold()).strip("-")
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned or "site"


class SiteEditor(QWidget):
    """Edits one site. Emits ``changed`` when the draft differs from what was loaded."""

    changed = Signal()

    def __init__(
        self,
        source: SourceConfig,
        site_type: SiteType | None,
        controller: AppController,
        *,
        on_save: Callable[[], None],
        on_revert: Callable[[], None],
        on_start_over: Callable[[str], None],
        on_remove: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._source = source
        self._controller = controller
        self._load_task: Task | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        # What to add. First, because it is the setting that matters most.
        self.filter_editor = FilterEditor(source.filter)
        self.filter_editor.load_button.clicked.connect(lambda _checked=False: self.load_events())
        self.tabs.addTab(self.filter_editor, "What to Add")

        # Schedule and site.
        general = QWidget()
        general_layout = QVBoxLayout(general)
        general_layout.setContentsMargins(4, 12, 4, 4)
        general_layout.setSpacing(12)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.enabled = QCheckBox("Sync this site")
        form.addRow("", self.enabled)
        self.interval = QComboBox()
        self.interval.setAccessibleName("How often to check")
        # Seconds, because Qt can't compare the timedeltas that it holds.
        for text, value in INTERVALS:
            self.interval.addItem(text, _seconds(value))
        if self.interval.findData(_seconds(source.interval)) < 0:
            # A value set by hand stays selectable, rather than being silently replaced.
            self.interval.addItem(
                fmt.interval_phrase(source.interval).capitalize(), _seconds(source.interval)
            )
        form.addRow("Check for changes:", self.interval)
        self.horizon = QComboBox()
        self.horizon.setAccessibleName("How far ahead to add")
        for text, days in HORIZONS:
            self.horizon.addItem(text, days)
        if self.horizon.findData(source.horizon_days) < 0:
            self.horizon.addItem(f"{source.horizon_days} days ahead", source.horizon_days)
        form.addRow("Add events up to:", self.horizon)
        general_layout.addLayout(form)
        self.options_form = SchemaForm(
            site_type.options_schema if site_type else {}, source.options
        )
        general_layout.addWidget(self.options_form)
        general_layout.addStretch(1)
        self.tabs.addTab(general, "Schedule")

        # Calendar.
        calendar = QWidget()
        calendar_layout = QVBoxLayout(calendar)
        calendar_layout.setContentsMargins(4, 12, 4, 4)
        calendar_layout.setSpacing(10)
        self.use_new = QRadioButton("Use a separate calendar (recommended)")
        self.calendar_name = QLineEdit()
        self.calendar_name.setAccessibleName("Calendar name")
        new_note = label(
            "You can hide it with one click, and eventsync can't touch your other calendars. "
            "Changing this name later doesn't rename a calendar that already exists.",
            "Secondary",
        )
        self.use_existing = QRadioButton("Use an existing calendar")
        self.calendar_id = QLineEdit()
        self.calendar_id.setAccessibleName("Calendar ID")
        self.calendar_id.setPlaceholderText("primary")
        existing_note = label(
            'Enter "primary" for your main calendar, or a calendar ID from Google Calendar\'s '
            "settings. This needs wider access, so you'll be asked to sign in again. Changing "
            "calendars later doesn't move events already added.",
            "Secondary",
        )
        for widget in (
            self.use_new, self.calendar_name, new_note,
            self.use_existing, self.calendar_id, existing_note,
        ):  # fmt: skip
            calendar_layout.addWidget(widget)
        removal_form = QFormLayout()
        self.on_removed = QComboBox()
        self.on_removed.setAccessibleName("When an event leaves the site")
        self.on_removed.addItem("Keep it on my calendar", "keep")
        self.on_removed.addItem("Remove it from my calendar", "delete")
        removal_form.addRow("When an event leaves the site:", self.on_removed)
        calendar_layout.addSpacing(6)
        calendar_layout.addLayout(removal_form)
        self.removal_note = label(
            "If more than 20% of upcoming events vanish at once, nothing is removed: that "
            "looks like a problem with the site rather than cancellations.",
            "Secondary",
        )
        calendar_layout.addWidget(self.removal_note)
        calendar_layout.addStretch(1)
        self.tabs.addTab(calendar, "Calendar")

        # Maintenance.
        maintenance = QWidget()
        maintenance_layout = QVBoxLayout(maintenance)
        maintenance_layout.setContentsMargins(4, 12, 4, 4)
        group = Group()
        self.start_over_button = button("Start Over…", lambda: on_start_over(source.id))
        group.add(
            Row(
                "Start over",
                "Forget what has been added for this site, then add everything again on the "
                "next sync. Existing calendar entries are left alone.",
                [self.start_over_button],
            )
        )
        self.remove_button = button("Remove Site…", lambda: on_remove(source.id))
        group.add(
            Row(
                "Remove this site",
                "Stop syncing it. Events already on your calendar stay there.",
                [self.remove_button],
            )
        )
        maintenance_layout.addWidget(group)
        maintenance_layout.addStretch(1)
        self.tabs.addTab(maintenance, "Maintenance")

        # Saving.
        self.error = label("", "Error")
        self.dirty_label = label("", "Secondary", wrap=False)
        self.revert_button = button("Revert", on_revert)
        self.save_button = button("Save", on_save, primary=True)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(self.error, 1)
        footer.addStretch(1)
        footer.addWidget(self.dirty_label)
        footer.addWidget(self.revert_button)
        footer.addWidget(self.save_button)
        layout.addLayout(footer)

        self._load(source)
        self._connect()
        self.update_state()

    def _load(self, source: SourceConfig) -> None:
        self.enabled.setChecked(source.enabled)
        self.interval.setCurrentIndex(self.interval.findData(_seconds(source.interval)))
        self.horizon.setCurrentIndex(self.horizon.findData(source.horizon_days))
        self.use_existing.setChecked(bool(source.calendar_id))
        self.use_new.setChecked(not source.calendar_id)
        self.calendar_name.setText(source.calendar_name or "")
        self.calendar_id.setText(source.calendar_id or "")
        self.on_removed.setCurrentIndex(self.on_removed.findData(source.on_removed))

    def _connect(self) -> None:
        self.enabled.toggled.connect(lambda _on: self.update_state())
        self.interval.currentIndexChanged.connect(lambda _i: self.update_state())
        self.horizon.currentIndexChanged.connect(lambda _i: self.update_state())
        self.use_new.toggled.connect(lambda _on: self.update_state())
        self.calendar_name.textChanged.connect(lambda _t: self.update_state())
        self.calendar_id.textChanged.connect(lambda _t: self.update_state())
        self.on_removed.currentIndexChanged.connect(lambda _i: self.update_state())
        self.options_form.changed.connect(self.update_state)
        self.filter_editor.changed.connect(self.update_state)

    @property
    def source_id(self) -> str:
        return self._source.id

    def draft_values(self) -> dict[str, Any]:
        values = self._source.model_dump()
        values.update(
            enabled=self.enabled.isChecked(),
            interval=timedelta(seconds=self.interval.currentData()),
            horizon_days=self.horizon.currentData(),
            on_removed=self.on_removed.currentData(),
            options=self.options_form.values(),
            filter=self.filter_editor.rules().model_dump(),
        )
        if self.use_new.isChecked():
            values.update(calendar_name=self.calendar_name.text().strip() or None, calendar_id=None)
        else:
            values.update(calendar_id=self.calendar_id.text().strip() or None, calendar_name=None)
        return values

    def draft(self) -> SourceConfig:
        """Raises ValidationError if the draft isn't usable."""
        return SourceConfig.model_validate(self.draft_values())

    def problem(self) -> str | None:
        if not self.filter_editor.is_valid():
            return "Fix the title pattern on the What to Add tab."
        try:
            draft = self.draft()
        except ValidationError as exc:
            return validation_message(exc)
        return self._controller.console.validate_site_options(draft)

    def is_dirty(self) -> bool:
        try:
            return self.draft() != self._source
        except ValidationError:
            return True

    def update_state(self) -> None:
        self.calendar_name.setEnabled(self.use_new.isChecked())
        self.calendar_id.setEnabled(self.use_existing.isChecked())
        self.removal_note.setVisible(self.on_removed.currentData() == "delete")
        dirty = self.is_dirty()
        problem = self.problem() if dirty else None
        self.error.setText(problem or "")
        self.error.setVisible(problem is not None)
        self.dirty_label.setText("Unsaved changes" if dirty and not problem else "")
        self.save_button.setEnabled(dirty and problem is None)
        self.revert_button.setEnabled(dirty)
        self.changed.emit()

    # Loading events, for the filter preview.

    def stop_loading(self) -> None:
        if self._load_task is not None:
            self._load_task.stop()

    def load_events(self) -> None:
        if self._load_task is not None:
            return
        console = self._controller.console
        self.filter_editor.set_loading(True)
        source = self._source

        def work(task: Task) -> tuple[SyncReport, dict[str, Any]]:
            report = console.preview(source.id, should_stop=task.should_stop)
            return report, console.records_for_preview(source.id)

        def done(result: tuple[SyncReport, dict[str, Any]]) -> None:
            report, records = result
            self.filter_editor.set_loading(False)
            self.filter_editor.set_snapshot(
                report.snapshot,
                make_evaluator(
                    report.snapshot,
                    records,
                    source,
                    console.filter_preview,
                ),
            )

        def failed(error: Exception) -> None:
            self.filter_editor.set_loading(False, str(error))

        def finished() -> None:
            task, self._load_task = self._load_task, None
            if task is not None:
                task.deleteLater()

        self._load_task = Task(
            work, on_done=done, on_error=failed, on_finished=finished, parent=self
        )
        self._load_task.start()


class AddSiteDialog(QDialog):
    def __init__(
        self,
        site_types: list[SiteType],
        existing: set[str],
        parent: QWidget,
        *,
        check_options: Callable[[SourceConfig], str | None] = lambda _source: None,
    ) -> None:
        super().__init__(parent)
        self._check_options = check_options
        self.setWindowTitle("Add a Site")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(480)
        self._existing = existing
        self._types = {t.name: t for t in site_types}
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.addWidget(label("Add a Site", "SectionTitle"))
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.kind = QComboBox()
        self.kind.setAccessibleName("Kind of site")
        for site_type in site_types:
            self.kind.addItem(site_type.title, site_type.name)
        form.addRow("Kind of site:", self.kind)
        self.name = QLineEdit()
        self.name.setAccessibleName("Calendar name")
        self.name.setPlaceholderText("For example, Stanford Events")
        form.addRow("Calendar name:", self.name)
        layout.addLayout(form)
        self.options_holder = QVBoxLayout()
        layout.addLayout(self.options_holder)
        self.options_form: SchemaForm | None = None
        self.error = label("", "Error")
        self.error.hide()
        layout.addWidget(self.error)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok
        )
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok.setText("Add Site")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.kind.currentIndexChanged.connect(lambda _i: self._rebuild_options())
        self.name.textChanged.connect(lambda _t: self._validate())
        self._rebuild_options()

    def _rebuild_options(self) -> None:
        if self.options_form is not None:
            self.options_holder.removeWidget(self.options_form)
            self.options_form.deleteLater()
        site_type = self._types.get(str(self.kind.currentData()))
        self.options_form = SchemaForm(site_type.options_schema if site_type else {}, {})
        self.options_form.changed.connect(self._validate)
        self.options_holder.addWidget(self.options_form)
        self._validate()

    def source(self) -> SourceConfig:
        """Raises ValidationError if incomplete."""
        name = self.name.text().strip()
        base = slugify(name)
        candidate = base
        suffix = 2
        while candidate in self._existing:
            candidate = f"{base}-{suffix}"
            suffix += 1
        assert self.options_form is not None  # noqa: S101 - built in the constructor.
        return SourceConfig(
            id=candidate,
            type=str(self.kind.currentData()),
            calendar_name=name or None,
            options=self.options_form.values(),
        )

    def _options_problem(self, source: SourceConfig) -> str | None:
        """Empty until there is an address at all: no need to scold an unfinished form."""
        problem = self._check_options(source)
        if problem and not any(str(value).strip() for value in source.options.values()):
            return ""
        return problem

    def _validate(self) -> None:
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        problem: str | None = None
        if not self.name.text().strip():
            problem = ""
        else:
            try:
                problem = self._options_problem(self.source())
            except ValidationError as exc:
                problem = validation_message(exc)
        self.error.setText(problem or "")
        self.error.setVisible(bool(problem))
        ok.setEnabled(problem is None)


class SitesPage(Page):
    def __init__(self, controller: AppController, *, parent_window: QWidget | None = None) -> None:
        super().__init__("Sites", scrolls=False)
        self._controller = controller
        self._window = parent_window
        self._loaded: LoadedConfig | None = None
        self._editor: SiteEditor | None = None
        self._selected: str | None = None
        self._writing = False

        self.add_button = button("Add Site…", self.add_site)
        self.header.addWidget(self.add_button)

        self.columns = QHBoxLayout()
        self.columns.setSpacing(16)
        self.site_list = QListWidget()
        self.site_list.setObjectName("SiteList")
        self.site_list.setAccessibleName("Sites")
        self.site_list.setFixedWidth(170)
        self.site_list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list_group = Group()
        self.list_group.add(self.site_list)
        self.list_group.setFixedWidth(172)
        self.columns.addWidget(self.list_group)
        self.editor_stack = QStackedWidget()
        self.columns.addWidget(self.editor_stack, 1)
        self.content.addLayout(self.columns, 1)

        self.empty = EmptyState(
            "globe",
            "No sites yet",
            "Add a site to choose where events come from.",
        )
        self.editor_stack.addWidget(self.empty)

        self.site_list.currentItemChanged.connect(self._selection_changed)
        controller.settings_changed.connect(self.settings_saved_elsewhere)
        self.reload()

    def on_shown(self) -> None:
        if not self.has_unsaved_changes():
            self.reload()

    def has_unsaved_changes(self) -> bool:
        return self._editor is not None and self._editor.is_dirty()

    def confirm_leave(self) -> bool:
        """Offer to keep or discard unsaved changes. False means stay here."""
        if not self.has_unsaved_changes():
            return True
        if not confirm(
            self,
            "Discard your unsaved changes?",
            "Your changes to this site haven't been saved.",
            "Discard Changes",
            destructive=True,
        ):
            return False
        # Really discard them, or they would be waiting when the person came back.
        self._build_editor(self._selected)
        return True

    def settings_saved_elsewhere(self) -> None:
        """Another part of this app saved. A draft stays, and needs no false conflict."""
        if self._writing:
            return
        if not self.has_unsaved_changes():
            self.reload()
            return
        with contextlib.suppress(ConfigError):
            self._loaded = self._controller.console.load_settings()

    def reload(self) -> None:
        try:
            self._loaded = self._controller.console.load_settings()
        except ConfigError as exc:
            self._loaded = None
            self._show_config_problem(str(exc))
            return
        self._fill_list()

    def _show_config_problem(self, message: str) -> None:
        self.site_list.blockSignals(True)
        self.site_list.clear()
        self.site_list.blockSignals(False)
        self._set_editor(None)
        self.add_button.setEnabled(False)
        missing = not self._controller.console.settings.exists
        self.empty.set_text(
            "Not set up yet" if missing else "The settings file has a problem",
            "Run the Setup Assistant to begin." if missing else message,
        )

    def _fill_list(self) -> None:
        assert self._loaded is not None  # noqa: S101 - the caller checked.
        self.add_button.setEnabled(True)
        sources = self._loaded.config.sources
        wanted = self._selected
        self.site_list.blockSignals(True)
        self.site_list.clear()
        for source in sources:
            item = QListWidgetItem(source.calendar_name or source.id)
            item.setData(Qt.ItemDataRole.UserRole, source.id)
            self.site_list.addItem(item)
        self.site_list.blockSignals(False)
        # With one site, the list would only take space from the editor.
        self.list_group.setVisible(len(sources) > 1)
        ids = [s.id for s in sources]
        if wanted not in ids:
            wanted = ids[0] if ids else None
        self.select_site(wanted, force=True)

    def select_site(self, source_id: str | None, *, force: bool = False) -> None:
        if not force and source_id == self._selected:
            return
        self._selected = source_id
        self.site_list.blockSignals(True)
        for row in range(self.site_list.count()):
            item = self.site_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == source_id:
                self.site_list.setCurrentRow(row)
        self.site_list.blockSignals(False)
        self._build_editor(source_id)

    def _selection_changed(
        self, current: QListWidgetItem | None, previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            return
        source_id = current.data(Qt.ItemDataRole.UserRole)
        if source_id == self._selected:
            return
        if not self.confirm_leave():
            self.site_list.blockSignals(True)
            if previous is not None:
                self.site_list.setCurrentItem(previous)
            self.site_list.blockSignals(False)
            return
        self.select_site(source_id)

    def _build_editor(self, source_id: str | None) -> None:
        if self._loaded is None or source_id is None:
            self._set_editor(None)
            return
        source = next(s for s in self._loaded.config.sources if s.id == source_id)
        same_site = self._editor is not None and self._editor.source_id == source_id
        tab = self._editor.tabs.currentIndex() if self._editor is not None and same_site else 0
        types = {t.name: t for t in self._controller.console.site_types()}
        editor = SiteEditor(
            source,
            types.get(source.type),
            self._controller,
            on_save=self.save,
            on_revert=self.revert,
            on_start_over=self.start_over,
            on_remove=self.remove_site,
        )
        editor.tabs.setCurrentIndex(tab)  # Saving shouldn't send anyone back to the first tab.
        self._set_editor(editor)

    def _set_editor(self, editor: SiteEditor | None) -> None:
        if self._editor is not None:
            self._editor.stop_loading()
            self.editor_stack.removeWidget(self._editor)
            self._editor.deleteLater()
        self._editor = editor
        if editor is not None:
            self.editor_stack.addWidget(editor)
            self.editor_stack.setCurrentWidget(editor)
        else:
            self.editor_stack.setCurrentWidget(self.empty)

    @property
    def editor(self) -> SiteEditor | None:
        return self._editor

    # Commands.

    def save(self) -> None:
        if self._editor is None or self._loaded is None:
            return
        try:
            draft = self._editor.draft()
        except ValidationError as exc:
            show_error(self, "That can't be saved", validation_message(exc))
            return
        self._write(lambda stamp: self._controller.console.save_site(draft, stamp=stamp))

    def _write(self, change: Callable[[str], LoadedConfig]) -> bool:
        assert self._loaded is not None  # noqa: S101 - the callers checked.
        try:
            self._loaded = change(self._loaded.stamp)
        except ConfigConflictError:
            show_error(
                self,
                "The settings file changed",
                "Something else changed the settings file while you were editing. Your edit "
                "wasn't saved, so nothing has been overwritten. Revert to see the latest "
                "settings, then make your change again.",
            )
            return False
        except (ConfigError, OSError) as exc:
            show_error(self, "That can't be saved", str(exc))
            return False
        self._fill_list()
        self._writing = True
        try:
            self._controller.settings_changed.emit()
        finally:
            self._writing = False
        self._controller.refresh()
        return True

    def revert(self) -> None:
        self.reload()

    def add_site(self) -> None:
        if self._loaded is None:
            return
        if not self.confirm_leave():
            return
        existing = {s.id for s in self._loaded.config.sources}
        console = self._controller.console
        dialog = AddSiteDialog(
            console.site_types(), existing, self, check_options=console.validate_site_options
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        source = dialog.source()
        if self._write(
            lambda stamp: self._controller.console.settings.add_source(source, stamp=stamp)
        ):
            self.select_site(source.id, force=True)

    def start_over(self, source_id: str) -> None:
        if not confirm(
            self,
            "Start over with this site?",
            "eventsync forgets what it has added, then adds everything again on the next sync. "
            "A separate calendar is created afresh. Your existing calendar entries are not "
            "deleted, so if the old calendar is still there, delete it in Google Calendar first.",
            "Start Over",
            destructive=True,
        ):
            return
        try:
            self._controller.console.forget_source(source_id)
        except BusyError:
            show_error(self, "A sync is running", "Try again when it has finished.")
        except EventSyncError as exc:
            show_error(self, "That didn't work", str(exc))
        self._controller.data_changed.emit()
        self._controller.refresh()

    def remove_site(self, source_id: str) -> None:
        if not confirm(
            self,
            "Remove this site?",
            "It stops syncing. Events already on your calendar stay there, and its history is "
            "kept in case you add it again.",
            "Remove Site",
            destructive=True,
        ):
            return
        self._selected = None
        self._write(
            lambda stamp: self._controller.console.settings.remove_source(source_id, stamp=stamp)
        )
