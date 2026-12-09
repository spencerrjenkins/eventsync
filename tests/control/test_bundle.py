from __future__ import annotations

import plistlib
import stat
import subprocess
from pathlib import Path

import pytest

from eventsync.control.bundle import (
    BUNDLE_ID,
    build_bundle,
    info_plist,
    launcher_script,
    remove_bundle,
)


def test_plist_is_complete(tmp_path: Path) -> None:
    bundle = build_bundle(tmp_path / "eventsync.app", "/usr/bin/python3")
    with (bundle / "Contents" / "Info.plist").open("rb") as handle:
        plist = plistlib.load(handle)
    assert plist == info_plist(has_icon=False)
    assert plist["CFBundleIdentifier"] == BUNDLE_ID
    assert plist["CFBundleExecutable"] == "launcher"


def test_launcher_is_executable_and_valid_shell(tmp_path: Path) -> None:
    bundle = build_bundle(tmp_path / "eventsync.app", "/usr/bin/python3")
    launcher = bundle / "Contents" / "MacOS" / "launcher"
    assert stat.S_IMODE(launcher.stat().st_mode) & stat.S_IXUSR
    subprocess.run(["/bin/sh", "-n", str(launcher)], check=True)  # noqa: S603


def test_paths_with_spaces_and_quotes_reach_the_program_intact(tmp_path: Path) -> None:
    """Actually runs the script, with a stand-in for Python that records its arguments."""
    folder = tmp_path / "My 'odd' $folder"
    folder.mkdir()
    recorder = folder / "python"
    output = tmp_path / "args.txt"
    recorder.write_text(
        f'#!/bin/sh\nfor a in "$@"; do echo "$a"; done > "{output}"\n'
        f'echo "$EVENTSYNC_HOME" >> "{output}"\n'
    )
    recorder.chmod(0o755)
    config = folder / "config.toml"
    script = tmp_path / "launch.sh"
    script.write_text(launcher_script(str(recorder), config, str(folder)))
    subprocess.run(["/bin/sh", str(script), "--background"], check=True)  # noqa: S603
    assert output.read_text().splitlines() == [
        "-m", "eventsync", "--config", str(config), "gui", "--background", str(folder),
    ]  # fmt: skip


def test_replaces_an_earlier_version(tmp_path: Path) -> None:
    path = tmp_path / "eventsync.app"
    build_bundle(path, "/old/python")
    build_bundle(path, "/new/python")
    assert "/new/python" in (path / "Contents" / "MacOS" / "launcher").read_text()
    assert [p.name for p in tmp_path.iterdir()] == ["eventsync.app"]


def test_will_not_overwrite_something_else(tmp_path: Path) -> None:
    other = tmp_path / "eventsync.app"
    other.mkdir()
    (other / "precious.txt").write_text("keep me")
    with pytest.raises(FileExistsError):
        build_bundle(other, "/usr/bin/python3")
    assert (other / "precious.txt").exists()


def test_will_not_remove_something_else(tmp_path: Path) -> None:
    other = tmp_path / "Other.app"
    (other / "Contents").mkdir(parents=True)
    with (other / "Contents" / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleIdentifier": "com.example.other"}, handle)
    assert remove_bundle(other) is False
    assert other.exists()


def test_removes_its_own(tmp_path: Path) -> None:
    path = build_bundle(tmp_path / "eventsync.app", "/usr/bin/python3")
    assert remove_bundle(path) is True
    assert not path.exists()


def test_includes_the_icon_when_given(tmp_path: Path) -> None:
    icon = tmp_path / "x.icns"
    icon.write_bytes(b"icon")
    path = build_bundle(tmp_path / "eventsync.app", "/usr/bin/python3", icon=icon)
    assert (path / "Contents" / "Resources" / "AppIcon.icns").read_bytes() == b"icon"
