"""Turn failures into plain language with a next step. Nothing raw is the main message."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from eventsync.config import SourceConfig

CALENDAR_API_URL = "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com"


class Severity(Enum):
    INFO = "info"  # Nothing is wrong enough to mention at the top.
    WARNING = "warning"  # Something is wrong, and it should sort itself out.
    ERROR = "error"  # It stays broken until the person acts.


class FixAction(Enum):
    NONE = "none"
    OPEN_ASSISTANT = "open_assistant"
    RECONNECT_GOOGLE = "reconnect_google"
    OPEN_URL = "open_url"
    OPEN_CONFIG = "open_config"
    START_OVER = "start_over"
    START_AGENT = "start_agent"
    SHOW_REFUSED = "show_refused"
    RESTORE_CONFIG = "restore_config"


FIX_LABELS = {
    FixAction.OPEN_ASSISTANT: "Open Setup Assistant…",
    FixAction.RECONNECT_GOOGLE: "Sign In with Google…",
    FixAction.OPEN_URL: "Open Google Cloud",
    FixAction.OPEN_CONFIG: "Show Settings File",
    FixAction.START_OVER: "Start Over…",
    FixAction.START_AGENT: "Turn On",
    FixAction.SHOW_REFUSED: "Show Events",
    FixAction.RESTORE_CONFIG: "Restore Earlier Version",
}


@dataclass(frozen=True, slots=True)
class Problem:
    severity: Severity
    title: str
    explanation: str
    action: FixAction = FixAction.NONE
    source_id: str | None = None
    url: str | None = None
    technical: str | None = None  # The original message, available on request.

    @property
    def action_label(self) -> str | None:
        return FIX_LABELS.get(self.action)


def split_detail(detail: str) -> tuple[str | None, str]:
    """Separate ``TypeName: message`` as recorded in the run history."""
    name, separator, message = detail.partition(": ")
    if separator and name.isidentifier() and name[0].isupper():
        return name, message
    return None, detail


def _display(source: SourceConfig) -> str:
    return source.calendar_name or source.id


def explain_failure(detail: str, source: SourceConfig) -> Problem:
    """Explain why the most recent run of a source did not finish."""
    kind, message = split_detail(detail)
    name = _display(source)

    def problem(
        severity: Severity,
        title: str,
        explanation: str,
        action: FixAction = FixAction.NONE,
        url: str | None = None,
    ) -> Problem:
        return Problem(severity, title, explanation, action, source.id, url, detail)

    match kind:
        case "AuthError" if (
            "enable the Calendar API" in message or "accessNotConfigured" in message
        ):
            return problem(
                Severity.ERROR,
                "The Google Calendar API is turned off",
                "Your Google Cloud project needs the Calendar API enabled before anything can "
                "be added. Enable it, then sync again.",
                FixAction.OPEN_URL,
                CALENDAR_API_URL,
            )
        case "AuthError":
            return problem(
                Severity.ERROR,
                "Google needs you to sign in again",
                "eventsync can no longer write to your calendar. This happens if access was "
                "revoked, or if the permissions it needs have changed.",
                FixAction.RECONNECT_GOOGLE,
            )
        case "CalendarGoneError":
            return problem(
                Severity.ERROR,
                f"The calendar for {name} is gone",
                "It may have been deleted in Google Calendar. Starting over makes a new calendar "
                "and adds the events to it again.",
                FixAction.START_OVER,
            )
        case "ConfigError":
            return problem(
                Severity.ERROR,
                f"{name} has an invalid setting",
                message,
                FixAction.OPEN_CONFIG,
            )
        case "QuotaExceededError" | "RateLimitedError":
            return problem(
                Severity.INFO,
                "Google asked eventsync to slow down",
                "Nothing is lost. The rest will be added automatically later.",
            )
        case "SinkUnavailableError":
            return problem(
                Severity.WARNING,
                "Google Calendar couldn't be reached",
                "This is usually a network problem. eventsync will keep trying by itself.",
            )
        case "SourceUnavailableError":
            return problem(
                Severity.WARNING,
                f"The website for {name} couldn't be reached",
                "This is usually temporary. eventsync will keep trying by itself.",
            )
        case "SourceError":
            return problem(
                Severity.ERROR,
                f"The website for {name} returned something unexpected",
                "The site may have changed. The Health Check may show more. Your calendar "
                "hasn't been changed.",
            )
    return problem(Severity.ERROR, f"The last sync of {name} failed", message)


def refused_problem(count: int, source: SourceConfig) -> Problem:
    subject = "1 event" if count == 1 else f"{count:,} events"
    return Problem(
        Severity.WARNING,
        f"Google refused {subject} from {_display(source)}",
        "All the other events are unaffected. You can see the reason and try again.",
        FixAction.SHOW_REFUSED,
        source_id=source.id,
    )
