"""The config file also belongs to people: comments survive, and it is never left invalid."""

from __future__ import annotations

import stat
from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from eventsync.config import (
    SAMPLE_CONFIG,
    FilterConfig,
    SourceConfig,
    format_duration,
    parse_duration,
)
from eventsync.control.settings import ConfigConflictError, SettingsEditor
from eventsync.domain.errors import ConfigError


@pytest.fixture
def editor(tmp_path: Path) -> SettingsEditor:
    path = tmp_path / "config.toml"
    path.write_text(SAMPLE_CONFIG, encoding="utf-8")
    return SettingsEditor(path)


def _first(editor: SettingsEditor) -> SourceConfig:
    return editor.load().config.sources[0]


class TestSavingASource:
    def test_changes_only_what_differs_and_keeps_every_comment(
        self, editor: SettingsEditor
    ) -> None:
        loaded = editor.load()
        changed = loaded.config.sources[0].model_copy(update={"interval": timedelta(hours=1)})
        editor.save_source(changed, stamp=loaded.stamp)
        text = editor.path.read_text(encoding="utf-8")
        assert 'interval = "1h"' in text
        for line in SAMPLE_CONFIG.splitlines():
            if line.startswith("#") or 'interval = "6h"' not in line:
                assert line in text

    def test_saving_with_no_change_leaves_the_file_byte_identical(
        self, editor: SettingsEditor
    ) -> None:
        loaded = editor.load()
        editor.save_source(loaded.config.sources[0], stamp=loaded.stamp)
        assert editor.path.read_text(encoding="utf-8") == SAMPLE_CONFIG
        assert not editor.backup_path.exists()

    def test_a_changed_filter_is_read_back(self, editor: SettingsEditor) -> None:
        loaded = editor.load()
        rules = FilterConfig(
            include={"event_type": ["Lectures"]},
            exclude={"group": ["Rec Sports", 'Odd "quoted" name']},
            title_exclude=[r"^Open Rec\b"],
        )
        editor.save_source(
            loaded.config.sources[0].model_copy(update={"filter": rules}), stamp=loaded.stamp
        )
        assert _first(editor).filter == rules

    def test_clearing_the_filter_removes_it(self, editor: SettingsEditor) -> None:
        loaded = editor.load()
        editor.save_source(
            loaded.config.sources[0].model_copy(update={"filter": FilterConfig()}),
            stamp=loaded.stamp,
        )
        assert _first(editor).filter == FilterConfig()

    def test_switching_to_an_existing_calendar_removes_the_name(
        self, editor: SettingsEditor
    ) -> None:
        loaded = editor.load()
        editor.save_source(
            loaded.config.sources[0].model_copy(
                update={"calendar_id": "primary", "calendar_name": None}
            ),
            stamp=loaded.stamp,
        )
        source = _first(editor)
        assert (source.calendar_id, source.calendar_name) == ("primary", None)

    def test_options_it_does_not_show_survive(self, editor: SettingsEditor) -> None:
        text = SAMPLE_CONFIG.replace(
            'base_url = "https://events.berkeley.edu"',
            'base_url = "https://events.berkeley.edu"\nslice_days = 14',
        )
        editor.path.write_text(text, encoding="utf-8")
        loaded = editor.load()
        editor.save_source(
            loaded.config.sources[0].model_copy(update={"interval": timedelta(hours=2)}),
            stamp=loaded.stamp,
        )
        assert _first(editor).options["slice_days"] == 14


class TestProtection:
    def test_refuses_to_overwrite_a_change_made_since_reading(self, editor: SettingsEditor) -> None:
        loaded = editor.load()
        by_hand = SAMPLE_CONFIG + "\n# Edited by hand.\n"
        editor.path.write_text(by_hand, encoding="utf-8")
        with pytest.raises(ConfigConflictError):
            editor.save_source(loaded.config.sources[0], stamp=loaded.stamp)
        assert editor.path.read_text(encoding="utf-8") == by_hand

    def test_an_invalid_result_writes_nothing(self, editor: SettingsEditor) -> None:
        loaded = editor.load()
        bad = loaded.config.sources[0].model_copy(update={"calendar_name": None})
        with pytest.raises(ConfigError):
            editor.save_source(bad, stamp=loaded.stamp)
        assert editor.path.read_text(encoding="utf-8") == SAMPLE_CONFIG
        assert not editor.backup_path.exists()

    def test_a_save_keeps_a_backup_that_can_be_restored(self, editor: SettingsEditor) -> None:
        editor.set_log_level("DEBUG")
        assert editor.backup_path.read_text(encoding="utf-8") == SAMPLE_CONFIG
        restored = editor.restore_backup()
        assert restored.config.logging.level == "INFO"
        assert editor.path.read_text(encoding="utf-8") == SAMPLE_CONFIG

    def test_an_invalid_backup_is_not_restored(self, editor: SettingsEditor) -> None:
        editor.backup_path.write_text("not [valid", encoding="utf-8")
        with pytest.raises(ConfigError):
            editor.restore_backup()
        assert editor.path.read_text(encoding="utf-8") == SAMPLE_CONFIG

    def test_restoring_with_no_backup_explains(self, editor: SettingsEditor) -> None:
        with pytest.raises(ConfigError, match="no earlier version"):
            editor.restore_backup()

    def test_files_stay_private(self, editor: SettingsEditor) -> None:
        editor.set_log_level("DEBUG")
        for path in (editor.path, editor.backup_path):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_no_temporary_files_are_left_behind(self, editor: SettingsEditor) -> None:
        editor.set_log_level("DEBUG")
        names = {p.name for p in editor.path.parent.iterdir()}
        assert names == {"config.toml", "config.toml.bak"}

    def test_create_refuses_to_replace_a_config(self, editor: SettingsEditor) -> None:
        with pytest.raises(ConfigConflictError):
            editor.create()

    def test_a_broken_file_is_reported_not_raised_raw(self, editor: SettingsEditor) -> None:
        editor.path.write_text("[[[", encoding="utf-8")
        with pytest.raises(ConfigError):
            editor.load()
        with pytest.raises(ConfigError):
            editor.set_log_level("DEBUG")


class TestSites:
    def _new(self, source_id: str = "stanford") -> SourceConfig:
        return SourceConfig(
            id=source_id,
            type="livewhale",
            calendar_name="Stanford",
            options={"base_url": "https://events.stanford.edu"},
        )

    def test_add_then_remove(self, editor: SettingsEditor) -> None:
        loaded = editor.add_source(self._new(), stamp=editor.load().stamp)
        assert [s.id for s in loaded.config.sources] == ["berkeley", "stanford"]
        loaded = editor.remove_source("stanford", stamp=loaded.stamp)
        assert [s.id for s in loaded.config.sources] == ["berkeley"]
        assert "calendar_name" in editor.path.read_text(encoding="utf-8")

    def test_removing_the_first_keeps_the_second_intact(self, editor: SettingsEditor) -> None:
        loaded = editor.add_source(self._new(), stamp=editor.load().stamp)
        loaded = editor.remove_source("berkeley", stamp=loaded.stamp)
        assert [s.id for s in loaded.config.sources] == ["stanford"]
        assert loaded.config.sources[0].options["base_url"] == "https://events.stanford.edu"

    def test_removing_the_last_leaves_a_valid_file_and_a_site_can_be_added_again(
        self, editor: SettingsEditor
    ) -> None:
        loaded = editor.remove_source("berkeley", stamp=editor.load().stamp)
        assert loaded.config.sources == []
        loaded = editor.add_source(self._new(), stamp=loaded.stamp)
        assert [s.id for s in editor.load().config.sources] == ["stanford"]

    def test_a_duplicate_id_is_refused(self, editor: SettingsEditor) -> None:
        with pytest.raises(ConfigError, match="unique"):
            editor.add_source(self._new("berkeley"), stamp=editor.load().stamp)

    def test_removing_an_unknown_site_is_an_error(self, editor: SettingsEditor) -> None:
        with pytest.raises(ConfigError):
            editor.remove_source("nope", stamp=editor.load().stamp)


class TestSingleSettings:
    def test_each_creates_its_section_if_needed(self, editor: SettingsEditor) -> None:
        editor.set_notifications(on_failure=False)
        editor.set_log_level("WARNING")
        editor.set_write_rate(1.5)
        config = editor.load().config
        assert config.notifications.on_failure is False
        assert config.logging.level == "WARNING"
        assert config.google.writes_per_second == 1.5

    def test_an_out_of_range_value_is_refused(self, editor: SettingsEditor) -> None:
        with pytest.raises(ConfigError):
            editor.set_write_rate(99.0)
        assert editor.path.read_text(encoding="utf-8") == SAMPLE_CONFIG

    def test_turning_a_site_off(self, editor: SettingsEditor) -> None:
        editor.set_source_enabled("berkeley", False)
        assert _first(editor).enabled is False


_text = st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc")), min_size=1, max_size=20)
_rules = st.dictionaries(
    st.sampled_from(["group", "event_type", "audience"]), st.lists(_text, min_size=1, max_size=3)
)


class TestRoundTrip:
    @settings(max_examples=60, deadline=None)
    @given(
        minutes=st.integers(min_value=15, max_value=100_000),
        horizon=st.integers(min_value=1, max_value=1825),
        name=_text,
        include=_rules,
        exclude=_rules,
        removed=st.sampled_from(["keep", "delete"]),
        enabled=st.booleans(),
    )
    def test_whatever_is_saved_loads_back_the_same(
        self,
        tmp_path_factory: pytest.TempPathFactory,
        minutes: int,
        horizon: int,
        name: str,
        include: dict[str, list[str]],
        exclude: dict[str, list[str]],
        removed: str,
        enabled: bool,
    ) -> None:
        path = tmp_path_factory.mktemp("config") / "config.toml"
        path.write_text(SAMPLE_CONFIG, encoding="utf-8")
        editor = SettingsEditor(path)
        loaded = editor.load()
        wanted = loaded.config.sources[0].model_copy(
            update={
                "interval": timedelta(minutes=minutes),
                "horizon_days": horizon,
                "calendar_name": name,
                "filter": FilterConfig(include=include, exclude=exclude),
                "on_removed": removed,
                "enabled": enabled,
            }
        )
        editor.save_source(wanted, stamp=loaded.stamp)
        assert editor.load().config.sources[0] == wanted

    @given(st.integers(min_value=0, max_value=10_000_000))
    def test_durations_format_and_parse_back_exactly(self, seconds: int) -> None:
        value = timedelta(seconds=seconds)
        assert parse_duration(format_duration(value)) == value
