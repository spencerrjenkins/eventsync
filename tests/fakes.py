"""Test doubles shared across the suite."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlparse

import httplib2
from googleapiclient.discovery import build

_VALID_EVENT_ID = re.compile(r"^[a-v0-9]{5,1024}$")


class FakeClock:
    """A clock where sleeping advances time instantly and is recorded."""

    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.current += timedelta(seconds=seconds)


class RecordingNotifier:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def notify(self, title: str, message: str) -> None:
        self.messages.append((title, message))


@dataclass
class Failure:
    status: int
    reason: str
    methods: frozenset[str] | None = None


@dataclass
class FakeGoogleCalendar:
    """An in-memory Calendar API behind the real googleapiclient.

    Mirrors the behavior this project depends on: client-chosen IDs are validated, deleted
    events remain as tombstones that still conflict on insert, and PATCH merges objects with
    null clearing a field.
    """

    calendars: dict[str, dict[str, Any]] = field(default_factory=dict)
    events: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    failures: list[Failure] = field(default_factory=list)
    requests: list[tuple[str, str]] = field(default_factory=list)
    _next_calendar: int = 1

    def service(self) -> Any:
        return build("calendar", "v3", http=self, static_discovery=True, cache_discovery=False)

    # Test controls.

    def fail_next(
        self, status: int, reason: str, *, times: int = 1, methods: set[str] | None = None
    ) -> None:
        frozen = frozenset(methods) if methods else None
        self.failures.extend(Failure(status, reason, frozen) for _ in range(times))

    def live_events(self, calendar_id: str) -> dict[str, dict[str, Any]]:
        return {
            event_id: event
            for event_id, event in self.events.get(calendar_id, {}).items()
            if event.get("status") != "cancelled"
        }

    def user_deletes(self, calendar_id: str, event_id: str) -> None:
        self.events[calendar_id][event_id]["status"] = "cancelled"

    def count_requests(self, method: str) -> int:
        return sum(1 for m, _ in self.requests if m == method)

    # httplib2.Http interface, as used by googleapiclient.

    def request(
        self, uri: str, method: str = "GET", body: Any = None, headers: Any = None, **_: Any
    ) -> tuple[httplib2.Response, bytes]:
        path = unquote(urlparse(uri).path).removeprefix("/calendar/v3")
        self.requests.append((method, path))
        for failure in self.failures:
            if failure.methods is None or method in failure.methods:
                self.failures.remove(failure)
                return _error(failure.status, failure.reason)
        return self._route(method, path, json.loads(body) if body else None)

    def close(self) -> None:
        """googleapiclient calls this; there is nothing to release."""

    def _route(
        self, method: str, path: str, body: dict[str, Any] | None
    ) -> tuple[httplib2.Response, bytes]:
        parts = path.strip("/").split("/")
        match (method, parts):
            case ("POST", ["calendars"]):
                assert body is not None
                return self._create_calendar(body)
            case ("GET", ["calendars", calendar_id]):
                if calendar_id not in self.calendars:
                    return _error(404, "notFound")
                return _ok(self.calendars[calendar_id])
            case ("GET", ["calendars", calendar_id, "events"]):
                if calendar_id not in self.calendars:
                    return _error(404, "notFound")
                return _ok({"items": []})
            case ("POST", ["calendars", calendar_id, "events"]):
                assert body is not None
                return self._insert(calendar_id, body)
            case ("GET", ["calendars", calendar_id, "events", event_id]):
                event = self.events.get(calendar_id, {}).get(event_id)
                return _ok(event) if event else _error(404, "notFound")
            case ("PATCH", ["calendars", calendar_id, "events", event_id]):
                assert body is not None
                return self._patch(calendar_id, event_id, body)
            case ("DELETE", ["calendars", calendar_id, "events", event_id]):
                return self._delete(calendar_id, event_id)
        raise AssertionError(f"fake has no route for {method} {path}")

    def _create_calendar(self, body: dict[str, Any]) -> tuple[httplib2.Response, bytes]:
        calendar_id = f"fake-calendar-{self._next_calendar}"
        self._next_calendar += 1
        self.calendars[calendar_id] = {"id": calendar_id, **body}
        self.events[calendar_id] = {}
        return _ok(self.calendars[calendar_id])

    def _insert(self, calendar_id: str, body: dict[str, Any]) -> tuple[httplib2.Response, bytes]:
        if calendar_id not in self.events:
            return _error(404, "notFound")
        event_id = body["id"]
        if not _VALID_EVENT_ID.match(event_id):
            return _error(400, "invalid")
        if "start" not in body or "end" not in body:
            return _error(400, "required")
        if event_id in self.events[calendar_id]:
            return _error(409, "duplicate")  # Includes tombstones.
        self.events[calendar_id][event_id] = {**body, "status": "confirmed"}
        return _ok(self.events[calendar_id][event_id])

    def _patch(
        self, calendar_id: str, event_id: str, body: dict[str, Any]
    ) -> tuple[httplib2.Response, bytes]:
        event = self.events.get(calendar_id, {}).get(event_id)
        if event is None:
            return _error(404, "notFound")
        _merge(event, body)
        return _ok(event)

    def _delete(self, calendar_id: str, event_id: str) -> tuple[httplib2.Response, bytes]:
        event = self.events.get(calendar_id, {}).get(event_id)
        if event is None:
            return _error(404, "notFound")
        if event.get("status") == "cancelled":
            return _error(410, "deleted")
        event["status"] = "cancelled"
        return httplib2.Response({"status": "204"}), b""


def _merge(target: dict[str, Any], patch: dict[str, Any]) -> None:
    for key, value in patch.items():
        if value is None:
            target.pop(key, None)
        elif isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = value


def _ok(payload: dict[str, Any]) -> tuple[httplib2.Response, bytes]:
    return httplib2.Response({"status": "200"}), json.dumps(payload).encode()


def _error(status: int, reason: str) -> tuple[httplib2.Response, bytes]:
    payload = {
        "error": {
            "code": status,
            "message": reason,
            "errors": [{"reason": reason, "domain": "global"}],
        }
    }
    response = httplib2.Response({"status": str(status)})
    response.reason = reason
    return response, json.dumps(payload).encode()
