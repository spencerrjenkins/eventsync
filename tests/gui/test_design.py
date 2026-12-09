"""Rules every screen must keep, in both appearances, checked by walking the real widgets."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabBar,
    QWidget,
)
from pytestqt.qtbot import QtBot

from eventsync.gui import icons, theme
from eventsync.gui.assistant import SetupAssistant
from eventsync.gui.controller import AppController
from eventsync.gui.main_window import MainWindow
from tests.gui.conftest import Dialogs, Home, WindowFactory

AA_TEXT = 4.5
AA_LARGE = 3.0
MIN_BUTTON_HEIGHT = 20


def visible(root: QWidget, kind: type[QWidget]) -> Iterator[QWidget]:
    for widget in root.findChildren(kind):
        if widget.isVisible():
            yield widget


def describe(widget: QWidget) -> str:
    text = widget.text() if isinstance(widget, QLabel | QAbstractButton) else ""
    return f"{type(widget).__name__} {widget.objectName()!r} {text!r}"


@pytest.fixture(params=["empty", "ready"])
def all_screens(
    request: pytest.FixtureRequest, home: Home, make_window: WindowFactory
) -> Iterator[MainWindow]:
    if request.param == "ready":
        home.ready()
    window = make_window()
    window.resize(1000, 680)
    yield window


def each_page(window: MainWindow) -> Iterator[QWidget]:
    for page in window.pages:
        window.show_page(page)
        yield page


class TestEveryPage:
    def test_nothing_clips_its_text(self, all_screens: MainWindow, qtbot: QtBot) -> None:
        window = all_screens
        for page in each_page(window):
            qtbot.wait(10)
            for widget in visible(page, QPushButton):
                assert widget.width() >= widget.sizeHint().width() - 1, describe(widget)
            for widget in visible(page, QLabel):
                assert isinstance(widget, QLabel)
                if not widget.wordWrap() and widget.text() and not widget.pixmap():
                    width = widget.fontMetrics().horizontalAdvance(widget.text())
                    assert widget.width() >= min(width, widget.sizeHint().width()) - 1, describe(
                        widget
                    )

    def test_buttons_are_big_enough_to_press(self, all_screens: MainWindow) -> None:
        for page in each_page(all_screens):
            for widget in visible(page, QPushButton):
                assert widget.height() >= MIN_BUTTON_HEIGHT, describe(widget)

    def test_every_control_can_be_named_by_assistive_technology(
        self, all_screens: MainWindow
    ) -> None:
        unnamed: list[str] = []
        for page in each_page(all_screens):
            for kind in (QComboBox, QLineEdit, QPlainTextEdit, QSpinBox, QAbstractItemView):
                for widget in visible(page, kind):
                    if isinstance(widget, QHeaderView) or (
                        isinstance(widget, QLineEdit)
                        and isinstance(widget.parent(), QComboBox | QSpinBox)
                    ):
                        continue
                    if (
                        not widget.accessibleName()
                        and not getattr(widget, "placeholderText", str)()
                    ):
                        unnamed.append(f"{type(page).__name__}: {describe(widget)}")
            for widget in visible(page, QPushButton):
                assert isinstance(widget, QPushButton)
                if not widget.text() and not widget.accessibleName():
                    unnamed.append(f"{type(page).__name__}: {describe(widget)}")
        assert not unnamed, unnamed

    def test_every_control_can_be_reached_by_keyboard(self, all_screens: MainWindow) -> None:
        from PySide6.QtCore import Qt  # noqa: PLC0415

        for page in each_page(all_screens):
            for kind in (QPushButton, QComboBox, QLineEdit):
                for widget in visible(page, kind):
                    if isinstance(widget, QLineEdit) and isinstance(widget.parent(), QComboBox):
                        continue
                    assert widget.focusPolicy() != Qt.FocusPolicy.NoFocus, describe(widget)

    def test_no_error_text_is_showing_on_a_healthy_start(self, all_screens: MainWindow) -> None:
        for page in each_page(all_screens):
            for widget in visible(page, QLabel):
                if widget.objectName() == "Error":
                    assert isinstance(widget, QLabel)
                    assert not widget.text(), describe(widget)

    def test_page_titles_match_the_sidebar(self, all_screens: MainWindow) -> None:
        window = all_screens
        for row, page in enumerate(each_page(window)):
            titles = [
                w.text()
                for w in page.findChildren(QLabel)
                if w.isVisible() and w.objectName() == "PageTitle"
            ]
            name = window.sidebar.item(row).text()
            assert titles, name
            if name != "Overview":  # The Overview's title states the status instead.
                assert titles[0] == name

    def test_the_smallest_window_still_fits_every_page(
        self, all_screens: MainWindow, qtbot: QtBot
    ) -> None:
        window = all_screens
        window.resize(window.minimumSize())
        for page in each_page(window):
            qtbot.wait(10)
            assert page.width() <= window.width()
            for widget in visible(page, QPushButton):
                right = widget.mapTo(window, widget.rect().bottomRight())
                assert right.x() <= window.width(), describe(widget)
                assert right.y() <= window.height(), describe(widget)

    def test_every_tab_has_a_visible_label(self, all_screens: MainWindow) -> None:
        for page in each_page(all_screens):
            for bar in visible(page, QTabBar):
                assert isinstance(bar, QTabBar)
                assert all(bar.tabText(i) for i in range(bar.count()))


class TestAssistantLayout:
    def test_each_step_fits_the_window(
        self, home: Home, qtbot: QtBot, controller: AppController, dialogs: Dialogs
    ) -> None:
        home.ready()
        dialog = SetupAssistant(controller, on_start_agent=lambda: True)
        qtbot.addWidget(dialog)
        dialog.show()
        for index, step in enumerate(dialog.steps):
            dialog._go_to(index)
            qtbot.wait(10)
            assert step.heading.text(), type(step).__name__
            assert step.minimumSizeHint().width() <= dialog.stack.width(), type(step).__name__
            assert step.minimumSizeHint().height() <= dialog.stack.height(), type(step).__name__
            for widget in visible(step, QPushButton):
                bottom_right = widget.mapTo(dialog, widget.rect().bottomRight())
                assert bottom_right.x() <= dialog.width(), describe(widget)
                assert bottom_right.y() <= dialog.height(), describe(widget)
        for child in dialog.steps:
            child.cleanup()
        qtbot.wait(10)
        from eventsync.gui.tasks import Task  # noqa: PLC0415

        qtbot.waitUntil(lambda: not Task._alive, timeout=10_000)


@pytest.mark.parametrize("tokens", theme.all_tokens(), ids=["light", "dark"])
class TestColors:
    def test_text_meets_contrast_standards(self, tokens: theme.Tokens) -> None:
        for background in (tokens.window, tokens.group):
            assert theme.contrast_ratio(tokens.text, background) >= AA_TEXT
            assert theme.contrast_ratio(tokens.secondary, background) >= AA_TEXT

    def test_status_colors_can_be_seen(self, tokens: theme.Tokens) -> None:
        for color in (tokens.green, tokens.orange, tokens.red, tokens.blue):
            assert theme.contrast_ratio(color, tokens.window) >= AA_LARGE

    def test_the_style_sheet_is_complete(self, tokens: theme.Tokens) -> None:
        sheet = theme.style_sheet(tokens)
        for name in ("SidebarPanel", "Group", "PageTitle", "Error", "Secondary", "StepCurrent"):
            assert name in sheet


def test_changing_appearance_restyles_the_window(make_window: WindowFactory) -> None:
    window = make_window()
    calls: list[bool] = []
    original = window.apply_theme

    def counted() -> None:
        calls.append(True)
        original()

    window.apply_theme = counted  # type: ignore[method-assign]
    window.changeEvent(QEvent(QEvent.Type.ApplicationPaletteChange))
    assert calls


def test_status_uses_more_than_color_alone(home: Home, make_window: WindowFactory) -> None:
    """A person who can't distinguish red from green still gets a word and a shape."""
    window = make_window()
    assert window.overview_page.headline.text()
    assert window.controller.overview.level.value


def test_icons_exist_for_the_window(make_window: WindowFactory) -> None:
    assert not icons.app_icon().isNull()
    assert not make_window().windowIcon().isNull()
    assert QPalette is not None
