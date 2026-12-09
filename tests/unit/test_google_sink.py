"""The real sink and the real Google client library, against a fake server."""

from __future__ import annotations

import http.client
import json
from typing import Any

import httplib2
import pytest

from eventsync.domain.errors import (
    AuthError,
    CalendarGoneError,
    ConflictError,
    QuotaExceededError,
    RateLimitedError,
    RejectedError,
    SinkUnavailableError,
)
from eventsync.sinks.google.sink import CalendarTarget, GoogleCalendarSink, _translate
from eventsync.support.retry import Backoff
from tests.builders import all_day, event, timed
from tests.fakes import FakeGoogleCalendar

MANAGED = CalendarTarget(name="Events")
RID = "abcde12345"


def make_sink(
    google: FakeGoogleCalendar, target: CalendarTarget = MANAGED, attempts: int = 3
) -> GoogleCalendarSink:
    return GoogleCalendarSink(
        google.service(),
        target,
        sleep=lambda _s: None,
        backoff=Backoff(attempts=attempts, jitter_seconds=0),
    )


@pytest.fixture
def calendar(google: FakeGoogleCalendar) -> str:
    return make_sink(google).resolve_calendar(None)


class TestResolveCalendar:
    def test_creates_a_named_calendar_on_first_use(self, google: FakeGoogleCalendar) -> None:
        calendar_id = make_sink(google).resolve_calendar(None)
        assert google.calendars[calendar_id]["summary"] == "Events"
        assert google.calendars[calendar_id]["timeZone"] == "America/Los_Angeles"

    def test_reuses_the_known_calendar(self, google: FakeGoogleCalendar, calendar: str) -> None:
        assert make_sink(google).resolve_calendar(calendar) == calendar
        assert len(google.calendars) == 1

    def test_deleted_calendar_is_an_error_not_a_silent_recreate(
        self, google: FakeGoogleCalendar
    ) -> None:
        with pytest.raises(CalendarGoneError, match="eventsync reset"):
            make_sink(google).resolve_calendar("gone")
        assert google.calendars == {}

    def test_explicit_id_is_used_without_any_request(self, google: FakeGoogleCalendar) -> None:
        sink = make_sink(google, CalendarTarget(calendar_id="primary"))
        assert sink.resolve_calendar(None) == "primary"
        assert google.requests == []


class TestWrites:
    def test_create_then_get(self, google: FakeGoogleCalendar, calendar: str) -> None:
        sink = make_sink(google)
        e = event()
        sink.create(calendar, RID, e)
        remote = sink.get(calendar, RID)
        assert remote is not None
        assert (remote.deleted, remote.fingerprint) == (False, e.fingerprint)

    def test_create_duplicate_conflicts(self, google: FakeGoogleCalendar, calendar: str) -> None:
        sink = make_sink(google)
        sink.create(calendar, RID, event())
        with pytest.raises(ConflictError):
            sink.create(calendar, RID, event())

    def test_create_in_missing_calendar_is_calendar_gone(self, google: FakeGoogleCalendar) -> None:
        with pytest.raises(CalendarGoneError):
            make_sink(google).create("missing", RID, event())

    def test_get_missing_returns_none(self, google: FakeGoogleCalendar, calendar: str) -> None:
        assert make_sink(google).get(calendar, RID) is None

    def test_get_in_a_missing_calendar_is_not_reported_as_a_missing_event(
        self, google: FakeGoogleCalendar
    ) -> None:
        """Otherwise losing a calendar marks every event as deleted by the user."""
        with pytest.raises(CalendarGoneError):
            make_sink(google).get("missing", RID)

    def test_get_tombstone_reports_deleted(self, google: FakeGoogleCalendar, calendar: str) -> None:
        sink = make_sink(google)
        sink.create(calendar, RID, event())
        sink.delete(calendar, RID)
        remote = sink.get(calendar, RID)
        assert remote is not None
        assert remote.deleted

    def test_update_preserves_fields_the_user_changed(
        self, google: FakeGoogleCalendar, calendar: str
    ) -> None:
        sink = make_sink(google)
        sink.create(calendar, RID, event())
        google.events[calendar][RID]["colorId"] = "5"
        sink.update(calendar, RID, event(title="New"))
        stored = google.events[calendar][RID]
        assert (stored["summary"], stored["colorId"]) == ("New", "5")
        assert stored["reminders"]["useDefault"] is False

    def test_update_can_switch_timed_to_all_day(
        self, google: FakeGoogleCalendar, calendar: str
    ) -> None:
        sink = make_sink(google)
        sink.create(calendar, RID, event(schedule=timed()))
        sink.update(calendar, RID, event(schedule=all_day()))
        assert google.events[calendar][RID]["start"] == {"date": "2026-12-20"}

    def test_update_of_vanished_event_is_rejected(
        self, google: FakeGoogleCalendar, calendar: str
    ) -> None:
        with pytest.raises(RejectedError):
            make_sink(google).update(calendar, RID, event())

    def test_delete_is_idempotent(self, google: FakeGoogleCalendar, calendar: str) -> None:
        sink = make_sink(google)
        sink.create(calendar, RID, event())
        sink.delete(calendar, RID)
        sink.delete(calendar, RID)  # 410 on the tombstone.
        sink.delete(calendar, "neverexisted")  # 404.

    def test_restore_revives_a_tombstone(self, google: FakeGoogleCalendar, calendar: str) -> None:
        sink = make_sink(google)
        sink.create(calendar, RID, event())
        sink.delete(calendar, RID)
        sink.restore(calendar, RID, event(title="Back"))
        assert google.live_events(calendar)[RID]["summary"] == "Back"

    def test_restore_recreates_if_nothing_remains(
        self, google: FakeGoogleCalendar, calendar: str
    ) -> None:
        make_sink(google).restore(calendar, RID, event())
        assert RID in google.live_events(calendar)


class TestErrorHandling:
    @pytest.mark.parametrize(
        ("status", "reason"),
        [(403, "rateLimitExceeded"), (403, "userRateLimitExceeded"), (429, "rateLimitExceeded")],
    )
    def test_rate_limits_are_retried(
        self, google: FakeGoogleCalendar, calendar: str, status: int, reason: str
    ) -> None:
        google.fail_next(status, reason, times=2)
        make_sink(google).create(calendar, RID, event())
        assert RID in google.live_events(calendar)

    def test_persistent_rate_limit_surfaces(
        self, google: FakeGoogleCalendar, calendar: str
    ) -> None:
        google.fail_next(403, "rateLimitExceeded", times=3)
        with pytest.raises(RateLimitedError):
            make_sink(google).create(calendar, RID, event())

    def test_server_errors_are_retried_then_surface(
        self, google: FakeGoogleCalendar, calendar: str
    ) -> None:
        google.fail_next(503, "backendError", times=3)
        with pytest.raises(SinkUnavailableError):
            make_sink(google).create(calendar, RID, event())

    def test_quota_is_not_retried(self, google: FakeGoogleCalendar, calendar: str) -> None:
        google.fail_next(403, "quotaExceeded")
        before = len(google.requests)
        with pytest.raises(QuotaExceededError):
            make_sink(google).create(calendar, RID, event())
        assert len(google.requests) == before + 1

    def test_bad_request_is_rejected_without_retry(
        self, google: FakeGoogleCalendar, calendar: str
    ) -> None:
        google.fail_next(400, "invalid")
        before = len(google.requests)
        with pytest.raises(RejectedError):
            make_sink(google).create(calendar, RID, event())
        assert len(google.requests) == before + 1

    @pytest.mark.parametrize(
        ("status", "reason"), [(401, "authError"), (403, "insufficientPermissions")]
    )
    def test_permission_problems_are_auth_errors(
        self, google: FakeGoogleCalendar, calendar: str, status: int, reason: str
    ) -> None:
        google.fail_next(status, reason)
        with pytest.raises(AuthError):
            make_sink(google).create(calendar, RID, event())

    def test_network_errors_are_retried(
        self, google: FakeGoogleCalendar, calendar: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        original = google.request
        attempts = 0

        def flaky(*args: Any, **kwargs: Any) -> Any:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise httplib2.ServerNotFoundError("no route")
            return original(*args, **kwargs)

        monkeypatch.setattr(google, "request", flaky)
        make_sink(google).create(calendar, RID, event())
        assert attempts == 2

    def test_refresh_failure_during_a_request_is_an_auth_error(
        self, google: FakeGoogleCalendar, calendar: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import google.auth.exceptions as auth_exceptions  # noqa: PLC0415

        def revoked(*_args: Any, **_kwargs: Any) -> Any:
            raise auth_exceptions.RefreshError("invalid_grant")  # type: ignore[no-untyped-call]

        monkeypatch.setattr(google, "request", revoked)
        with pytest.raises(AuthError, match="eventsync auth"):
            make_sink(google).create(calendar, RID, event())

    @pytest.mark.parametrize(
        ("reason", "expected"),
        [
            ("accessNotConfigured", AuthError),
            ("dailyLimitExceeded", QuotaExceededError),
            ("quotaExceeded", QuotaExceededError),
            ("usageLimits", RateLimitedError),
            ("rateLimitExceeded", RateLimitedError),
        ],
    )
    def test_usage_limits_domain_does_not_decide_the_category(
        self, reason: str, expected: type[Exception]
    ) -> None:
        """A disabled API has domain usageLimits, and must not look like a rate limit."""
        from googleapiclient.errors import HttpError  # noqa: PLC0415

        body = {"error": {"message": "m", "errors": [{"reason": reason, "domain": "usageLimits"}]}}
        response = httplib2.Response({"status": "403"})
        assert isinstance(_translate(HttpError(response, json.dumps(body).encode())), expected)

    def test_disabled_api_says_how_to_fix_it(self) -> None:
        from googleapiclient.errors import HttpError  # noqa: PLC0415

        body = {"error": {"message": "m", "errors": [{"reason": "accessNotConfigured"}]}}
        response = httplib2.Response({"status": "403"})
        error = _translate(HttpError(response, json.dumps(body).encode()))
        assert "setup-google" in str(error)

    @pytest.mark.parametrize("body", [b'{"error": "text"}', b"[1]", b'{"error": {"errors": [3]}}'])
    def test_oddly_shaped_error_bodies_still_translate(self, body: bytes) -> None:
        from googleapiclient.errors import HttpError  # noqa: PLC0415

        response = httplib2.Response({"status": "400"})
        response.reason = "bad"
        assert isinstance(_translate(HttpError(response, body)), RejectedError)

    def test_protocol_errors_are_treated_as_network_errors(
        self, google: FakeGoogleCalendar, calendar: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(*_args: Any, **_kwargs: Any) -> Any:
            raise http.client.RemoteDisconnected("closed")

        monkeypatch.setattr(google, "request", broken)
        with pytest.raises(SinkUnavailableError):
            make_sink(google).create(calendar, RID, event())

    def test_unparseable_error_body_still_translates(self) -> None:
        from googleapiclient.errors import HttpError  # noqa: PLC0415

        response = httplib2.Response({"status": "418"})
        response.reason = "teapot"
        assert isinstance(_translate(HttpError(response, b"not json")), RejectedError)


class TestCalendarTarget:
    def test_requires_exactly_one_of_name_or_id(self) -> None:
        with pytest.raises(ValueError, match="exactly one"):
            CalendarTarget()
        with pytest.raises(ValueError, match="exactly one"):
            CalendarTarget(calendar_id="a", name="b")
