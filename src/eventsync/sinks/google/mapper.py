"""Convert domain events into Google Calendar API request bodies."""

from __future__ import annotations

import uuid
from typing import Any
from zoneinfo import ZoneInfo

from eventsync.domain.models import AllDay, Event, Timed

# Never change this: it would give every event a new ID and orphan all existing entries.
ID_NAMESPACE = uuid.UUID("7a3f6c52-3b1e-5d84-9c17-2e6f4a8b0d31")

PROP_SOURCE = "eventsync_source"
PROP_KEY = "eventsync_key"
PROP_FINGERPRINT = "eventsync_fingerprint"
MAX_DESCRIPTION_CHARS = 7500


def remote_id(source: str, key: str) -> str:
    """Return a valid Google event ID: UUID hex digits are a subset of base32hex."""
    return uuid.uuid5(ID_NAMESPACE, f"{source}:{key}").hex


def create_body(event: Event, event_id: str) -> dict[str, Any]:
    """Build a full event. Defaults here protect the rest of the user's calendar."""
    body = {k: v for k, v in _content(event, for_patch=False).items() if v is not None}
    body.update(
        id=event_id,
        transparency="transparent",  # Do not mark the user busy.
        reminders={"useDefault": False, "overrides": []},  # Do not notify for thousands of events.
    )
    return body


def patch_body(event: Event) -> dict[str, Any]:
    """Build an update touching only managed fields, so user changes to others survive."""
    return _content(event, for_patch=True)


def _content(event: Event, *, for_patch: bool) -> dict[str, Any]:
    body: dict[str, Any] = {
        "summary": event.title,
        "description": _description(event),
        "location": event.location,
        "extendedProperties": {
            "private": {
                PROP_SOURCE: event.source,
                PROP_KEY: event.key,
                PROP_FINGERPRINT: event.fingerprint,
            }
        },
        **_times(event, for_patch=for_patch),
    }
    if event.url and event.url.startswith(("http://", "https://")):
        body["source"] = {"title": event.title[:255], "url": event.url}
    return body


def _times(event: Event, *, for_patch: bool) -> dict[str, Any]:
    """Build start and end. A patch merges objects, so stale fields must be nulled."""
    match event.schedule:
        case AllDay(start=start, end_exclusive=end):
            start_value: dict[str, Any] = {"date": start.isoformat()}
            end_value: dict[str, Any] = {"date": end.isoformat()}
            if for_patch:
                start_value |= {"dateTime": None, "timeZone": None}
                end_value |= {"dateTime": None, "timeZone": None}
        case Timed(start=start_dt, end=end_dt, timezone=tz):
            zone = ZoneInfo(tz)
            start_value = {"dateTime": start_dt.astimezone(zone).isoformat(), "timeZone": tz}
            end_value = {"dateTime": end_dt.astimezone(zone).isoformat(), "timeZone": tz}
            if for_patch:
                start_value["date"] = None
                end_value["date"] = None
    return {"start": start_value, "end": end_value}


def _description(event: Event) -> str:
    """Compose the description, truncating the body so the event link always survives."""
    footer = f"\n\nEvent page: {event.url}" if event.url else ""
    budget = MAX_DESCRIPTION_CHARS - len(footer)
    body = event.description
    if len(body) > budget:
        body = body[: budget - 1].rstrip() + "…"
    return f"{body}{footer}".strip()


def fingerprint_of(remote: dict[str, Any]) -> str | None:
    private = remote.get("extendedProperties", {}).get("private", {})
    value = private.get(PROP_FINGERPRINT)
    return value if isinstance(value, str) else None
