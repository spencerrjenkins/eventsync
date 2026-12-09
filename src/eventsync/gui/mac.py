"""The few macOS features Qt doesn't reach. Each does nothing if AppKit isn't available."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

try:
    from AppKit import (
        NSApp,
        NSApplicationActivationPolicyAccessory,
        NSApplicationActivationPolicyRegular,
    )
    from Foundation import NSBundle
except ImportError:  # pragma: no cover - only without the macOS extras.
    NSApp = None
    NSBundle = None
    NSApplicationActivationPolicyAccessory = NSApplicationActivationPolicyRegular = 0


def set_application_name(name: str) -> None:
    """Name the application menu. Without this it says "Python", the actual executable."""
    if NSBundle is None:  # pragma: no cover - only without the macOS extras.
        return
    try:
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = name
    except Exception as exc:  # pragma: no cover - only with an unexpected AppKit.
        logger.debug("application_name_not_set error=%r", str(exc))


def set_dock_visible(visible: bool) -> None:
    """Show the Dock icon while there's a window, and only the menu bar item otherwise."""
    if NSApp is None:  # pragma: no cover - only without the macOS extras.
        return
    application = NSApp()
    if application is None:  # pragma: no cover - only before Qt has started.
        return
    application.setActivationPolicy_(
        NSApplicationActivationPolicyRegular if visible else NSApplicationActivationPolicyAccessory
    )
    if visible:
        application.activateIgnoringOtherApps_(True)
