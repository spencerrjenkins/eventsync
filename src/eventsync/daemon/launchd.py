"""Install the daemon as a per-user launchd agent."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

LABEL = "com.github.eventsync.agent"
LOGIN_ITEM_LABEL = "com.github.eventsync.app"

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603


def build_plist(python: str, config_file: Path, log_dir: Path) -> dict[str, Any]:
    plist = _base_plist(python, config_file, log_dir)
    # launchd does not inherit the shell's environment. Without this, the agent would use
    # different state and locks from the command line.
    home = os.environ.get("EVENTSYNC_HOME")
    if home:
        plist["EnvironmentVariables"] = {"EVENTSYNC_HOME": home}
    return plist


def _base_plist(python: str, config_file: Path, log_dir: Path) -> dict[str, Any]:
    return {
        "Label": LABEL,
        "ProgramArguments": [python, "-m", "eventsync", "--config", str(config_file), "run"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Background",
        # Slows restarts if the process ever does crash at startup.
        "ThrottleInterval": 60,
        "StandardOutPath": str(log_dir / "launchd.out.log"),
        "StandardErrorPath": str(log_dir / "launchd.err.log"),
    }


class LaunchdService:
    def __init__(
        self,
        *,
        agents_dir: Path | None = None,
        runner: Runner = _run,
        uid: int | None = None,
    ) -> None:
        self._agents_dir = agents_dir or Path.home() / "Library" / "LaunchAgents"
        self._run = runner
        self._domain = f"gui/{os.getuid() if uid is None else uid}"

    @property
    def plist_path(self) -> Path:
        return self._agents_dir / f"{LABEL}.plist"

    def install(self, config_file: Path, log_dir: Path) -> None:
        """Write the agent definition and start it, replacing any earlier version."""
        log_dir.mkdir(parents=True, exist_ok=True)
        self._agents_dir.mkdir(parents=True, exist_ok=True)
        self._run(["launchctl", "bootout", f"{self._domain}/{LABEL}"])  # Fine if not loaded.
        with self.plist_path.open("wb") as handle:
            plistlib.dump(build_plist(sys.executable, config_file, log_dir), handle)
        result = self._run(["launchctl", "bootstrap", self._domain, str(self.plist_path)])
        if result.returncode != 0:
            # Left in place, it would look installed, and would start unexpectedly at next login.
            self.plist_path.unlink(missing_ok=True)
            raise RuntimeError(f"launchctl bootstrap failed: {result.stderr.strip()}")

    def uninstall(self) -> None:
        self._run(["launchctl", "bootout", f"{self._domain}/{LABEL}"])
        self.plist_path.unlink(missing_ok=True)

    @property
    def is_installed(self) -> bool:
        return self.plist_path.is_file()

    @property
    def login_item_path(self) -> Path:
        return self._agents_dir / f"{LOGIN_ITEM_LABEL}.plist"

    @property
    def login_item_enabled(self) -> bool:
        return self.login_item_path.is_file()

    def set_login_item(self, command: Sequence[str] | None) -> None:
        """Run ``command`` once at each login, or stop doing so if it is None.

        It is only registered, not started now, because the app is already open.
        """
        if command is None:
            self._run(["launchctl", "bootout", f"{self._domain}/{LOGIN_ITEM_LABEL}"])
            self.login_item_path.unlink(missing_ok=True)
            return
        self._agents_dir.mkdir(parents=True, exist_ok=True)
        plist: dict[str, Any] = {
            "Label": LOGIN_ITEM_LABEL,
            "ProgramArguments": list(command),
            "RunAtLoad": True,
            "LimitLoadToSessionType": "Aqua",
        }
        home = os.environ.get("EVENTSYNC_HOME")
        if home:
            plist["EnvironmentVariables"] = {"EVENTSYNC_HOME": home}
        with self.login_item_path.open("wb") as handle:
            plistlib.dump(plist, handle)

    def is_running(self) -> bool:
        result = self._run(["launchctl", "print", f"{self._domain}/{LABEL}"])
        return result.returncode == 0 and "state = running" in result.stdout
