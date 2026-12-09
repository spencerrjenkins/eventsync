"""The real windowing system: does it actually start, on this Mac, with the real menus?

Run with ``-m native``. Everything happens in a child process with a temporary home, and it never
shows a window on screen.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.native,
    pytest.mark.skipif(sys.platform != "darwin", reason="macOS only"),
]

SCRIPT = textwrap.dedent(
    """
    import sys
    from pathlib import Path

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication

    from eventsync.config import AppPaths
    from eventsync.control.console import Console
    from eventsync.daemon.launchd import LaunchdService
    from eventsync.gui import mac
    from eventsync.gui.collector import MainThreadCollector
    from eventsync.gui.main import build_shell

    mac.set_application_name("eventsync")
    app = QApplication(sys.argv[:1])
    assert app.platformName() == "cocoa", app.platformName()
    collector = MainThreadCollector(app)
    collector.start()
    home = Path(sys.argv[1])
    console = Console(
        AppPaths.default(),
        launchd=LaunchdService(agents_dir=home / "agents", runner=lambda c: None, uid=501),
    )
    shell = build_shell(console)
    window = shell.window
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.show()
    app.processEvents()
    names = [a.text() for a in window.menuBar().actions()]
    assert names == ["File", "Edit", "Sync", "View", "Window", "Help"], names
    for page in window.pages:
        window.show_page(page)
        app.processEvents()
        image = page.grab()
        assert not image.isNull() and image.width() > 0, type(page).__name__
    assert mac.NSBundle.mainBundle().infoDictionary()["CFBundleName"] == "eventsync"
    print("menu-roles-ok" if window.quit_action.menuRole().name == "QuitRole" else "bad")
    # A window that refused to close would cancel a logout. Give it every reason to refuse.
    from eventsync.gui.main import AppEvents
    from eventsync.gui.widgets import confirm
    import eventsync.gui.pages.sites as sites

    def never(*_args, **_kwargs):
        raise AssertionError("asked a question while the system was quitting")

    sites.confirm = never
    app_events = AppEvents(window)
    app.installEventFilter(app_events)
    shell.controller.update_preferences(show_in_menu_bar=True)
    window.show_page(window.sites_page)
    QTimer.singleShot(50, app.quit)
    code = app.exec()
    shell.controller.shutdown(wait_seconds=2)
    print("started-and-quit", code)
    """
)


def test_starts_on_the_real_platform_and_quits_cleanly(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    env["EVENTSYNC_HOME"] = str(tmp_path)
    result = subprocess.run(  # noqa: S603 - the script above.
        [sys.executable, "-c", SCRIPT, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    assert "menu-roles-ok" in result.stdout
    assert "started-and-quit 0" in result.stdout
