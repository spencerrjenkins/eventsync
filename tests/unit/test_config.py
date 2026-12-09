from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from eventsync.config import (
    SAMPLE_CONFIG,
    AppPaths,
    load_config,
    parse_duration,
)
from eventsync.domain.errors import ConfigError
from eventsync.sinks.google.auth import SCOPE_APP_CALENDARS, SCOPE_OWNED_EVENTS

MINIMAL = """
[[sources]]
id = "a"
type = "livewhale"
calendar_name = "A"
"""


def load(tmp_path: Path, text: str) -> object:
    path = tmp_path / "c.toml"
    path.write_text(text)
    return load_config(path)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("30s", timedelta(seconds=30)),
        ("15m", timedelta(minutes=15)),
        ("6h", timedelta(hours=6)),
        ("1d", timedelta(days=1)),
        (" 2h ", timedelta(hours=2)),
    ],
)
def test_parse_duration(text: str, expected: timedelta) -> None:
    assert parse_duration(text) == expected


@pytest.mark.parametrize("bad", ["6", "h", "1w", "-1h", ""])
def test_parse_duration_rejects_garbage(bad: str) -> None:
    with pytest.raises(ValueError, match="invalid duration"):
        parse_duration(bad)


def test_shipped_sample_config_is_valid(tmp_path: Path) -> None:
    config = load(tmp_path, SAMPLE_CONFIG)
    assert config.sources[0].options["base_url"] == "https://events.berkeley.edu"  # type: ignore[attr-defined]


def test_missing_file_says_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="eventsync init"):
        load_config(tmp_path / "none.toml")


def test_invalid_toml_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not valid TOML"):
        load(tmp_path, "= nonsense")


@pytest.mark.parametrize(
    ("snippet", "message"),
    [
        (MINIMAL + 'typo_key = "x"', "typo_key"),
        (MINIMAL + 'interval = "5m"', "at least"),
        (MINIMAL + 'interval = "soon"', "invalid duration"),
        (MINIMAL + 'calendar_id = "both"', "exactly one"),
        ('[[sources]]\nid = "a"\ntype = "livewhale"', "exactly one"),
        ('[[sources]]\nid = "Bad Id"\ntype = "x"\ncalendar_name = "A"', "sources.0.id"),
        (MINIMAL + 'on_removed = "explode"', "on_removed"),
        (MINIMAL + MINIMAL, "unique"),
        ("sources = 3", "sources"),
    ],
)
def test_bad_values_give_located_errors(tmp_path: Path, snippet: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load(tmp_path, snippet)


def test_relative_secrets_path_is_next_to_config(tmp_path: Path) -> None:
    config = load(tmp_path, MINIMAL)
    assert config.google.client_secrets_file == tmp_path / "client_secret.json"  # type: ignore[attr-defined]


def test_absolute_secrets_path_is_kept(tmp_path: Path) -> None:
    text = '[google]\nclient_secrets_file = "/abs/x.json"\n' + MINIMAL
    config = load(tmp_path, text)
    assert config.google.client_secrets_file == Path("/abs/x.json")  # type: ignore[attr-defined]


class TestScopes:
    def test_managed_calendar_needs_only_the_narrow_scope(self, tmp_path: Path) -> None:
        assert load(tmp_path, MINIMAL).required_scopes() == [SCOPE_APP_CALENDARS]  # type: ignore[attr-defined]

    def test_explicit_calendar_needs_the_owned_events_scope(self, tmp_path: Path) -> None:
        text = '[[sources]]\nid = "a"\ntype = "x"\ncalendar_id = "primary"'
        assert load(tmp_path, text).required_scopes() == [SCOPE_OWNED_EVENTS]  # type: ignore[attr-defined]

    def test_disabled_sources_add_no_scope(self, tmp_path: Path) -> None:
        text = MINIMAL + "enabled = false"
        assert load(tmp_path, text).required_scopes() == []  # type: ignore[attr-defined]


class TestPaths:
    def test_home_override_gathers_everything(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EVENTSYNC_HOME", str(tmp_path))
        paths = AppPaths.default()
        assert paths.state_db.parent == tmp_path
        assert paths.config_file.parent == tmp_path

    def test_explicit_config_path_wins(self, tmp_path: Path) -> None:
        assert AppPaths.default(tmp_path / "x.toml").config_file == tmp_path / "x.toml"

    def test_platform_defaults_are_used_otherwise(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("EVENTSYNC_HOME", raising=False)
        assert "eventsync" in str(AppPaths.default().state_db)
