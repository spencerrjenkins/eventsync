"""Editing sites: drafts, saving, conflicts, and leaving with unsaved changes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication, QDialogButtonBox
from pytestqt.qtbot import QtBot

from eventsync.config import FilterConfig, SourceConfig
from eventsync.control.filter_preview import evaluate
from eventsync.domain.models import SourceSnapshot
from eventsync.gui.filter_editor import FilterEditor
from eventsync.gui.main_window import MainWindow
from eventsync.gui.pages.sites import AddSiteDialog, SiteEditor, slugify, validation_message
from eventsync.gui.schema_form import SchemaForm
from tests.builders import NOW, SOURCE, event
from tests.gui.conftest import Dialogs, Home, WindowFactory

TWO_SITES = """
[[sources]]
id = "one"
type = "livewhale"
calendar_name = "One"
[sources.options]
base_url = "https://one.example.edu"

[[sources]]
id = "two"
type = "livewhale"
calendar_name = "Two"
[sources.options]
base_url = "https://two.example.edu"
"""


def open_sites(make_window: WindowFactory) -> tuple[MainWindow, SiteEditor]:
    window = make_window()
    window.show_page(window.sites_page)
    assert window.sites_page.editor is not None
    return window, window.sites_page.editor


class TestDrafts:
    def test_opening_a_site_changes_nothing(self, home: Home, make_window: WindowFactory) -> None:
        """Regression: defaults written into the draft made every site look edited."""
        home.configure()
        before = home.paths.config_file.read_text()
        _window, editor = open_sites(make_window)
        assert not editor.is_dirty()
        assert not editor.save_button.isEnabled()
        assert not editor.revert_button.isEnabled()
        assert home.paths.config_file.read_text() == before

    def test_an_edit_is_private_until_saved(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        before = home.paths.config_file.read_text()
        _window, editor = open_sites(make_window)
        editor.calendar_name.setText("Renamed")
        assert editor.is_dirty()
        assert editor.dirty_label.text() == "Unsaved changes"
        assert home.paths.config_file.read_text() == before

    def test_saving_keeps_comments_and_changes_what_was_edited(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        window, editor = open_sites(make_window)
        editor.calendar_name.setText("Renamed")
        editor.interval.setCurrentIndex(editor.interval.findData(12 * 3600))
        editor.save_button.click()
        text = home.paths.config_file.read_text()
        assert 'calendar_name = "Renamed"' in text
        assert "# eventsync configuration." in text
        assert "# A dedicated calendar you can toggle" in text
        loaded = home.console.load_settings().config.sources[0]
        assert loaded.interval == timedelta(hours=12)
        assert not window.sites_page.has_unsaved_changes()

    def test_revert_returns_to_the_saved_values(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        window, editor = open_sites(make_window)
        editor.calendar_name.setText("Renamed")
        editor.revert_button.click()
        current = window.sites_page.editor
        assert current is not None
        assert current.calendar_name.text() == "UC Berkeley Events"
        assert not current.is_dirty()

    def test_a_blank_calendar_name_cannot_be_saved(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        _window, editor = open_sites(make_window)
        editor.calendar_name.setText("  ")
        assert editor.error.text() == "Choose a calendar."
        assert not editor.save_button.isEnabled()

    def test_a_bad_website_address_cannot_be_saved(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        _window, editor = open_sites(make_window)
        field = editor.options_form._fields["base_url"]
        field.setText("not a url")  # type: ignore[attr-defined]
        assert editor.error.text()
        assert not editor.save_button.isEnabled()

    def test_a_bad_title_pattern_cannot_be_saved(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        _window, editor = open_sites(make_window)
        editor.filter_editor.patterns.setPlainText("(unclosed")
        assert "pattern" in editor.error.text()
        assert not editor.save_button.isEnabled()

    def test_the_removal_warning_only_shows_when_it_applies(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        _window, editor = open_sites(make_window)
        assert editor.removal_note.isHidden()
        editor.on_removed.setCurrentIndex(editor.on_removed.findData("delete"))
        assert not editor.removal_note.isHidden()

    def test_switching_to_an_existing_calendar(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        _window, editor = open_sites(make_window)
        editor.use_existing.setChecked(True)
        assert not editor.calendar_name.isEnabled()
        assert editor.error.text() == "Choose a calendar."
        editor.calendar_id.setText("primary")
        editor.save_button.click()
        saved = home.console.load_settings().config
        assert saved.sources[0].calendar_id == "primary"
        assert saved.sources[0].calendar_name is None
        assert len(saved.required_scopes()) > 0

    def test_a_hand_set_interval_is_kept_rather_than_replaced(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure(home_text().replace('interval = "6h"', 'interval = "47m"'))
        _window, editor = open_sites(make_window)
        assert editor.draft().interval == timedelta(minutes=47)
        assert not editor.is_dirty()

    def test_the_choices_are_never_listed_twice(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        """Regression: Qt can't compare timedeltas, so the saved interval appeared twice."""
        home.configure()
        _window, editor = open_sites(make_window)
        for combo in (editor.interval, editor.horizon, editor.on_removed):
            texts = [combo.itemText(i) for i in range(combo.count())]
            assert len(texts) == len(set(texts)), texts
        assert editor.interval.currentText() == "Every 6 hours"


def home_text() -> str:
    from eventsync.config import SAMPLE_CONFIG  # noqa: PLC0415

    return SAMPLE_CONFIG


class TestLeaving:
    def test_discarding_really_discards(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        """Regression: after Discard, the draft was still there on coming back."""
        home.configure()
        window, editor = open_sites(make_window)
        editor.calendar_name.setText("Renamed")
        window.show_page(window.overview_page)
        assert window.stack.currentWidget() is window.overview_page
        assert dialogs.confirmations[0][2] == "Discard Changes"
        window.show_page(window.sites_page)
        current = window.sites_page.editor
        assert current is not None
        assert current.calendar_name.text() == "UC Berkeley Events"
        assert len(dialogs.confirmations) == 1

    def test_staying_keeps_the_draft_and_the_page(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        home.configure()
        window, editor = open_sites(make_window)
        editor.calendar_name.setText("Renamed")
        dialogs.answer = False
        window.show_page(window.overview_page)
        assert window.stack.currentWidget() is window.sites_page
        assert window.sidebar.currentRow() == window.pages.index(window.sites_page)
        assert editor.calendar_name.text() == "Renamed"

    def test_changing_site_with_a_draft_asks_and_can_stay(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        home.configure(TWO_SITES)
        window, editor = open_sites(make_window)
        page = window.sites_page
        assert not page.list_group.isHidden()
        editor.calendar_name.setText("Renamed")
        dialogs.answer = False
        page.site_list.setCurrentRow(1)
        assert page.site_list.currentRow() == 0
        assert page.editor is editor
        dialogs.answer = True
        page.site_list.setCurrentRow(1)
        assert page.editor is not None
        assert page.editor.source_id == "two"

    def test_a_single_site_needs_no_list(self, home: Home, make_window: WindowFactory) -> None:
        home.configure()
        window, _editor = open_sites(make_window)
        assert window.sites_page.list_group.isHidden()


class TestConflicts:
    def test_an_outside_edit_is_never_overwritten(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        home.configure()
        window, editor = open_sites(make_window)
        editor.calendar_name.setText("From the app")
        outside = home.paths.config_file.read_text().replace(
            "horizon_days = 365", "horizon_days = 90"
        )
        home.paths.config_file.write_text(outside)
        editor.save_button.click()
        assert dialogs.errors[0][0] == "The settings file changed"
        assert home.paths.config_file.read_text() == outside
        assert window.sites_page.has_unsaved_changes()

    def test_a_config_broken_outside_the_app_is_reported(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure("[[broken")
        window = make_window()
        window.show_page(window.sites_page)
        assert window.sites_page.editor is None
        assert not window.sites_page.add_button.isEnabled()

    def test_no_config_yet_points_to_setup(self, make_window: WindowFactory) -> None:
        window = make_window()
        window.show_page(window.sites_page)
        assert not window.sites_page.add_button.isEnabled()


class TestAddAndRemove:
    def test_add_dialog_needs_a_name_and_an_address(self, home: Home, qtbot: QtBot) -> None:
        dialog = AddSiteDialog(home.console.site_types(), {"berkeley"}, None)  # type: ignore[arg-type]
        qtbot.addWidget(dialog)
        add = dialog.buttons.button(QDialogButtonBox.StandardButton.Ok)
        assert not add.isEnabled()
        dialog.name.setText("Stanford Events")
        assert dialog.options_form is not None
        field = dialog.options_form._fields["base_url"]
        field.setText("https://events.stanford.edu")  # type: ignore[attr-defined]
        assert add.isEnabled()
        assert dialog.source().id == "stanford-events"

    def test_ids_never_collide(self, home: Home, qtbot: QtBot) -> None:
        dialog = AddSiteDialog(home.console.site_types(), {"a", "a-2"}, None)  # type: ignore[arg-type]
        qtbot.addWidget(dialog)
        dialog.name.setText("A")
        assert dialog.options_form is not None
        dialog.options_form._fields["base_url"].setText("https://a.edu")  # type: ignore[attr-defined]
        assert dialog.source().id == "a-3"

    def test_adding_saves_and_selects_the_new_site(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home.configure()
        window, _editor = open_sites(make_window)
        page = window.sites_page

        def fill_and_accept(dialog: AddSiteDialog) -> int:
            dialog.name.setText("Stanford")
            assert dialog.options_form is not None
            field = dialog.options_form._fields["base_url"]
            field.setText("https://events.stanford.edu")  # type: ignore[attr-defined]
            return AddSiteDialog.DialogCode.Accepted.value

        monkeypatch.setattr(AddSiteDialog, "exec", fill_and_accept)
        page.add_button.click()
        ids = [s.id for s in home.console.load_settings().config.sources]
        assert ids == ["berkeley", "stanford"]
        assert page.editor is not None
        assert page.editor.source_id == "stanford"
        assert not page.list_group.isHidden()

    def test_cancelling_add_changes_nothing(
        self, home: Home, make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home.configure()
        before = home.paths.config_file.read_text()
        window, _editor = open_sites(make_window)
        monkeypatch.setattr(AddSiteDialog, "exec", lambda _d: 0)
        window.sites_page.add_button.click()
        assert home.paths.config_file.read_text() == before

    def test_removing_needs_confirmation_and_keeps_history(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        home.configure(TWO_SITES)
        window, editor = open_sites(make_window)
        dialogs.answer = False
        editor.remove_button.click()
        assert len(home.console.load_settings().config.sources) == 2
        dialogs.answer = True
        editor.remove_button.click()
        assert [s.id for s in home.console.load_settings().config.sources] == ["two"]
        assert window.sites_page.editor is not None
        assert window.sites_page.editor.source_id == "two"

    def test_removing_the_last_site_shows_the_empty_state(
        self, home: Home, make_window: WindowFactory
    ) -> None:
        home.configure()
        window, editor = open_sites(make_window)
        editor.remove_button.click()
        assert window.sites_page.editor is None
        assert window.sites_page.editor_stack.currentWidget() is window.sites_page.empty

    def test_start_over_forgets_history_after_confirmation(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs, qtbot: QtBot
    ) -> None:
        home.ready()
        _window, editor = open_sites(make_window)
        home.console.sync("berkeley", limit=1)
        assert home.console.events("berkeley")
        dialogs.answer = False
        editor.start_over_button.click()
        assert home.console.events("berkeley")
        dialogs.answer = True
        editor.start_over_button.click()
        assert home.console.events("berkeley") == []
        assert dialogs.errors == []

    def test_start_over_during_a_sync_is_refused_plainly(
        self, home: Home, make_window: WindowFactory, dialogs: Dialogs
    ) -> None:
        from eventsync.daemon.lock import FileLock  # noqa: PLC0415

        home.ready()
        _window, editor = open_sites(make_window)
        with FileLock(home.paths.sync_lock):
            editor.start_over_button.click()
        assert dialogs.errors[0][0] == "A sync is running"


class TestLoadingEvents:
    def test_loading_fills_the_preview_from_the_site(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.configure()
        _window, editor = open_sites(make_window)
        filters = editor.filter_editor
        filters.load_button.click()
        qtbot.waitUntil(lambda: filters.events_model.rowCount() > 0, timeout=10_000)
        assert "will be added" in filters.summary.text()
        assert filters.load_button.isEnabled()
        assert not editor.is_dirty()

    def test_a_site_that_fails_to_load_is_explained(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        home.configure()
        _window, editor = open_sites(make_window)
        filters = editor.filter_editor
        console = home.console

        def broken(*_a: Any, **_k: Any) -> None:
            from eventsync.domain.errors import SourceError  # noqa: PLC0415

            raise SourceError("the site is down")

        console.preview = broken  # type: ignore[method-assign,assignment]
        filters.load_button.click()
        qtbot.waitUntil(lambda: filters.note.text() == "the site is down", timeout=10_000)
        assert filters.summary.text() == "The events couldn't be read"
        assert filters.load_button.isEnabled()

    def test_leaving_while_it_loads_does_not_crash(
        self, home: Home, make_window: WindowFactory, qtbot: QtBot
    ) -> None:
        """The editor is destroyed while its background read is still going."""
        import threading  # noqa: PLC0415

        from eventsync.gui.tasks import Task  # noqa: PLC0415

        home.configure()
        window, editor = open_sites(make_window)
        console = home.console
        release = threading.Event()
        real = console.preview

        def slow(source_id: str, **kwargs: Any) -> Any:
            release.wait(5)
            return real(source_id, **kwargs)

        console.preview = slow  # type: ignore[method-assign]
        editor.filter_editor.load_button.click()
        window.sites_page.revert()
        qtbot.wait(50)
        QApplication.sendPostedEvents(None, 0)
        release.set()
        qtbot.waitUntil(lambda: not Task._alive, timeout=10_000)


def facet_snapshot() -> SourceSnapshot:
    return SourceSnapshot(
        SOURCE,
        (
            event("1", facets={"event_type": ("Lectures",)}),
            event("2", facets={"event_type": ("Lectures",)}),
            event("3", facets={"event_type": ("Sports",)}),
            event("4", title="Open Rec Swim", facets={"event_type": ("Recreation",)}),
        ),
    )


@pytest.fixture
def editor(qtbot: QtBot, home: Home) -> FilterEditor:
    widget = FilterEditor(FilterConfig())
    qtbot.addWidget(widget)
    home.configure()
    source = home.console.load_settings().config.sources[0]

    snapshot = facet_snapshot()

    def run(rules: FilterConfig) -> Any:
        return evaluate(snapshot, {}, rules, source, NOW)

    widget.set_snapshot(snapshot, run)
    return widget


def select_value(widget: FilterEditor, value: str) -> None:
    for row in range(widget.values_proxy.rowCount()):
        if widget.values_proxy.index(row, 0).data() == value:
            widget.values_table.selectRow(row)
            return
    raise AssertionError(f"{value} is not listed")


class TestFilterEditor:
    def test_lists_values_with_counts_most_common_first(self, editor: FilterEditor) -> None:
        assert editor.facet_picker.currentData() == "event_type"
        first = [editor.values_proxy.index(0, c).data() for c in range(2)]
        assert first[0] == "Lectures"
        assert "2" in str(first[1])

    def test_rule_buttons_need_a_selection(self, editor: FilterEditor) -> None:
        assert not editor.never_button.isEnabled()
        select_value(editor, "Sports")
        assert editor.never_button.isEnabled()

    def test_never_excludes_and_updates_the_count_at_once(self, editor: FilterEditor) -> None:
        assert editor.summary.text().startswith("4 events will be added")
        select_value(editor, "Sports")
        editor.never_button.click()
        assert editor.rules().exclude == {"event_type": ["Sports"]}
        editor.refresh_preview()
        assert editor.summary.text().startswith("3 events will be added · 1 filtered out")

    def test_only_these_includes(self, editor: FilterEditor) -> None:
        select_value(editor, "Lectures")
        editor.only_button.click()
        assert editor.rules().include == {"event_type": ["Lectures"]}
        editor.refresh_preview()
        assert editor.summary.text().startswith("2 events will be added")

    def test_a_value_has_only_one_rule(self, editor: FilterEditor) -> None:
        select_value(editor, "Lectures")
        editor.only_button.click()
        select_value(editor, "Lectures")
        editor.never_button.click()
        assert editor.rules().include == {}
        assert editor.rules().exclude == {"event_type": ["Lectures"]}

    def test_clear_removes_the_rule(self, editor: FilterEditor) -> None:
        select_value(editor, "Sports")
        editor.never_button.click()
        select_value(editor, "Sports")
        editor.clear_button.click()
        assert editor.rules() == FilterConfig()

    def test_a_title_pattern_applies(self, editor: FilterEditor) -> None:
        editor.patterns.setPlainText("^Open Rec\n\n")
        assert editor.rules().title_exclude == ["^Open Rec"]
        editor.refresh_preview()
        assert editor.summary.text().startswith("3 events will be added")

    def test_a_bad_pattern_is_explained_and_doesnt_clear_the_preview(
        self, editor: FilterEditor
    ) -> None:
        editor.patterns.setPlainText("(bad")
        assert not editor.is_valid()
        assert not editor.pattern_error.isHidden()
        before = editor.summary.text()
        editor.refresh_preview()
        assert editor.summary.text() == before
        editor.patterns.setPlainText("fine")
        assert editor.is_valid()
        assert editor.pattern_error.isHidden()

    def test_a_rule_for_a_value_no_longer_on_the_site_can_still_be_removed(
        self, qtbot: QtBot
    ) -> None:
        widget = FilterEditor(FilterConfig(exclude={"event_type": ["Gone"]}))
        qtbot.addWidget(widget)
        select_value(widget, "Gone")
        widget.clear_button.click()
        assert widget.rules() == FilterConfig()

    def test_rule_order_survives_an_untouched_round_trip(self, qtbot: QtBot) -> None:
        rules = FilterConfig(
            include={"group": ["B", "A"]}, exclude={"tag": ["x"]}, title_exclude=["^a", "^b"]
        )
        widget = FilterEditor(rules)
        qtbot.addWidget(widget)
        assert widget.rules() == rules


class TestSchemaForm:
    SCHEMA = {  # noqa: RUF012
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "title": "Address", "description": "Where it lives"},
            "size": {"type": "integer", "default": 50, "minimum": 1, "maximum": 100},
            "fast": {"type": "boolean", "default": False},
            "mode": {"enum": ["a", "b"], "default": "a"},
            "note": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
            "secret": {"type": "string", "advanced": True},
        },
    }

    def test_untouched_defaults_stay_out_of_the_file(self, qtbot: QtBot) -> None:
        form = SchemaForm(self.SCHEMA, {"url": "x"})
        qtbot.addWidget(form)
        assert form.values() == {"url": "x"}

    def test_advanced_and_unknown_values_are_kept_though_not_shown(self, qtbot: QtBot) -> None:
        form = SchemaForm(self.SCHEMA, {"url": "x", "secret": "s", "future": 1})
        qtbot.addWidget(form)
        assert "secret" not in form._fields
        assert form.values() == {"url": "x", "secret": "s", "future": 1}

    def test_each_field_type_reports_changes(self, qtbot: QtBot) -> None:
        form = SchemaForm(self.SCHEMA, {"url": "x"})
        qtbot.addWidget(form)
        changes: list[int] = []
        form.changed.connect(lambda: changes.append(1))
        form._fields["size"].setValue(70)  # type: ignore[attr-defined]
        form._fields["fast"].setChecked(True)  # type: ignore[attr-defined]
        form._fields["mode"].setCurrentText("b")  # type: ignore[attr-defined]
        form._fields["note"].setText("hi")  # type: ignore[attr-defined]
        assert len(changes) == 4
        assert form.values() == {"url": "x", "size": 70, "fast": True, "mode": "b", "note": "hi"}

    def test_clearing_an_optional_field_removes_it(self, qtbot: QtBot) -> None:
        form = SchemaForm(self.SCHEMA, {"url": "x", "note": "hi"})
        qtbot.addWidget(form)
        form._fields["note"].setText("  ")  # type: ignore[attr-defined]
        assert form.values() == {"url": "x"}

    def test_every_field_has_an_accessible_name(self, qtbot: QtBot) -> None:
        form = SchemaForm(self.SCHEMA, {"url": "x"})
        qtbot.addWidget(form)
        assert all(field.accessibleName() for field in form._fields.values())
        assert form._fields["url"].accessibleName() == "Address"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("UC Berkeley Events", "uc-berkeley-events"), ("  ", "site"), ("a--b!!", "a-b")],
)
def test_slugify(text: str, expected: str) -> None:
    assert slugify(text) == expected


def test_validation_messages_are_plain() -> None:
    from pydantic import ValidationError  # noqa: PLC0415

    with pytest.raises(ValidationError) as caught:
        SourceConfig(id="x", type="livewhale")
    assert validation_message(caught.value) == "Choose a calendar."
