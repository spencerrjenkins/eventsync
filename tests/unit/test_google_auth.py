from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any, ClassVar

import google.auth.exceptions
import pytest
from google_auth_oauthlib.flow import InstalledAppFlow

from eventsync.domain.errors import AuthError, ConfigError, SinkUnavailableError
from eventsync.sinks.google import auth
from eventsync.sinks.google.auth import SCOPE_APP_CALENDARS, SCOPE_OWNED_EVENTS

SCOPES = [SCOPE_APP_CALENDARS]


def write_token(path: Path, *, scopes: list[str] = SCOPES, expired: bool = False) -> None:
    payload = {
        "token": "access",
        "refresh_token": "refresh",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "id",
        "client_secret": "secret",
        "scopes": scopes,
        "expiry": "2000-01-01T00:00:00Z" if expired else "2999-01-01T00:00:00Z",
    }
    path.write_text(json.dumps(payload))
    path.chmod(0o600)


def test_missing_token_says_how_to_fix_it(tmp_path: Path) -> None:
    with pytest.raises(AuthError, match="eventsync auth"):
        auth.load_credentials(tmp_path / "none.json", SCOPES)


def test_corrupt_token_says_how_to_fix_it(tmp_path: Path) -> None:
    token = tmp_path / "t.json"
    token.write_text("{not json")
    with pytest.raises(AuthError, match="eventsync auth"):
        auth.load_credentials(token, SCOPES)


def test_valid_token_loads_without_refresh(tmp_path: Path) -> None:
    token = tmp_path / "t.json"
    write_token(token)
    assert auth.load_credentials(token, SCOPES).token == "access"


def test_token_without_needed_scope_is_rejected(tmp_path: Path) -> None:
    """Switching a source to an explicit calendar_id needs a new consent."""
    token = tmp_path / "t.json"
    write_token(token)
    with pytest.raises(AuthError, match="lacks required permissions"):
        auth.load_credentials(token, [SCOPE_OWNED_EVENTS])


def test_loose_permissions_are_tightened(tmp_path: Path) -> None:
    token = tmp_path / "t.json"
    write_token(token)
    token.chmod(0o644)
    auth.load_credentials(token, SCOPES)
    assert stat.S_IMODE(token.stat().st_mode) == 0o600


def test_expired_token_is_refreshed_and_saved_privately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = tmp_path / "t.json"
    write_token(token, expired=True)

    def fake_refresh(credentials: Any) -> None:
        credentials.token = "new-access"

    monkeypatch.setattr(auth, "refresh", fake_refresh)
    auth.load_credentials(token, SCOPES)
    assert json.loads(token.read_text())["token"] == "new-access"
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert not token.with_suffix(".tmp").exists()


class _RaisingCredentials:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def refresh(self, _request: Any) -> None:
        raise self.error


def test_revoked_token_explains_the_testing_status_trap() -> None:
    """Projects left in Testing status lose their refresh token every 7 days."""
    error = google.auth.exceptions.RefreshError("invalid_grant")  # type: ignore[no-untyped-call]
    credentials = _RaisingCredentials(error)
    with pytest.raises(AuthError, match="Testing status"):
        auth.refresh(credentials)


def test_network_failure_during_refresh_is_transient() -> None:
    error = google.auth.exceptions.TransportError("down")  # type: ignore[no-untyped-call]
    credentials = _RaisingCredentials(error)
    with pytest.raises(SinkUnavailableError):
        auth.refresh(credentials)


def test_consent_flow_needs_client_secrets(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"setup-google\.md"):
        auth.run_consent_flow(tmp_path / "missing.json", tmp_path / "t.json", SCOPES)


def test_consent_flow_saves_token_privately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = tmp_path / "client.json"
    secrets.write_text("{}")
    token = tmp_path / "sub" / "t.json"

    class Credentials:
        def to_json(self) -> str:
            return '{"token": "x"}'

    class Flow:
        kwargs: ClassVar[dict[str, Any]] = {}

        def run_local_server(self, **kwargs: Any) -> Credentials:
            Flow.kwargs.update(kwargs)
            return Credentials()

    monkeypatch.setattr(InstalledAppFlow, "from_client_secrets_file", lambda *_a, **_k: Flow())
    auth.run_consent_flow(secrets, token, SCOPES)
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert Flow.kwargs["access_type"] == "offline"
