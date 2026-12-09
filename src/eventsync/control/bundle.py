"""Create the small ``.app`` launcher, so the app has its own name, icon and Dock entry.

It is a shell script in a bundle, not a self-contained app: it runs the Python environment
it was installed from, and would need signing and packaging to be given to anyone else.
"""

from __future__ import annotations

import plistlib
import shlex
import shutil
import tempfile
from pathlib import Path

from eventsync import __version__

APP_NAME = "eventsync"
BUNDLE_ID = "com.github.eventsync.app"
MINIMUM_MACOS = "14.4"  # The oldest macOS that Qt 6.12 supports.
_EXECUTABLE = "launcher"
_ICON = "AppIcon.icns"


def default_bundle_path() -> Path:
    return Path.home() / "Applications" / f"{APP_NAME}.app"


def launcher_script(python: str, config_file: Path | None, home: str | None) -> str:
    """The launcher. Every value is quoted, as any of these paths may contain spaces."""
    lines = ["#!/bin/sh"]
    if home:
        lines.append(f"export EVENTSYNC_HOME={shlex.quote(home)}")
    command = [python, "-m", "eventsync"]
    if config_file is not None:
        command += ["--config", str(config_file)]
    command.append("gui")
    lines.append(f'exec {shlex.join(command)} "$@"')
    return "\n".join(lines) + "\n"


def info_plist(*, has_icon: bool) -> dict[str, object]:
    plist: dict[str, object] = {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": _EXECUTABLE,
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": __version__,
        "CFBundleShortVersionString": __version__,
        "LSMinimumSystemVersion": MINIMUM_MACOS,
        "LSApplicationCategoryType": "public.app-category.productivity",
        "NSHighResolutionCapable": True,
    }
    if has_icon:
        plist["CFBundleIconFile"] = _ICON
    return plist


def build_bundle(
    destination: Path,
    python: str,
    *,
    config_file: Path | None = None,
    icon: Path | None = None,
    home: str | None = None,
) -> Path:
    """Write the bundle, replacing any earlier one in a single step.

    Only a bundle this function could have written is replaced, so a mistaken path cannot
    delete anything else.
    """
    if destination.exists() and not _is_our_bundle(destination):
        raise FileExistsError(f"{destination} exists and isn't an eventsync launcher")
    destination.parent.mkdir(parents=True, exist_ok=True)
    build = Path(tempfile.mkdtemp(dir=destination.parent, prefix=f".{destination.name}."))
    try:
        contents = build / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Resources").mkdir()
        with (contents / "Info.plist").open("wb") as handle:
            plistlib.dump(info_plist(has_icon=icon is not None), handle)
        executable = contents / "MacOS" / _EXECUTABLE
        executable.write_text(launcher_script(python, config_file, home), encoding="utf-8")
        executable.chmod(0o755)
        if icon is not None:
            shutil.copyfile(icon, contents / "Resources" / _ICON)
        build.chmod(0o755)
        if destination.exists():
            shutil.rmtree(destination)
        build.replace(destination)
    except BaseException:
        shutil.rmtree(build, ignore_errors=True)
        raise
    return destination


def _is_our_bundle(path: Path) -> bool:
    try:
        with (path / "Contents" / "Info.plist").open("rb") as handle:
            return bool(plistlib.load(handle).get("CFBundleIdentifier") == BUNDLE_ID)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return False


def remove_bundle(path: Path) -> bool:
    if not _is_our_bundle(path):
        return False
    shutil.rmtree(path)
    return True
