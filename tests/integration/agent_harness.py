"""Run the real agent as a real process, with only the network replaced.

Usage: python agent_harness.py OFFSET_SECONDS. The location comes from EVENTSYNC_HOME. Everything
from the scheduler down is production code. Only the website, Google and the 30-second tick differ.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from eventsync import app
from eventsync.config import AppPaths, load_config
from eventsync.daemon import runner, scheduler
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support.clock import SystemClock
from eventsync.support.http import HttpClient
from eventsync.support.notify import NullNotifier
from tests.fakes import FakeGoogleCalendar

FIXTURE = Path(__file__).parent.parent / "fixtures" / "livewhale_rows.json"
COPIES = 8


class ShiftedClock(SystemClock):
    """The real passage of time, starting from the date that the sample events were captured."""

    def __init__(self, offset_seconds: float) -> None:
        self._offset = timedelta(seconds=offset_seconds)

    def now(self) -> datetime:
        return super().now() + self._offset


def _rows() -> list[dict[str, Any]]:
    """Enough distinct events for a sync to last long enough to interrupt."""
    template = json.loads(FIXTURE.read_text(encoding="utf-8"))
    rows: list[dict[str, Any]] = []
    for copy in range(COPIES):
        for row in template:
            rows.append({**row, "id": row["id"] + copy * 1000, "title": f"{row['title']} {copy}"})
    return rows


ROWS = _rows()


def _feed(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"meta": {"total_pages": 1}, "data": ROWS})


def _remember_calendars(google: FakeGoogleCalendar, paths: AppPaths) -> None:
    """Google outlives the agent, but this stand-in does not. Bring back what it had made."""
    store = SqliteStateStore(paths.state_db)
    try:
        calendar = store.calendar_id("berkeley")
    finally:
        store.close()
    if calendar:
        google.calendars[calendar] = {"id": calendar}
        google.events[calendar] = {}


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    scheduler.TICK_SECONDS = 0.1
    google = FakeGoogleCalendar()

    def client(clock: Any, **_kwargs: Any) -> HttpClient:
        return HttpClient(clock, transport=httpx.MockTransport(_feed), min_interval=0)

    setattr(runner, "HttpClient", client)  # noqa: B010
    app.google_service = lambda _p, _s: google.service()  # type: ignore[assignment]
    paths = AppPaths.default()
    _remember_calendars(google, paths)
    runner.run_daemon(
        lambda: load_config(paths.config_file),
        paths,
        ShiftedClock(float(sys.argv[1])),
        NullNotifier(),
    )


if __name__ == "__main__":
    main()
