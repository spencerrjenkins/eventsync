"""OAuth for an unattended desktop program."""

from __future__ import annotations

import json
import logging
from enum import Enum
from pathlib import Path
from typing import Any

import google.auth.exceptions
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from eventsync.domain.errors import AuthError, ConfigError, SinkUnavailableError
from eventsync.support.files import write_atomically

SCOPE_APP_CALENDARS = "https://www.googleapis.com/auth/calendar.app.created"
SCOPE_OWNED_EVENTS = "https://www.googleapis.com/auth/calendar.events.owned"
_TOKEN_FILE_MODE = 0o600
_REAUTH_HINT = "run `eventsync auth`"

logger = logging.getLogger(__name__)


class TokenState(Enum):
    MISSING = "missing"
    UNREADABLE = "unreadable"
    INSUFFICIENT = "insufficient"  # Valid, but granted before the current settings needed more.
    PRESENT = "present"  # Looks usable. Only using it can prove Google still accepts it.


def run_consent_flow(client_secrets: Path, token_file: Path, scopes: list[str]) -> None:
    """Open a browser for consent and save the resulting token."""
    save_credentials(obtain_credentials(client_secrets, scopes), token_file)


def obtain_credentials(
    client_secrets: Path, scopes: list[str], *, timeout_seconds: int | None = None
) -> Any:
    """Open a browser for consent and wait for the answer. Saves nothing."""
    if not client_secrets.is_file():
        raise ConfigError(
            f"Google client secrets not found at {client_secrets}; see docs/setup-google.md"
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), scopes)
    # access_type=offline and prompt=consent ensure a refresh token is returned every time.
    return flow.run_local_server(
        port=0, access_type="offline", prompt="consent", timeout_seconds=timeout_seconds
    )


def save_credentials(credentials: Any, token_file: Path) -> None:
    _save(credentials, token_file)


def inspect_token(token_file: Path, scopes: list[str]) -> TokenState:
    """Judge the saved token without using the network."""
    try:
        credentials = Credentials.from_authorized_user_file(str(token_file))  # type: ignore[no-untyped-call]
    except FileNotFoundError:
        return TokenState.MISSING
    except (OSError, ValueError, AttributeError, TypeError):
        return TokenState.UNREADABLE
    return TokenState.PRESENT if credentials.has_scopes(scopes) else TokenState.INSUFFICIENT


def check_client_secrets(path: Path) -> str | None:
    """Explain what is wrong with a credentials file, or return None if it looks right."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return "That file could not be read."
    except ValueError:
        return "That isn't a credentials file: it doesn't contain valid JSON."
    if not isinstance(data, dict):
        return "That isn't a Google credentials file."
    if "web" in data:
        return (
            'That file is for a "Web application" client. Create a client of type '
            '"Desktop app" in Google Cloud and download that one instead.'
        )
    client = data.get("installed")
    if not isinstance(client, dict) or not client.get("client_id"):
        return "That isn't a Google OAuth credentials file for a Desktop app."
    if not client.get("client_secret"):
        return "That credentials file has no client secret. Download it again from Google Cloud."
    return None


def install_client_secrets(source: Path, destination: Path) -> None:
    """Copy a checked credentials file into place, readable only by this user.

    Raises:
        ConfigError: the file is not usable.
    """
    problem = check_client_secrets(source)
    if problem:
        raise ConfigError(problem)
    if source.resolve() != destination.resolve():
        destination.parent.mkdir(parents=True, exist_ok=True)
        write_atomically(destination, source.read_text(encoding="utf-8"), mode=_TOKEN_FILE_MODE)
    destination.chmod(_TOKEN_FILE_MODE)


def load_credentials(token_file: Path, scopes: list[str]) -> Any:
    """Load the saved token, refreshing it if needed.

    Raises:
        AuthError: no usable token exists; the user must re-authorize.
        SinkUnavailableError: the refresh failed for network reasons.
    """
    if not token_file.is_file():
        raise AuthError(f"no Google token at {token_file}; {_REAUTH_HINT}")
    _restrict_permissions(token_file)
    original = token_file.read_bytes()
    try:
        credentials = Credentials.from_authorized_user_file(str(token_file))  # type: ignore[no-untyped-call]
    except (ValueError, AttributeError, TypeError) as exc:
        raise AuthError(f"token file is unreadable; {_REAUTH_HINT}") from exc
    if not credentials.has_scopes(scopes):
        raise AuthError(f"token lacks required permissions {scopes}; {_REAUTH_HINT}")
    if not credentials.valid:
        refresh(credentials)
        # If someone signed in while this was refreshing, theirs is the sign-in to keep.
        if token_file.read_bytes() == original:
            _save(credentials, token_file)
    return credentials


def refresh(credentials: Any) -> None:
    try:
        credentials.refresh(Request())
    except google.auth.exceptions.RefreshError as exc:
        # Includes the 7-day expiry for projects left in "Testing" status.
        raise AuthError(
            f"Google rejected the saved token; {_REAUTH_HINT}. If this recurs weekly, the "
            "Google Cloud project is in Testing status: see docs/setup-google.md"
        ) from exc
    except google.auth.exceptions.TransportError as exc:
        raise SinkUnavailableError(f"could not reach Google to refresh token: {exc}") from exc


def _save(credentials: Any, token_file: Path) -> None:
    """Write atomically, so the file is never briefly readable or half-written."""
    write_atomically(token_file, credentials.to_json(), mode=_TOKEN_FILE_MODE)


def _restrict_permissions(token_file: Path) -> None:
    if token_file.stat().st_mode & 0o077:
        logger.warning("tightening_permissions file=%s", token_file)
        token_file.chmod(_TOKEN_FILE_MODE)
