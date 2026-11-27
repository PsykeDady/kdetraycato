"""System tray presence: icon, tooltip and context menu.

This class is purely presentational - it emits intent signals and never runs a
command itself. :class:`~cato_kde_connector.app.CatoTrayApplication` wires the
signals to the worker.
"""

from __future__ import annotations

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QAction, QCursor
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .config import APP_NAME, Config
from .icons import app_icon, tray_icon
from .logger import get_logger
from .parser import ConnectionState, StatusSnapshot


class TrayIcon(QSystemTrayIcon):
    connectRequested = Signal()
    disconnectRequested = Signal()
    restartRequested = Signal()
    statusRequested = Signal()
    settingsRequested = Signal()
    openLogRequested = Signal()
    authLinkRequested = Signal()
    toggleRequested = Signal()
    quitRequested = Signal()

    def __init__(self, config: Config, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._snapshot = StatusSnapshot()
        self._busy_label = ""
        # Last SSO link seen, kept after status stops showing it (see
        # :meth:`set_saved_auth_url`).
        self._saved_auth_url = ""

        # Distinguishes a single click from the first half of a double click.
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.timeout.connect(self._on_single_click)

        self.setIcon(tray_icon(ConnectionState.UNKNOWN, config.icon_theme))
        self._build_menu()
        self.activated.connect(self._on_activated)
        self._refresh_view()

    # ------------------------------------------------------------------
    def _build_menu(self) -> None:
        menu = QMenu()

        self.header_action = QAction(f"{APP_NAME}: starting...", menu)
        self.header_action.setEnabled(False)
        menu.addAction(self.header_action)
        menu.addSeparator()

        self.connect_action = QAction("Connect", menu)
        self.connect_action.triggered.connect(self.connectRequested)
        menu.addAction(self.connect_action)

        self.disconnect_action = QAction("Disconnect", menu)
        self.disconnect_action.triggered.connect(self.disconnectRequested)
        menu.addAction(self.disconnect_action)

        self.restart_action = QAction("Restart Client", menu)
        self.restart_action.setToolTip(
            "systemctl restart cato-client (aborts the running command)"
        )
        self.restart_action.triggered.connect(self.restartRequested)
        menu.addAction(self.restart_action)

        self.status_action = QAction("Status...", menu)
        self.status_action.triggered.connect(self.statusRequested)
        menu.addAction(self.status_action)

        menu.addSeparator()
        self.auth_action = QAction("Copy authentication link", menu)
        self.auth_action.triggered.connect(self.authLinkRequested)
        self.auth_action.setVisible(False)
        menu.addAction(self.auth_action)

        self.settings_action = QAction("Settings...", menu)
        self.settings_action.triggered.connect(self.settingsRequested)
        menu.addAction(self.settings_action)

        self.log_action = QAction("Open log file", menu)
        self.log_action.triggered.connect(self.openLogRequested)
        menu.addAction(self.log_action)

        menu.addSeparator()
        self.quit_action = QAction("Quit", menu)
        self.quit_action.triggered.connect(self.quitRequested)
        menu.addAction(self.quit_action)

        self.setContextMenu(menu)

    # ------------------------------------------------------------------
    # state updates
    # ------------------------------------------------------------------
    def update_snapshot(self, snapshot: StatusSnapshot) -> None:
        self._snapshot = snapshot
        self._refresh_view()

    def set_busy(self, busy: bool, label: str = "") -> None:
        self._busy_label = label if busy else ""
        self._refresh_view()

    def set_saved_auth_url(self, url: str) -> None:
        """Offer the last SSO link seen, even after status stopped showing it.

        The daemon prints the link only for a few seconds; once gone it may
        still work, or may have expired - the menu entry says so.
        """
        self._saved_auth_url = url
        self._refresh_view()

    @property
    def saved_auth_url(self) -> str:
        return self._saved_auth_url

    def apply_config(self, config: Config) -> None:
        self.config = config
        self._refresh_view()

    @property
    def snapshot(self) -> StatusSnapshot:
        return self._snapshot

    def _refresh_view(self) -> None:
        snap = self._snapshot
        state = ConnectionState.CONNECTING if self._busy_label else snap.state

        self.setIcon(tray_icon(state, self.config.icon_theme))
        self.setToolTip(self._tooltip())

        header = self._busy_label or f"Status: {snap.state.label}"
        self.header_action.setText(f"{APP_NAME} - {header}")

        busy = bool(self._busy_label)
        online = snap.state.is_online
        self.connect_action.setEnabled(not busy and not online)
        self.disconnect_action.setEnabled(not busy and snap.state is not ConnectionState.DISCONNECTED)
        # Never disabled, in any state: restarting the service is the only way
        # out of a wedged client, and that is exactly when a command is in
        # flight and everything else is greyed out. The worker aborts whatever
        # is running and serves the restart first.
        self.restart_action.setEnabled(True)
        self.status_action.setEnabled(not busy)

        has_link = bool(snap.auth_url or self._saved_auth_url)
        self.auth_action.setVisible(has_link and snap.state.needs_user_action)
        self.auth_action.setText(
            "Copy authentication link"
            if snap.auth_url
            else "Copy last authentication link (may be expired)"
        )

    def _tooltip(self) -> str:
        tooltip = self._snapshot.tooltip(fallback_user=self.config.username)
        if self._busy_label:
            # Labels that already end in a parenthesis carry their own detail
            # (e.g. an elapsed-seconds counter), so no ellipsis is appended.
            suffix = "" if self._busy_label.endswith(")") else "..."
            tooltip += f"\n{self._busy_label}{suffix}"
        return tooltip

    # ------------------------------------------------------------------
    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # Logged because which reasons actually arrive depends on the tray
        # implementation: with StatusNotifierItem (Plasma) a left click comes in
        # as Trigger and DoubleClick is usually never delivered at all, while the
        # legacy XEmbed tray does deliver DoubleClick.
        get_logger().debug("tray activated: reason=%s", reason.name)

        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            # A double click always arrives as Trigger first: cancel that.
            self._click_timer.stop()
            self.toggleRequested.emit()
        elif reason == QSystemTrayIcon.ActivationReason.Trigger:
            action = self.config.left_click_action
            if action == "none":
                return
            if action == "toggle":
                # No ambiguity to resolve: same action either way.
                self.toggleRequested.emit()
                return
            # Wait out the double-click interval before acting on a single click.
            self._click_timer.start(QApplication.doubleClickInterval())
        elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            self.statusRequested.emit()

    def _on_single_click(self) -> None:
        action = self.config.left_click_action
        if action == "status":
            self.statusRequested.emit()
        elif action == "menu":
            menu = self.contextMenu()
            if menu is not None:
                menu.popup(QCursor.pos())


def window_icon():
    return app_icon()
