"""Error taxonomy. The sync core branches on these types, never on HTTP details."""

from __future__ import annotations


class EventSyncError(Exception):
    """Base class for every expected failure."""


class ConfigError(EventSyncError):
    """The configuration is missing or invalid."""


class StoppedError(EventSyncError):
    """Reading a source was abandoned because someone asked to stop."""


class SourceError(EventSyncError):
    """An event source could not be read."""


class SourceUnavailableError(SourceError):
    """A transient source failure: worth retrying later."""


class SinkError(EventSyncError):
    """A calendar operation failed."""


class SinkUnavailableError(SinkError):
    """Network or server failure. Ends the cycle; the work stays pending."""


class RateLimitedError(SinkError):
    """Short-term rate limit that persisted through retries. Ends the cycle."""


class QuotaExceededError(SinkError):
    """Longer-term usage limit. Ends the cycle; retrying immediately is pointless."""


class AuthError(SinkError):
    """Credentials are missing, revoked, or lack permission. Needs the user."""


class CalendarGoneError(SinkError):
    """The target calendar no longer exists. Needs the user."""


class ConflictError(SinkError):
    """The event ID already exists remotely."""


class RejectedError(SinkError):
    """The calendar refused this particular event. Other events are unaffected."""
