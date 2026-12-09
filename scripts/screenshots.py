"""Render every page with sample data, in light and dark, for visual review and the docs.

Uses the real macOS style, with windows kept off screen and no real accounts or services.

    uv run python scripts/screenshots.py OUTPUT_FOLDER
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from eventsync.config import SAMPLE_CONFIG, AppPaths
from eventsync.control.console import Console
from eventsync.daemon.launchd import LaunchdService
from eventsync.daemon.runtime import AgentStatus, JobStatus, StatusFile
from eventsync.domain.models import Event, SourceSnapshot, Timed
from eventsync.domain.ports import RunSummary
from eventsync.gui import theme
from eventsync.gui.assistant import SetupAssistant
from eventsync.gui.controller import RunKind, RunResult
from eventsync.gui.filter_editor import make_evaluator
from eventsync.gui.main_window import MainWindow
from eventsync.state.sqlite import SqliteStateStore
from eventsync.support.clock import SystemClock
from eventsync.sync.filters import EventFilter
from eventsync.sync.planner import Plan, Policy, build_plan
from eventsync.sync.service import SyncReport

TITLES = [
    ("Physics Colloquium: Quantum Materials", "LeConte Hall 1", "Lectures"),
    ("Cal Performances: Berlin Philharmonic", "Zellerbach Hall", "Performing Arts"),
    ("Open Rec Swim", "Hearst Pool", "Recreation"),
    ("BAMPFA Film: Tokyo Story", "Barbro Osher Theater", "Film"),
    ("Workshop: Writing Your Dissertation", "Doe Library 303", "Workshops"),
    ("Women's Basketball vs Stanford", "Haas Pavilion", "Sports"),
    ("Moffitt Library Hours", "Moffitt Library", "Exclude from Main Calendar"),
    ("Botanical Garden Tour", "UC Botanical Garden", "Tours"),
]


def sample_events(clock: SystemClock, count: int = 60) -> list[Event]:
    now = clock.now()
    events = []
    for index in range(count):
        title, place, kind = TITLES[index % len(TITLES)]
        start = now + timedelta(days=index % 40 + 1, hours=index % 6)
        events.append(
            Event(
                source="berkeley",
                key=f"event-{index}",
                title=title,
                schedule=Timed(start, start + timedelta(hours=1), "America/Los_Angeles"),
                location=place,
                url="https://events.berkeley.edu/",
                facets={"event_type": frozenset({kind}), "group": frozenset({"Campus Life"})},
            )
        )
    return events


def seed(paths: AppPaths, events: list[Event], clock: SystemClock) -> None:
    paths.config_file.write_text(SAMPLE_CONFIG, encoding="utf-8")
    paths.config_file.with_name("client_secret.json").write_text(
        '{"installed": {"client_id": "x", "client_secret": "y"}}', encoding="utf-8"
    )
    store = SqliteStateStore(paths.state_db)
    now = clock.now()
    for event in events[:40]:
        store.mark_synced(event, "r" + event.key, "cal", now)
    store.mark_user_deleted(events[41], "r41", "cal", now)
    store.record_failure(events[42], "r42", "cal", "Event start is after its end", now)
    store.mark_duplicate(events[43], events[0].key, now)
    for hours, outcome, created, detail in (
        (20, "success", 40, None),
        (14, "partial", 12, "RateLimitedError: Rate Limit Exceeded"),
        (8, "success", 0, None),
        (2, "success", 3, None),
    ):
        run = store.begin_run("berkeley", now - timedelta(hours=hours))
        store.finish_run(
            run,
            RunSummary(outcome, created=created, updated=1, detail=detail),
            now - timedelta(hours=hours) + timedelta(seconds=40),
        )
    store.close()
    StatusFile(paths.status_file).write(
        AgentStatus(
            pid=os.getpid(),
            started_at=now,
            updated_at=now,
            jobs=(JobStatus(source_id="berkeley", next_due=now + timedelta(hours=4)),),
        )
    )
    paths.log_file.parent.mkdir(parents=True, exist_ok=True)
    paths.log_file.write_text(
        "2026-12-09 09:00:01 INFO eventsync.daemon.scheduler daemon_started sources=['berkeley']\n"
        "2026-12-09 09:00:41 INFO eventsync.sync.service source=berkeley outcome=success created=3\n"
        "2026-12-09 15:00:12 WARNING eventsync.sync.service source=berkeley rejected='bad event'\n",
        encoding="utf-8",
    )


def grab(widget: QWidget, path: Path) -> None:
    """Paint onto the window color, because a native window's background isn't in a grab."""
    widget.ensurePolished()
    widget.layout().activate() if widget.layout() else None
    content = widget.grab()
    result = QPixmap(content.size())
    result.setDevicePixelRatio(content.devicePixelRatio())
    result.fill(QColor(theme.tokens().window))
    painter = QPainter(result)
    painter.drawPixmap(0, 0, content)
    painter.end()
    result.save(str(path))


def main(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv[:1])
    for scheme, suffix in ((Qt.ColorScheme.Light, "light"), (Qt.ColorScheme.Dark, "dark")):
        app.styleHints().setColorScheme(scheme)
        app.processEvents()
        with tempfile.TemporaryDirectory() as folder:
            os.environ["EVENTSYNC_HOME"] = folder
            render(app, output, suffix, AppPaths.default())


def render(app: QApplication, output: Path, suffix: str, paths: AppPaths) -> None:
    clock = SystemClock()
    paths.config_file.parent.mkdir(parents=True, exist_ok=True)
    events = sample_events(clock)
    seed(paths, events, clock)
    launchd = LaunchdService(agents_dir=paths.config_file.parent / "agents", runner=_no_launchctl)
    launchd.plist_path.parent.mkdir(parents=True, exist_ok=True)
    launchd.plist_path.write_text("", encoding="utf-8")
    console = Console(paths, launchd=launchd)

    from eventsync.gui.controller import AppController  # noqa: PLC0415

    controller = AppController(console)
    window = MainWindow(controller)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(1040, 700)
    window.show()
    app.processEvents()

    def shot(name: str) -> None:
        app.processEvents()
        grab(window.centralWidget(), output / f"{name}-{suffix}.png")

    shot("overview")

    snapshot = SourceSnapshot("berkeley", tuple(events))
    records = console.records_for_preview("berkeley")
    plan: Plan = build_plan(snapshot, records, EventFilter.build(), Policy(), clock.now())
    window.show_page(window.run_page)
    window.run_page.show_result(
        RunResult(
            RunKind.PREVIEW,
            "berkeley",
            report=SyncReport("berkeley", "success", plan, snapshot),
        )
    )
    shot("run")

    window.show_page(window.events_page)
    shot("events")

    window.show_page(window.sites_page)
    editor = window.sites_page.editor
    assert editor is not None
    editor.filter_editor.set_snapshot(
        snapshot, make_evaluator(snapshot, records, editor._source, console.filter_preview)
    )
    shot("sites-filter")
    editor.tabs.setCurrentIndex(1)
    shot("sites-schedule")
    editor.tabs.setCurrentIndex(2)
    shot("sites-calendar")
    editor.tabs.setCurrentIndex(3)
    shot("sites-maintenance")

    window.show_page(window.activity_page)
    shot("activity")
    window.activity_page.tabs.setCurrentIndex(1)
    shot("activity-log")

    window.show_page(window.health_page)
    shot("health")

    settings = window.settings_window
    settings.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    settings.reload()
    settings.resize(560, 460)
    settings.show()
    for pane in settings.pane_actions:
        settings.show_pane(pane)
        app.processEvents()
        grab(settings.centralWidget(), output / f"settings-{pane.lower()}-{suffix}.png")
    settings.hide()

    assistant = SetupAssistant(controller, on_start_agent=lambda: True)
    assistant.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    assistant.show()
    for index in range(len(assistant.steps)):
        if index == 4:
            continue  # It would read the real website.
        assistant._go_to(index)
        app.processEvents()
        grab(assistant, output / f"assistant-{index + 1}-{suffix}.png")
    assistant.done(0)
    controller.shutdown()
    window.settings_window.close()
    window.deleteLater()
    app.processEvents()


def _no_launchctl(_command: object) -> object:
    import subprocess  # noqa: PLC0415

    return subprocess.CompletedProcess([], 1, "", "")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
