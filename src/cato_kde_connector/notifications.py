"""KDE desktop notifications.

``notify-send`` is used when available (it integrates with Plasma's history and
Do-Not-Disturb); otherwise the tray icon's own bubble is used. Notifications
are throttled per event so a flapping connection cannot spam the desktop.
"""

from __future__ import annotations

import shutil
import subprocess
import time

from PySide6.QtWidgets import QSystemTrayIcon

from .config import APP_ID, APP_NAME, Config
from .icons import app_icon_path
from .logger import get_logger

URGENCY_LOW = "low"
URGENCY_NORMAL = "normal"
URGENCY_CRITICAL = "critical"

#: Same event will not be re-sent within this many seconds.
_THROTTLE_SECONDS = 20.0


class Notifier:
    def __init__(self, config: Config, tray: QSystemTrayIcon | None = None) -> None:
        self.config = config
        self.tray = tray
        self.log = get_logger()
        self._notify_send = shutil.which("notify-send")
        self._last_sent: dict[str, tuple[float, str]] = {}

    def notify(
        self,
        event: str,
        title: str,
        body: str = "",
        urgency: str = URGENCY_NORMAL,
        force: bool = False,
    ) -> None:
        """Show a notification for ``event`` if it is enabled and not throttled."""
        if not self.config.notifications_enabled:
            return
        if not force and event not in self.config.notify_events:
            self.log.debug("notification %r suppressed by configuration", event)
            return

        now = time.monotonic()
        previous = self._last_sent.get(event)
        if not force and previous and now - previous[0] < _THROTTLE_SECONDS and previous[1] == body:
            self.log.debug("notification %r throttled", event)
            return
        self._last_sent[event] = (now, body)

        self.log.info("notify[%s] %s - %s", event, title, body.replace("\n", " ") or "")
        if self._send_via_notify_send(title, body, urgency):
            return
        self._send_via_tray(title, body, urgency)

    # ------------------------------------------------------------------
    def _send_via_notify_send(self, title: str, body: str, urgency: str) -> bool:
        if not self._notify_send:
            return False
        argv = [
            self._notify_send,
            "--app-name", APP_NAME,
            "--urgency", urgency,
            f"--hint=string:desktop-entry:{APP_ID}",
        ]
        icon = app_icon_path()
        if icon:
            argv += ["--icon", icon]
        argv += [title, body]
        try:
            subprocess.run(
                argv,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            self.log.warning("notify-send failed (%s), falling back to tray bubble", exc)
            return False

    def _send_via_tray(self, title: str, body: str, urgency: str) -> None:
        if self.tray is None:
            return
        level = (
            QSystemTrayIcon.MessageIcon.Critical
            if urgency == URGENCY_CRITICAL
            else QSystemTrayIcon.MessageIcon.Information
        )
        self.tray.showMessage(title, body, level, 6000)
