"""Enforce the dependency rule from DESIGN section 3."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import eventsync

ROOT = Path(eventsync.__file__).parent

ALLOWED: dict[str, set[str]] = {
    "domain": {"domain"},
    "sync": {"domain", "sync"},
    "support": {"domain", "support"},
    "state": {"domain", "state"},
    "sources": {"domain", "sources", "support"},
    "sinks": {"domain", "sinks", "support"},
}

# Everything Qt touches. All logic stays below this line, testable with no window.
GUI_ALLOWED = {"config", "control", "daemon", "domain", "gui", "sync"}
_QT = {"PySide6", "AppKit", "Foundation", "objc"}


def internal_imports(path: Path) -> set[str]:
    """Return the top-level eventsync subpackages a module imports at runtime."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module]
        for name in names:
            parts = name.split(".")
            if parts[0] == "eventsync" and len(parts) > 1:
                found.add(parts[1])
    return found


@pytest.mark.parametrize("package", sorted(ALLOWED))
def test_package_depends_only_on_allowed_layers(package: str) -> None:
    for path in (ROOT / package).rglob("*.py"):
        illegal = internal_imports(path) - ALLOWED[package]
        assert not illegal, f"{path.relative_to(ROOT)} must not import {sorted(illegal)}"


def external_imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found


def test_only_the_gui_package_uses_qt() -> None:
    for path in ROOT.rglob("*.py"):
        if "gui" in path.relative_to(ROOT).parts:
            continue
        assert not external_imports(path) & _QT, f"{path.relative_to(ROOT)} must not import Qt"


def test_the_gui_reaches_the_engine_only_through_control() -> None:
    for path in (ROOT / "gui").rglob("*.py"):
        illegal = internal_imports(path) - GUI_ALLOWED
        assert not illegal, f"{path.relative_to(ROOT)} must not import {sorted(illegal)}"


def test_nothing_outside_the_gui_entry_point_imports_the_gui() -> None:
    for path in ROOT.rglob("*.py"):
        relative = path.relative_to(ROOT)
        if "gui" in relative.parts or relative.name == "cli.py":
            continue
        assert "gui" not in internal_imports(path), f"{relative} must not import gui"


def test_the_cli_imports_the_gui_lazily_so_qt_stays_optional() -> None:
    tree = ast.parse((ROOT / "cli.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("eventsync.gui")


def test_the_pure_planner_does_no_io() -> None:
    forbidden = {"httpx", "sqlite3", "googleapiclient", "time", "os", "random", "pathlib"}
    for name in ("planner.py", "filters.py"):
        tree = ast.parse((ROOT / "sync" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not {alias.name.split(".")[0] for alias in node.names} & forbidden
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden
