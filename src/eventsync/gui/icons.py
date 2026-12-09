"""Icons: SF Symbols where the platform has them, plus the drawn application icon."""

from __future__ import annotations

import subprocess
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QGuiApplication,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)


def symbol(name: str) -> QIcon:
    """An SF Symbol by name. Null on platforms without them, which callers must tolerate."""
    return QIcon.fromTheme(name)


def tinted(name: str, color: str, size: int = 20) -> QPixmap:
    """An SF Symbol in one color, or a plain dot where symbols are unavailable."""
    ratio = 2.0
    app = QGuiApplication.instance()
    if isinstance(app, QGuiApplication):
        ratio = app.devicePixelRatio() or 2.0
    pixels = round(size * ratio)
    result = QPixmap(pixels, pixels)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    base = symbol(name).pixmap(pixels, pixels)
    if base.isNull():
        painter.setBrush(QColor(color))
        painter.setPen(Qt.PenStyle.NoPen)
        inset = pixels * 0.2
        painter.drawEllipse(QRectF(inset, inset, pixels - 2 * inset, pixels - 2 * inset))
    else:
        painter.drawPixmap(result.rect(), base)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(result.rect(), QColor(color))
    painter.end()
    result.setDevicePixelRatio(ratio)
    return result


def menu_bar_icon(name: str) -> QIcon:
    """A template icon, which the system recolors to suit the menu bar."""
    icon = symbol(name)
    if icon.isNull():
        icon = QIcon(_app_icon_pixmap(44))
    icon.setIsMask(True)
    return icon


def _draw_app_icon(painter: QPainter, size: int) -> None:
    """A white calendar page with a check, on a blue tile, on Apple's icon grid."""
    scale = size / 1024
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    tile = QRectF(100 * scale, 100 * scale, 824 * scale, 824 * scale)
    gradient = QLinearGradient(QPointF(0, tile.top()), QPointF(0, tile.bottom()))
    gradient.setColorAt(0.0, QColor("#2F7BF6"))
    gradient.setColorAt(1.0, QColor("#1647B8"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(gradient))
    painter.drawRoundedRect(tile, 185 * scale, 185 * scale)

    page = QRectF(262 * scale, 292 * scale, 500 * scale, 470 * scale)
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawRoundedRect(page, 64 * scale, 64 * scale)

    header = QPainterPath()
    header.addRoundedRect(page, 64 * scale, 64 * scale)
    band = QPainterPath()
    band.addRect(QRectF(page.left(), page.top(), page.width(), 118 * scale))
    painter.setBrush(QColor("#E5484D"))
    painter.drawPath(header.intersected(band))

    painter.setBrush(QColor("#FFFFFF"))
    for x in (380, 644):
        painter.drawRoundedRect(
            QRectF((x - 20) * scale, 258 * scale, 40 * scale, 96 * scale), 20 * scale, 20 * scale
        )

    pen = QPen(QColor("#1647B8"), 64 * scale)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    check = QPainterPath(QPointF(394 * scale, 584 * scale))
    check.lineTo(QPointF(482 * scale, 668 * scale))
    check.lineTo(QPointF(636 * scale, 494 * scale))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(check)


def _app_icon_image(size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    _draw_app_icon(painter, size)
    painter.end()
    return image


def _app_icon_pixmap(size: int) -> QPixmap:
    return QPixmap.fromImage(_app_icon_image(size))


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (64, 128, 256, 512):
        icon.addPixmap(_app_icon_pixmap(size))
    return icon


def build_icns(folder: Path) -> Path | None:
    """Render the icon into an ``.icns`` file. None if the system tool is unavailable."""
    iconset = folder / "AppIcon.iconset"
    iconset.mkdir()
    for points in (16, 32, 128, 256, 512):
        _app_icon_image(points).save(str(iconset / f"icon_{points}x{points}.png"))
        _app_icon_image(points * 2).save(str(iconset / f"icon_{points}x{points}@2x.png"))
    output = folder / "AppIcon.icns"
    try:
        subprocess.run(  # noqa: S603 - fixed program; the arguments are our own paths.
            ["/usr/bin/iconutil", "-c", "icns", str(iconset), "-o", str(output)],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return output
