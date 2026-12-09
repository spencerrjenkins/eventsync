"""The credentials file and saved sign-in, as the Setup Assistant handles them."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from eventsync.domain.errors import ConfigError
from eventsync.sinks.google.auth import (
    SCOPE_APP_CALENDARS,
    SCOPE_OWNED_EVENTS,
    TokenState,
    check_client_secrets,
    inspect_token,
    install_client_secrets,
)

GOOD = {"installed": {"client_id": "id", "client_secret": "secret"}}


def write(path: Path, content: object) -> Path:
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


class TestCheck:
    def test_accepts_a_desktop_client(self, tmp_path: Path) -> None:
        assert check_client_secrets(write(tmp_path / "c.json", GOOD)) is None

    @pytest.mark.parametrize(
        ("content", "fragment"),
        [
            ("not json", "valid JSON"),
            ([1, 2], "isn't a Google"),
            ({"web": {"client_id": "x"}}, "Desktop app"),
            ({"installed": {}}, "Desktop app"),
            ({"other": 1}, "Desktop app"),
            ({"installed": {"client_id": "x"}}, "no client secret"),
        ],
    )
    def test_explains_each_kind_of_wrong_file(
        self, tmp_path: Path, content: object, fragment: str
    ) -> None:
        problem = check_client_secrets(write(tmp_path / "c.json", content))
        assert problem is not None
        assert fragment in problem

    def test_a_missing_file(self, tmp_path: Path) -> None:
        assert check_client_secrets(tmp_path / "none.json") is not None


class TestInstall:
    def test_copies_privately_and_leaves_the_original(self, tmp_path: Path) -> None:
        source = write(tmp_path / "download.json", GOOD)
        destination = tmp_path / "config" / "client_secret.json"
        install_client_secrets(source, destination)
        assert json.loads(destination.read_text()) == GOOD
        assert stat.S_IMODE(destination.stat().st_mode) == 0o600
        assert source.exists()

    def test_a_bad_file_changes_nothing(self, tmp_path: Path) -> None:
        destination = write(tmp_path / "client_secret.json", GOOD)
        with pytest.raises(ConfigError):
            install_client_secrets(write(tmp_path / "bad.json", "nope"), destination)
        assert json.loads(destination.read_text()) == GOOD

    def test_choosing_the_file_already_in_place_is_harmless(self, tmp_path: Path) -> None:
        path = write(tmp_path / "client_secret.json", GOOD)
        install_client_secrets(path, path)
        assert json.loads(path.read_text()) == GOOD


TOKEN = {
    "client_id": "a",
    "client_secret": "b",
    "refresh_token": "c",
    "scopes": [SCOPE_APP_CALENDARS],
}


class TestInspectToken:
    def test_missing(self, tmp_path: Path) -> None:
        assert inspect_token(tmp_path / "t.json", [SCOPE_APP_CALENDARS]) is TokenState.MISSING

    def test_unreadable(self, tmp_path: Path) -> None:
        path = write(tmp_path / "t.json", "nonsense")
        assert inspect_token(path, [SCOPE_APP_CALENDARS]) is TokenState.UNREADABLE

    def test_incomplete(self, tmp_path: Path) -> None:
        path = write(tmp_path / "t.json", {"client_id": "only"})
        assert inspect_token(path, [SCOPE_APP_CALENDARS]) is TokenState.UNREADABLE

    def test_present(self, tmp_path: Path) -> None:
        path = write(tmp_path / "t.json", TOKEN)
        assert inspect_token(path, [SCOPE_APP_CALENDARS]) is TokenState.PRESENT

    def test_too_little_access_for_new_settings(self, tmp_path: Path) -> None:
        path = write(tmp_path / "t.json", TOKEN)
        assert inspect_token(path, [SCOPE_OWNED_EVENTS]) is TokenState.INSUFFICIENT
