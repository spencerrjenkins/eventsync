"""Small building blocks, so that every page has the same structure and spacing."""

from __future__ import annotations

import html
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Generic, TypeVar, cast

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from eventsync.domain.urls import is_web_url
from eventsync.gui import icons, theme

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Tables sort by this rather than by displayed text: "Wed, Jan 6" isn't before "Wed, Dec 30".
SORT_ROLE = Qt.ItemDataRole.UserRole + 1

PAGE_MARGIN = 28
SPACING = 16


def label(text: str = "", name: str = "Body", *, wrap: bool = True) -> QLabel:
    widget = QLabel(text)
    widget.setObjectName(name)
    widget.setWordWrap(wrap)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if wrap:
        widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return widget


def link_label(html: str) -> QLabel:
    """Rich text with links opened in the browser. Use only with text this program wrote."""
    widget = QLabel(html)
    widget.setObjectName("Body")
    widget.setWordWrap(True)
    widget.setTextFormat(Qt.TextFormat.RichText)
    widget.setOpenExternalLinks(True)
    return widget


def separator() -> QFrame:
    line = QFrame()
    line.setObjectName("Separator")
    line.setFixedHeight(1)
    return line


class Group(QFrame):
    """A rounded container of rows, as in System Settings."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Group")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._count = 0

    def add(self, widget: QWidget) -> QWidget:
        if self._count:
            self._layout.addWidget(separator())
        self._layout.addWidget(widget)
        self._count += 1
        return widget

    def clear(self) -> None:
        while (item := self._layout.takeAt(0)) is not None:
            child = item.widget()
            if child is not None:
                child.setParent(None)
                child.deleteLater()
        self._count = 0


class Row(QWidget):
    """A title with optional detail on the left, and controls on the right."""

    def __init__(
        self,
        title: str,
        detail: str = "",
        trailing: Sequence[QWidget] = (),
        *,
        leading: QWidget | None = None,
    ) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(12)
        if leading is not None:
            layout.addWidget(leading, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.title = label(title, "RowTitle")
        self.detail = label(detail, "Secondary")
        self.detail.setVisible(bool(detail))
        text.addWidget(self.title)
        text.addWidget(self.detail)
        layout.addLayout(text, 1)
        for widget in trailing:
            layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_detail(self, text: str) -> None:
        self.detail.setText(text)
        self.detail.setVisible(bool(text))


class SymbolLabel(QLabel):
    """A tinted symbol that keeps a text alternative for VoiceOver."""

    def __init__(self, name: str, color: str, *, size: int = 20, description: str = "") -> None:
        super().__init__()
        self.setFixedSize(size + 4, size + 4)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_symbol(name, color, size=size, description=description)

    def set_symbol(self, name: str, color: str, *, size: int = 20, description: str = "") -> None:
        self.setPixmap(icons.tinted(name, color, size))
        if description:
            self.setAccessibleName(description)


class Page(QWidget):
    """A sidebar destination: a title, then scrolling content."""

    def __init__(self, title: str, *, scrolls: bool = True, subtitle: str = "") -> None:
        super().__init__()
        self.setObjectName("Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.page_title = title
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.body = QWidget()
        self.body.setObjectName("PageBody")
        self.body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.content = QVBoxLayout(self.body)
        self.content.setContentsMargins(PAGE_MARGIN, 22, PAGE_MARGIN, PAGE_MARGIN)
        self.content.setSpacing(SPACING)
        self.header = QHBoxLayout()
        self.header.setSpacing(8)
        self.title_label = label(title, "PageTitle", wrap=False)
        self.title_label.setAccessibleName(f"{title} page")
        self.header.addWidget(self.title_label)
        self.header.addStretch(1)
        self.content.addLayout(self.header)
        if subtitle:
            self.content.addWidget(label(subtitle, "Secondary"))
        if scrolls:
            scroll = QScrollArea()
            scroll.setObjectName("PageScroll")
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(self.body)
            outer.addWidget(scroll)
        else:
            outer.addWidget(self.body)

    def on_shown(self) -> None:
        """Called whenever this page becomes the visible one."""


class EmptyState(QWidget):
    """Says what will appear here, and how to make that happen."""

    def __init__(
        self, symbol_name: str, title: str, text: str, action: QPushButton | None = None
    ) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 40, 24, 40)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon = SymbolLabel(symbol_name, theme.tokens().secondary, size=36)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
        self.heading = label(title, "SectionTitle")
        self.heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.heading)
        self.body_label = label(text, "Secondary")
        self.body_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body_label.setMaximumWidth(420)
        layout.addWidget(self.body_label, 0, Qt.AlignmentFlag.AlignHCenter)
        if action is not None:
            layout.addSpacing(6)
            layout.addWidget(action, 0, Qt.AlignmentFlag.AlignHCenter)

    def set_text(self, title: str, text: str) -> None:
        self.heading.setText(title)
        self.body_label.setText(text)


def button(
    text: str, on_click: Callable[[], None] | None = None, *, primary: bool = False
) -> QPushButton:
    widget = QPushButton(text)
    widget.setAutoDefault(False)
    if primary:
        widget.setDefault(True)
    if on_click is not None:
        widget.clicked.connect(lambda _checked=False: on_click())
    return widget


@dataclass(frozen=True, slots=True)
class Column(Generic[T]):
    """How to show a column, and what to sort it by if that isn't the displayed text."""

    title: str
    display: Callable[[T], object]
    sort_key: Callable[[T], object] | None = None


class RowsModel(QAbstractTableModel, Generic[T]):
    """A read-only table of plain Python rows, described by columns."""

    def __init__(
        self,
        columns: Sequence[Column[T]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._columns = list(columns)
        self.rows: list[T] = []

    def set_rows(self, rows: Sequence[T]) -> None:
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008, N802
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008, N802
        return 0 if parent.isValid() else len(self._columns)

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if not index.isValid():
            return None
        column = self._columns[index.column()]
        row = self.rows[index.row()]
        if role == SORT_ROLE:
            key = column.sort_key(row) if column.sort_key else column.display(row)
            if isinstance(key, datetime):
                return key.timestamp()
            return key.casefold() if isinstance(key, str) else key
        value = column.display(row)
        if role == Qt.ItemDataRole.DisplayRole:
            return "" if value is None else str(value)
        if role == Qt.ItemDataRole.ToolTipRole:
            return None if value is None else plain_tooltip(str(value))
        if role == Qt.ItemDataRole.UserRole:
            return self.rows[index.row()]
        return None

    def headerData(  # noqa: N802
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self._columns[section].title
        return None


def configure_table(
    table: QTableView, *, stretch: int = 0, name: str = "", fixed: dict[int, int] | None = None
) -> None:
    """Native-looking table: whole-row selection, no grid, one column taking spare width."""
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setWordWrap(False)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(24)
    table.setFrameShape(QFrame.Shape.NoFrame)
    header = table.horizontalHeader()
    header.setHighlightSections(False)
    header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    header.setStretchLastSection(False)
    for column, width in (fixed or {}).items():
        table.setColumnWidth(column, width)
    header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    if name:
        table.setAccessibleName(name)


def clear_layout(layout: QLayout) -> None:
    while (item := layout.takeAt(0)) is not None:
        child = item.widget()
        if child is not None:
            child.setParent(None)
            child.deleteLater()
        nested = item.layout()
        if nested is not None:
            clear_layout(nested)


def add_row(layout: QLayout, *widgets: QWidget, stretch_before: bool = False) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(8)
    if stretch_before:
        row.addStretch(1)
    for widget in widgets:
        row.addWidget(widget)
    cast(QBoxLayout, layout).addLayout(row)
    return row


def open_url(url: str) -> None:
    """Open a web page. Anything else is refused, as links can come from a site's listings."""
    if is_web_url(url):
        QDesktopServices.openUrl(QUrl(url))
    else:
        logger.warning("refused_to_open url=%r", url)


def plain_tooltip(text: str) -> str:
    """A tooltip showing exactly this text. Qt would otherwise treat text like HTML as HTML."""
    return f"<p>{html.escape(text)}</p>"


def reveal(path: str) -> None:
    """Show a file in the Finder, or open its folder if it doesn't exist yet."""
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def bold(widget: QLabel) -> QLabel:
    font: QFont = widget.font()
    font.setBold(True)
    widget.setFont(font)
    return widget


def confirm(
    parent: QWidget | None,
    title: str,
    text: str,
    action: str,
    *,
    destructive: bool = False,
) -> bool:
    """Ask with a sheet whose button names the action. Cancel is the safe default."""
    box = QMessageBox(parent)
    box.setWindowModality(Qt.WindowModality.WindowModal)
    box.setIcon(QMessageBox.Icon.Warning if destructive else QMessageBox.Icon.Question)
    box.setText(title)
    box.setInformativeText(text)
    accept = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel if destructive else accept)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is accept


def show_error(parent: QWidget | None, title: str, text: str) -> None:
    box = QMessageBox(parent)
    box.setWindowModality(Qt.WindowModality.WindowModal)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setText(title)
    box.setInformativeText(text)
    box.addButton(QMessageBox.StandardButton.Ok)
    box.exec()
