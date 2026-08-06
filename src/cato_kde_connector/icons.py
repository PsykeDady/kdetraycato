"""Tray icons.

The default colour theme uses the official Cato client PNGs when they are
available. The mono theme still renders ``resources/icon-template.svg`` with a
state badge, and both paths keep the existing painted fallback.
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .parser import ConnectionState

def _find_resources_dir() -> Path:
    """Resources work from a checkout, from ~/.local/share and from /usr/share."""
    env_dir = os.environ.get("CATO_KDE_RESOURCES")
    candidates = [Path(env_dir)] if env_dir else []
    here = Path(__file__).resolve()
    candidates += [
        here.parent.parent.parent / "resources",  # git checkout: <root>/resources
        here.parent / "resources",                # bundled inside the package
        Path.home() / ".local" / "share" / "cato-kde-connector" / "resources",
        Path("/usr/share/cato-kde-connector/resources"),
    ]
    for candidate in candidates:
        if (candidate / "icon-template.svg").exists() or (candidate / "icon.svg").exists():
            return candidate
    return candidates[-1]


RESOURCES_DIR = _find_resources_dir()
TEMPLATE_FILE = RESOURCES_DIR / "icon-template.svg"
APP_ICON_FILE = RESOURCES_DIR / "icon.svg"

#: Official Cato client icons, when available.
STATE_IMAGE_FILES: dict[ConnectionState, str] = {
    ConnectionState.CONNECTED: "cato-ok.png",
    ConnectionState.CONNECTING: "cato-warning.png",
    ConnectionState.AUTH_REQUIRED: "cato-warning.png",
    ConnectionState.SESSION_EXPIRED: "cato-warning.png",
    ConnectionState.DISCONNECTED: "cato-disconnected.png",
    ConnectionState.DAEMON_DOWN: "cato-error.png",
    ConnectionState.ERROR: "cato-error.png",
    ConnectionState.UNKNOWN: "cato-disconnected-error.png",
}

#: Tray colour per state - green / yellow / red / black as requested.
STATE_COLORS: dict[ConnectionState, str] = {
    ConnectionState.CONNECTED: "#27ae60",        # green
    ConnectionState.CONNECTING: "#f1c40f",       # yellow
    ConnectionState.AUTH_REQUIRED: "#e67e22",    # orange: user action needed
    ConnectionState.SESSION_EXPIRED: "#e67e22",
    ConnectionState.DISCONNECTED: "#c0392b",     # red
    ConnectionState.DAEMON_DOWN: "#2c3e50",      # near black: broken client
    ConnectionState.ERROR: "#1c1c1c",            # black
    ConnectionState.UNKNOWN: "#7f8c8d",          # grey
}

MONO_BODY = "#8d8d8d"
_SIZES = (16, 22, 24, 32, 48, 64, 128)
_cache: dict[tuple[ConnectionState, str], QIcon] = {}


def state_color(state: ConnectionState) -> QColor:
    return QColor(STATE_COLORS.get(state, STATE_COLORS[ConnectionState.UNKNOWN]))


def tray_icon(state: ConnectionState, theme: str = "color") -> QIcon:
    """Return (and cache) the tray icon for ``state``."""
    key = (state, theme)
    if key in _cache:
        return _cache[key]

    accent = STATE_COLORS.get(state, STATE_COLORS[ConnectionState.UNKNOWN])
    if theme != "mono":
        icon = _official_icon(state)
        if icon is not None:
            _cache[key] = icon
            return icon
        body, badge_opacity = accent, "0"
    else:
        body, badge_opacity = MONO_BODY, "1"

    icon = _render_svg(body, accent, badge_opacity)
    if icon is None:
        icon = _paint_fallback(QColor(body), QColor(accent), theme == "mono")

    _cache[key] = icon
    return icon


def _official_icon(state: ConnectionState) -> QIcon | None:
    filename = STATE_IMAGE_FILES.get(state)
    if not filename:
        return None
    path = RESOURCES_DIR / filename
    if not path.exists():
        return None
    icon = QIcon(str(path))
    return icon if not icon.isNull() else None

def app_icon() -> QIcon:
    """Icon for dialogs and notifications."""
    if APP_ICON_FILE.exists():
        return QIcon(str(APP_ICON_FILE))
    return tray_icon(ConnectionState.UNKNOWN)


def app_icon_path() -> str:
    """Absolute path passed to ``notify-send -i``."""
    return str(APP_ICON_FILE) if APP_ICON_FILE.exists() else ""


def clear_cache() -> None:
    _cache.clear()


# --------------------------------------------------------------------------
def _render_svg(body: str, accent: str, badge_opacity: str) -> QIcon | None:
    try:
        template = TEMPLATE_FILE.read_text(encoding="utf-8")
    except OSError:
        return None

    svg = (
        template.replace("__BODY__", body)
        .replace("__ACCENT__", accent)
        .replace("__BADGE_OPACITY__", badge_opacity)
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    if not renderer.isValid():
        return None

    icon = QIcon()
    for size in _SIZES:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def _paint_fallback(body: QColor, accent: QColor, mono: bool) -> QIcon:
    """Minimal shield + badge drawn by hand, used only if the SVG is gone."""
    icon = QIcon()
    for size in _SIZES:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)

        s = size / 64.0
        shield = QPainterPath()
        shield.moveTo(32 * s, 4 * s)
        shield.lineTo(56 * s, 12 * s)
        shield.lineTo(56 * s, 33 * s)
        shield.quadTo(56 * s, 50 * s, 32 * s, 60 * s)
        shield.quadTo(8 * s, 50 * s, 8 * s, 33 * s)
        shield.lineTo(8 * s, 12 * s)
        shield.closeSubpath()
        painter.setBrush(body)
        painter.drawPath(shield)

        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(QRectF(22 * s, 28 * s, 20 * s, 17 * s), 4 * s, 4 * s)

        if mono:
            painter.setBrush(QColor("#ffffff"))
            painter.drawEllipse(QRectF(35 * s, 35 * s, 28 * s, 28 * s))
            painter.setBrush(accent)
            painter.drawEllipse(QRectF(38 * s, 38 * s, 22 * s, 22 * s))

        painter.end()
        icon.addPixmap(pixmap)
    return icon
