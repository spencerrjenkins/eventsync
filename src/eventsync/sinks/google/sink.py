"""Google Calendar implementation of the ``CalendarSink`` port."""

from __future__ import annotations

import http.client
import json
import logging
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import google.auth.exceptions
import httplib2
from googleapiclient.errors import HttpError

from eventsync.domain.errors import (
    AuthError,
    CalendarGoneError,
    ConflictError,
    QuotaExceededError,
    RateLimitedError,
    RejectedError,
    SinkError,
    SinkUnavailableError,
)
from eventsync.domain.models import Event, RemoteEvent
from eventsync.sinks.google import mapper
from eventsync.support.retry import Backoff, retry_call

logger = logging.getLogger(__name__)

_RATE_REASONS = frozenset(
    {"rateLimitExceeded", "userRateLimitExceeded", "RATE_LIMIT_EXCEEDED", "usageLimits"}
)
_QUOTA_REASONS = frozenset({"quotaExceeded", "dailyLimitExceeded"})
_TRANSPORT_ERRORS = (
    httplib2.HttpLib2Error,
    http.client.HTTPException,
    socket.timeout,
    ssl.SSLError,
    OSError,
)


class _NotFoundError(SinkError):
    """Internal: the resource does not exist."""


@dataclass(frozen=True, slots=True)
class CalendarTarget:
    """Which calendar to write to: an explicit ID, or one this program creates by name."""

    calendar_id: str | None = None
    name: str | None = None
    timezone: str = "America/Los_Angeles"

    def __post_init__(self) -> None:
        if bool(self.calendar_id) == bool(self.name):
            raise ValueError("set exactly one of calendar_id or name")


class GoogleCalendarSink:
    def __init__(
        self,
        service: Any,
        target: CalendarTarget,
        *,
        sleep: Callable[[float], None],
        backoff: Backoff | None = None,
    ) -> None:
        self._service = service
        self._target = target
        self._sleep = sleep
        self._backoff = backoff or Backoff()

    def remote_id_for(self, source: str, key: str) -> str:
        return mapper.remote_id(source, key)

    def resolve_calendar(self, known_id: str | None) -> str:
        if self._target.calendar_id:
            # calendars.get is unavailable under the events-only scope. A bad ID surfaces
            # on the first write instead.
            return self._target.calendar_id
        if known_id:
            try:
                self._execute(self._service.calendars().get(calendarId=known_id))
            except _NotFoundError as exc:
                raise CalendarGoneError(
                    f"calendar {known_id} no longer exists; run `eventsync reset` to start "
                    "over with a new calendar"
                ) from exc
            return known_id
        created = self._execute(
            self._service.calendars().insert(
                body={"summary": self._target.name, "timeZone": self._target.timezone}
            )
        )
        calendar_id: str = created["id"]
        logger.info("created_calendar name=%r id=%s", self._target.name, calendar_id)
        return calendar_id

    def create(self, calendar_id: str, remote_id: str, event: Event) -> None:
        body = mapper.create_body(event, remote_id)
        try:
            self._execute(self._service.events().insert(calendarId=calendar_id, body=body))
        except _NotFoundError as exc:
            raise CalendarGoneError(f"calendar {calendar_id} was not found: {exc}") from exc

    def update(self, calendar_id: str, remote_id: str, event: Event) -> None:
        try:
            self._patch(calendar_id, remote_id, mapper.patch_body(event))
        except _NotFoundError as exc:
            # Deleted between the caller's check and this write. Retried next cycle.
            raise RejectedError(f"event vanished during update: {exc}") from exc

    def restore(self, calendar_id: str, remote_id: str, event: Event) -> None:
        body = mapper.patch_body(event) | {"status": "confirmed"}
        try:
            self._patch(calendar_id, remote_id, body)
        except _NotFoundError:
            self.create(calendar_id, remote_id, event)

    def delete(self, calendar_id: str, remote_id: str) -> None:
        try:
            self._execute(
                self._service.events().delete(
                    calendarId=calendar_id, eventId=remote_id, sendUpdates="none"
                )
            )
        except _NotFoundError:
            logger.debug("already_deleted id=%s", remote_id)

    def get(self, calendar_id: str, remote_id: str) -> RemoteEvent | None:
        try:
            remote = self._execute(
                self._service.events().get(calendarId=calendar_id, eventId=remote_id)
            )
        except _NotFoundError:
            self._require_calendar(calendar_id)
            return None
        return RemoteEvent(
            deleted=remote.get("status") == "cancelled",
            fingerprint=mapper.fingerprint_of(remote),
        )

    def _require_calendar(self, calendar_id: str) -> None:
        """Tell a missing event from a missing calendar: both are a bare 404.

        Listing works under every scope this program uses, unlike calendars.get.
        """
        try:
            self._execute(self._service.events().list(calendarId=calendar_id, maxResults=1))
        except _NotFoundError as exc:
            raise CalendarGoneError(
                f"calendar {calendar_id} no longer exists or is not accessible"
            ) from exc

    def _patch(self, calendar_id: str, remote_id: str, body: dict[str, Any]) -> None:
        self._execute(
            self._service.events().patch(
                calendarId=calendar_id, eventId=remote_id, body=body, sendUpdates="none"
            )
        )

    def _execute(self, request: Any) -> Any:
        return retry_call(
            lambda: self._execute_once(request),
            retry_on=(RateLimitedError, SinkUnavailableError),
            backoff=self._backoff,
            sleep=self._sleep,
        )

    @staticmethod
    def _execute_once(request: Any) -> Any:
        try:
            return request.execute()
        except HttpError as exc:
            raise _translate(exc) from exc
        except google.auth.exceptions.RefreshError as exc:
            raise AuthError(
                f"Google rejected the saved token; run `eventsync auth`: {exc}"
            ) from exc
        except google.auth.exceptions.TransportError as exc:
            raise SinkUnavailableError(f"token refresh failed: {exc}") from exc
        except _TRANSPORT_ERRORS as exc:
            raise SinkUnavailableError(f"{type(exc).__name__}: {exc}") from exc


def _translate(error: HttpError) -> SinkError:
    """Map an HTTP error onto the taxonomy the sync core understands."""
    status = int(error.resp.status)
    reasons = _reasons(error)
    message = f"HTTP {status} {sorted(reasons)}: {_message(error)}"
    if reasons & _QUOTA_REASONS:
        result: SinkError = QuotaExceededError(message)
    elif status == 429 or reasons & _RATE_REASONS:
        result = RateLimitedError(message)
    elif "accessNotConfigured" in reasons:
        result = AuthError(f"{message}; enable the Calendar API: see docs/setup-google.md")
    elif status in (401, 403):
        result = AuthError(f"{message}; run `eventsync auth` if permissions changed")
    elif status in (404, 410):
        result = _NotFoundError(message)
    elif status == 409:
        result = ConflictError(message)
    elif status >= 500:
        result = SinkUnavailableError(message)
    else:
        result = RejectedError(message)
    return result


def _payload(error: HttpError) -> dict[str, Any]:
    try:
        parsed = json.loads(error.content)
    except (ValueError, TypeError):
        return {}
    payload = parsed.get("error") if isinstance(parsed, dict) else None
    return payload if isinstance(payload, dict) else {}


def _reasons(error: HttpError) -> set[str]:
    """Collect error reasons. Domains are deliberately ignored: "usageLimits" covers both
    real rate limits and a disabled API, which need opposite handling."""
    items = _payload(error).get("errors")
    if not isinstance(items, list):
        return set()
    return {item["reason"] for item in items if isinstance(item, dict) and "reason" in item}


def _message(error: HttpError) -> str:
    return str(_payload(error).get("message") or error.resp.reason)
