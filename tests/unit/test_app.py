from __future__ import annotations

import json
from pathlib import Path

import pytest

from eventsync.app import build_source, google_service
from eventsync.config import AppPaths, SourceConfig
from eventsync.domain.errors import ConfigError
from eventsync.sinks.google.auth import SCOPE_APP_CALENDARS
from eventsync.support.http import HttpClient
from tests.fakes import FakeClock


def source_config(**options: object) -> SourceConfig:
    return SourceConfig(id="s", type="livewhale", calendar_name="c", options=options)


def test_source_options_are_validated_up_front(clock: FakeClock) -> None:
    http = HttpClient(clock)
    with pytest.raises(ConfigError, match="source 's' options"):
        build_source(source_config(base_url="not a url"), http, clock)
    http.close()


def test_unknown_source_option_is_rejected(clock: FakeClock) -> None:
    http = HttpClient(clock)
    with pytest.raises(ConfigError, match="options"):
        build_source(source_config(base_url="https://e.org", typo=1), http, clock)
    http.close()


def test_source_is_built_with_its_id(clock: FakeClock) -> None:
    http = HttpClient(clock)
    assert build_source(source_config(base_url="https://e.org"), http, clock).id == "s"
    http.close()


def test_google_service_builds_offline_from_a_saved_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVENTSYNC_HOME", str(tmp_path))
    paths = AppPaths.default()
    paths.token_file.write_text(
        json.dumps(
            {
                "token": "a",
                "refresh_token": "r",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "i",
                "client_secret": "s",
                "scopes": [SCOPE_APP_CALENDARS],
                "expiry": "2999-01-01T00:00:00Z",
            }
        )
    )
    paths.token_file.chmod(0o600)
    service = google_service(paths, [SCOPE_APP_CALENDARS])
    assert service.events() is not None
    service.close()
