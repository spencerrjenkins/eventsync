"""Colors and the small amount of custom styling, derived from the live system appearance.

Native controls stay native: the style sheet selects only by object name, so it can never
restyle a button or a field by accident.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette

from eventsync.control.problems import Severity
from eventsync.control.status import Level


@dataclass(frozen=True, slots=True)
class Tokens:
    dark: bool
    window: str
    sidebar: str
    group: str
    separator: str
    text: str
    secondary: str
    selection: str
    selection_text: str
    green: str
    orange: str
    red: str
    blue: str
    gray: str


# Apple's "accessible" system color variants, chosen to reach 4.5:1 on the backgrounds below.
_LIGHT = Tokens(
    dark=False,
    window="#F5F5F7",
    sidebar="#E9E9EC",
    group="#FFFFFF",
    separator="#D9D9DE",
    text="#1D1D1F",
    secondary="#5E5E63",
    selection="#D2D2D8",
    selection_text="#1D1D1F",
    green="#1B7A34",
    orange="#A34700",
    red="#C5000F",
    blue="#0050D0",
    gray="#5E5E63",
)
_DARK = Tokens(
    dark=True,
    window="#1E1E20",
    sidebar="#2A2A2D",
    group="#2C2C2F",
    separator="#3D3D41",
    text="#F5F5F7",
    secondary="#ABABB1",
    selection="#47474C",
    selection_text="#F5F5F7",
    green="#30D158",
    orange="#FFB340",
    red="#FF7B72",
    blue="#64A8FF",
    gray="#ABABB1",
)


def is_dark() -> bool:
    app = QGuiApplication.instance()
    if isinstance(app, QGuiApplication):
        scheme = app.styleHints().colorScheme()
        if scheme != Qt.ColorScheme.Unknown:
            return scheme == Qt.ColorScheme.Dark
        return app.palette().color(QPalette.ColorRole.Window).lightness() < 128
    return False


def tokens() -> Tokens:
    return _DARK if is_dark() else _LIGHT


def all_tokens() -> tuple[Tokens, Tokens]:
    return _LIGHT, _DARK


def level_color(level: Level, theme: Tokens | None = None) -> str:
    theme = theme or tokens()
    return {
        Level.OK: theme.green,
        Level.SYNCING: theme.blue,
        Level.PAUSED: theme.orange,
        Level.WARNING: theme.orange,
        Level.ATTENTION: theme.red,
        Level.OFF: theme.gray,
        Level.SETUP: theme.blue,
    }[level]


def severity_color(severity: Severity, theme: Tokens | None = None) -> str:
    theme = theme or tokens()
    return {
        Severity.ERROR: theme.red,
        Severity.WARNING: theme.orange,
        Severity.INFO: theme.blue,
    }[severity]


def contrast_ratio(foreground: str, background: str) -> float:
    """The WCAG 2 contrast ratio between two colors."""

    def luminance(value: str) -> float:
        color = QColor(value)

        def channel(component: float) -> float:
            if component <= 0.03928:
                return component / 12.92
            return float(((component + 0.055) / 1.055) ** 2.4)

        return (
            0.2126 * channel(color.redF())
            + 0.7152 * channel(color.greenF())
            + 0.0722 * channel(color.blueF())
        )

    lighter, darker = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def style_sheet(theme: Tokens | None = None) -> str:
    t = theme or tokens()
    return f"""
    QWidget#Page, QWidget#PageBody, QDialog#Assistant {{ background: {t.window}; }}
    QScrollArea#PageScroll {{ background: {t.window}; border: none; }}
    QWidget#SidebarPanel {{ background: {t.sidebar}; }}
    QListWidget#Sidebar {{
        background: {t.sidebar};
        border: none;
        outline: 0;
        padding: 8px;
        font-size: 13px;
        color: {t.text};
    }}
    QListWidget#Sidebar::item {{
        padding: 7px 8px;
        border-radius: 7px;
        margin: 1px 0;
        color: {t.text};
    }}
    QListWidget#Sidebar::item:selected {{
        background: {t.selection};
        color: {t.selection_text};
    }}
    QFrame#Group {{
        background: {t.group};
        border: 1px solid {t.separator};
        border-radius: 10px;
    }}
    QFrame#Separator {{ background: {t.separator}; border: none; max-height: 1px; }}
    QLabel#PageTitle {{ font-size: 22px; font-weight: 700; color: {t.text}; }}
    QLabel#Headline {{ font-size: 20px; font-weight: 600; color: {t.text}; }}
    QLabel#SectionTitle {{ font-size: 13px; font-weight: 600; color: {t.text}; }}
    QLabel#RowTitle {{ font-size: 13px; color: {t.text}; }}
    QLabel#Secondary {{ font-size: 12px; color: {t.secondary}; }}
    QLabel#Body {{ font-size: 13px; color: {t.text}; }}
    QLabel#BigNumber {{ font-size: 24px; font-weight: 600; color: {t.text}; }}
    QLabel#Error {{ font-size: 12px; color: {t.red}; }}
    QLabel#StepCurrent {{ font-size: 13px; font-weight: 600; color: {t.text}; }}
    QLabel#StepOther {{ font-size: 13px; color: {t.secondary}; }}
    QWidget#AssistantSteps {{ background: {t.sidebar}; }}
    QPlainTextEdit#LogView {{
        font-family: Menlo, monospace;
        font-size: 11px;
        background: {t.group};
        color: {t.text};
        border: 1px solid {t.separator};
        border-radius: 8px;
    }}
    """
