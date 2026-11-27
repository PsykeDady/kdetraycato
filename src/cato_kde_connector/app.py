"""Application object: wires tray, worker, notifications and configuration."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from . import icons
from .config import APP_ID, APP_NAME, CONFIG_FILE, LOG_FILE, Config
from .dialogs import SettingsDialog, StatusDialog, ask_username
from .logger import get_logger, set_level
from .monitor import Monitor
from .notifications import URGENCY_CRITICAL, URGENCY_LOW, URGENCY_NORMAL, Notifier
from .parser import ConnectionState, StatusSnapshot
from .tray import TrayIcon


class CatoTrayApplication(QObject):
    #: A status call normally answers in about a second. Past this many seconds a
    #: silent poll is treated as suspicious and the tray says so, instead of
    #: keeping the last known state on screen while the client is wedged.
    SLOW_POLL_SECONDS = 5

    def __init__(self, app: QApplication, config: Config, config_path: Path | None = None) -> None:
        super().__init__()
        self.app = app
        self.config = config
        self.config_path = config_path or CONFIG_FILE
        self.log = get_logger()

        self.tray = TrayIcon(config)
        self.notifier = Notifier(config, tray=self.tray)
        self.monitor = Monitor(config, parent=self)

        self._previous_state: ConnectionState | None = None
        self._expected_disconnect = False
        self._quitting = False
        self._status_dialog: StatusDialog | None = None
        self._auto_reconnect_in_progress = False
        self._auto_reconnect_blocked = False

        # Watches the running command so a hung silent poll becomes visible.
        self._poll_started_at: float | None = None
        self._slow_poll_shown = False
        self._poll_watch_timer = QTimer(self)
        self._poll_watch_timer.setInterval(1000)
        self._poll_watch_timer.timeout.connect(self._on_poll_watch_tick)

        # Riconnette solo dopo una caduta non richiesta dall'utente e mai
        # quando serve una nuova autenticazione: `cato-sdp start` aprirebbe il
        # browser per l'SSO, e di notte resterebbe appeso fino al timeout. Il
        # timer evita di lanciare `start` nello stesso istante in cui il client
        # Cato sta ancora chiudendo il tunnel.
        self._auto_reconnect_timer = QTimer(self)
        self._auto_reconnect_timer.setSingleShot(True)
        self._auto_reconnect_timer.timeout.connect(self._run_auto_reconnect)

        self._connect_signals()
        self.tray.show()

    # ------------------------------------------------------------------
    def start(self) -> None:
        self.log.info(
            "%s starting (config=%s, log=%s, privilege helper=%s)",
            APP_NAME,
            self.config_path,
            LOG_FILE,
            self.monitor.client.privilege_helper_description(resolve=False),
        )
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.log.warning("no system tray available on this desktop session")
        self.monitor.start()

    # ------------------------------------------------------------------
    def _connect_signals(self) -> None:
        self.tray.connectRequested.connect(self.on_connect)
        self.tray.disconnectRequested.connect(self.on_disconnect)
        self.tray.restartRequested.connect(self.on_restart)
        self.tray.statusRequested.connect(self.on_show_status)
        self.tray.settingsRequested.connect(self.on_settings)
        self.tray.openLogRequested.connect(self.on_open_log)
        self.tray.authLinkRequested.connect(self.on_copy_auth_link)
        self.tray.toggleRequested.connect(self.on_toggle)
        self.tray.quitRequested.connect(self.quit)

        self.monitor.statusReady.connect(self.on_status)
        self.monitor.actionFinished.connect(self.on_action_finished)
        self.monitor.busyChanged.connect(self.tray.set_busy)
        self.monitor.backendEvent.connect(self.on_backend_event)
        self.monitor.commandStarted.connect(self.on_command_started)
        self.monitor.commandFinished.connect(self.on_command_finished)

        self.app.aboutToQuit.connect(self._shutdown)

    # ------------------------------------------------------------------
    # tray actions
    # ------------------------------------------------------------------
    def on_connect(self) -> None:
        if self._use_auth_link_if_available():
            return
        username = self.config.username
        if not username:
            username = ask_username(None, "") or ""
            if not username:
                self.log.info("connect cancelled: no username provided")
                return
            self.config.replace(username=username)
            self._save_config()
        self.log.info("connect requested for %s", username)
        self._expected_disconnect = False
        # Il connect manuale e' l'utente davanti al PC: da qui in poi una caduta
        # imprevista puo' di nuovo essere recuperata da sola.
        self._unblock_auto_reconnect("manual connect")
        self.monitor.connect_vpn(username)

    def on_disconnect(self) -> None:
        self.log.info("disconnect requested")
        self._expected_disconnect = True
        self._cancel_pending_auto_reconnect()
        self.monitor.disconnect_vpn()

    def on_restart(self) -> None:
        self.log.info("manual client restart requested")
        # Sempre disponibile, anche a comando in corso: il worker interrompe
        # quello che sta girando e passa subito al restart.
        self._cancel_pending_auto_reconnect()
        self.monitor.restart_client()

    def on_toggle(self) -> None:
        if self.tray.snapshot.state.is_online:
            self.on_disconnect()
        else:
            self.on_connect()

    def on_show_status(self) -> None:
        """Open the status window, or raise it if it is already open.

        The window is non-modal so the tray keeps working, and it is refreshed by
        every poll while visible (see :meth:`on_status`).
        """
        if self._status_dialog is None:
            dialog = StatusDialog(self.tray.snapshot, self.config)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.refreshRequested.connect(lambda: self.monitor.refresh(user_initiated=True))
            dialog.destroyed.connect(self._on_status_dialog_closed)
            self._status_dialog = dialog
            dialog.show()
        else:
            self._status_dialog.show()
            self._status_dialog.raise_()
            self._status_dialog.activateWindow()

        self.monitor.refresh(user_initiated=True)

    def _on_status_dialog_closed(self) -> None:
        self._status_dialog = None

    def on_settings(self) -> None:
        dialog = SettingsDialog(
            self.config,
            self.monitor.client.privilege_helper_description(resolve=False),
        )
        if dialog.exec() != SettingsDialog.DialogCode.Accepted:
            return
        self.config.replace(**dialog.values())
        self._save_config()
        if not self.config.auto_reconnect:
            self._cancel_pending_auto_reconnect()

        set_level(self.config.log_level)
        icons.clear_cache()
        self.monitor.client.invalidate_helper_cache()
        self.tray.apply_config(self.config)
        if self._status_dialog is not None:
            self._status_dialog.apply_config(self.config)
        self.log.info(
            "settings updated (poll=%ss, timeout=%ss, helper=%s)",
            self.config.poll_interval, self.config.command_timeout, self.config.privilege_helper,
        )
        self.monitor.refresh()

    def on_open_log(self) -> None:
        if not LOG_FILE.exists():
            QMessageBox.information(None, APP_NAME, f"No log file yet at\n{LOG_FILE}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(LOG_FILE)))

    def _use_auth_link_if_available(self, snapshot: StatusSnapshot | None = None) -> bool:
        """Use the status-provided SSO link instead of running ``cato-sdp start``."""
        snapshot = snapshot or self.tray.snapshot
        if not (snapshot.auth_url and snapshot.state.needs_user_action):
            return False

        QGuiApplication.clipboard().setText(snapshot.auth_url)
        opened = QDesktopServices.openUrl(QUrl(snapshot.auth_url))
        body = (
            "The authentication link was opened in your browser and copied to the clipboard."
            if opened
            else "The authentication link was copied to the clipboard."
        )
        self.notifier.notify(
            "auth_required",
            f"{APP_NAME}: authentication link ready",
            body,
            URGENCY_NORMAL,
            force=True,
        )
        return True

    def on_copy_auth_link(self) -> None:
        url = self.tray.snapshot.auth_url or self.tray.saved_auth_url
        if not url:
            return
        QGuiApplication.clipboard().setText(url)
        self.notifier.notify(
            "session_expired",
            f"{APP_NAME}: link copied",
            "Paste the authentication link in your browser.",
            URGENCY_LOW,
            force=True,
        )

    def quit(self) -> None:
        self._quitting = True
        self.app.quit()

    # ------------------------------------------------------------------
    # worker feedback
    # ------------------------------------------------------------------
    def on_status(self, snapshot: StatusSnapshot) -> None:
        self._log_status_snapshot(snapshot)
        self._remember_auth_url(snapshot)
        self.tray.update_snapshot(snapshot)
        if self._status_dialog is not None:
            self._status_dialog.update_snapshot(snapshot)
        self._handle_transition(snapshot)

    def _remember_auth_url(self, snapshot: StatusSnapshot) -> None:
        """Tiene l'ultimo link SSO: il daemon lo mostra in status per pochi secondi.

        Va buttato quando il tunnel e' su o giu': un nuovo `start` genera un
        link diverso e quello vecchio non serve piu'.
        """
        if snapshot.auth_url:
            url = snapshot.auth_url
        elif snapshot.state.is_online or snapshot.state is ConnectionState.DISCONNECTED:
            url = ""
        else:
            return
        if url != self.tray.saved_auth_url:
            self.tray.set_saved_auth_url(url)

    def _log_status_snapshot(self, snapshot: StatusSnapshot) -> None:
        previous = self._previous_state
        changed = previous is not snapshot.state
        should_log = changed or snapshot.state.needs_user_action or snapshot.state.is_problem
        if not should_log:
            return
        transition = f"{previous.value if previous else 'none'}->{snapshot.state.value}"
        self.log.info("status %s %s", transition, snapshot.diagnostic_summary())

    def on_action_finished(self, kind: str, result, snapshot: StatusSnapshot) -> None:
        if result is None:  # a user requested status refresh
            return
        # Vale solo per questo `connect`: `on_command_finished` azzera il flag
        # subito dopo, qualunque sia l'esito.
        was_auto_reconnect = kind == "connect" and self._auto_reconnect_in_progress

        if kind == "connect" and snapshot.auth_url and snapshot.state.needs_user_action:
            self.log.info("connect redirected to authentication link from status")
            if was_auto_reconnect:
                self._block_auto_reconnect("authentication link returned by status")
            self._use_auth_link_if_available(snapshot)
            return
        if result.ok:
            self.log.info("action %s completed in %.1fs", kind, result.duration)
            return

        detail = result.output.splitlines()[-1] if result.output else f"rc={result.rc}"
        if result.timed_out:
            detail = f"timed out after {result.duration:.0f}s"
        self.log.error("action %s failed: %s", kind, detail)
        # Un reconnect automatico fallito non viene ritentato: se il primo
        # tentativo non basta serve l'utente, e riprovare a ciclo e' esattamente
        # il modo di restare appesi tutta la notte.
        if was_auto_reconnect:
            self._block_auto_reconnect(f"automatic reconnect failed ({detail})")
        self.notifier.notify(
            "error",
            f"{APP_NAME}: {kind} failed",
            detail,
            URGENCY_CRITICAL,
        )

    def on_command_started(self, kind: str, user_initiated: bool) -> None:
        """Start watching a silent poll; user actions already show as busy."""
        if kind != "status" or user_initiated:
            return
        self._poll_started_at = time.monotonic()
        self._slow_poll_shown = False
        self._poll_watch_timer.start()

    def on_command_finished(self, kind: str) -> None:
        if kind == "connect":
            # Emesso per ogni connect, anche quando l'esito non arriva (comando
            # interrotto da un restart): il flag non puo' restare acceso.
            self._auto_reconnect_in_progress = False
        self._poll_watch_timer.stop()
        self._poll_started_at = None
        if self._slow_poll_shown:
            self._slow_poll_shown = False
            self.tray.set_busy(False)

    def _on_poll_watch_tick(self) -> None:
        """Once a poll looks stuck, show it in the tray and count the seconds."""
        if self._poll_started_at is None:
            self._poll_watch_timer.stop()
            return
        elapsed = time.monotonic() - self._poll_started_at
        if elapsed < self.SLOW_POLL_SECONDS:
            return
        if not self._slow_poll_shown:
            self._slow_poll_shown = True
            self.log.warning("status has not answered for %.0fs, client may be stuck", elapsed)
        self.tray.set_busy(True, f"Client not answering ({elapsed:.0f}s)")

    def on_backend_event(self, event: str, payload: dict) -> None:
        if event == "stop_start_started":
            self.notifier.notify(
                "auth_required",
                f"{APP_NAME}: refreshing authentication",
                "No authentication link available: stopping and restarting the connection "
                "to get a new one.",
                URGENCY_LOW,
            )
        elif event == "service_restarted":
            self.notifier.notify(
                "service_restarted",
                f"{APP_NAME}: client restarted",
                f"The {payload.get('service', 'cato-client')} service was restarted automatically.",
                URGENCY_NORMAL,
            )
        elif event == "service_restart_failed":
            self.notifier.notify(
                "error",
                f"{APP_NAME}: restart failed",
                (payload.get("output") or "Could not restart the cato-client service.").strip()[:300],
                URGENCY_CRITICAL,
            )
        elif event == "recovery_exhausted":
            self.notifier.notify(
                "error",
                f"{APP_NAME}: client not responding",
                "Automatic recovery did not help. Check the log for details.",
                URGENCY_CRITICAL,
            )

    # ------------------------------------------------------------------
    def _handle_transition(self, snapshot: StatusSnapshot) -> None:
        previous, current = self._previous_state, snapshot.state
        self._previous_state = current
        if previous == current:
            return

        if current is ConnectionState.CONNECTED:
            body = f"User: {snapshot.user or self.config.username}"
            if snapshot.pop_name:
                body += f"\nPoP: {snapshot.pop_name}"
            self.notifier.notify("connected", f"{APP_NAME}: connected", body, URGENCY_LOW)
            self._expected_disconnect = False
            # Tunnel autenticato: le credenziali sono di nuovo valide.
            self._unblock_auto_reconnect("tunnel is up again")
            return

        if current is ConnectionState.SESSION_EXPIRED:
            self._block_auto_reconnect("the SSO session expired")
            self.notifier.notify(
                "session_expired",
                f"{APP_NAME}: session expired",
                "Re-authentication is required in the browser.",
                URGENCY_CRITICAL,
            )
            self._maybe_open_auth_url(snapshot)
            return

        if current is ConnectionState.AUTH_REQUIRED:
            self._block_auto_reconnect("authentication is required")
            self.notifier.notify(
                "auth_required",
                f"{APP_NAME}: authentication required",
                snapshot.message or "The tunnel is up but not authenticated.",
                URGENCY_NORMAL,
            )
            self._maybe_open_auth_url(snapshot)
            return

        if current in (ConnectionState.DAEMON_DOWN, ConnectionState.ERROR):
            self.notifier.notify(
                "error",
                f"{APP_NAME}: {current.label.lower()}",
                snapshot.message or "See the log for details.",
                URGENCY_CRITICAL,
            )
            return

        if current is ConnectionState.DISCONNECTED and previous is not None:
            if self._expected_disconnect:
                self.notifier.notify(
                    "disconnected", f"{APP_NAME}: disconnected", "VPN connection closed.", URGENCY_LOW
                )
                self._expected_disconnect = False
            elif previous.is_online or previous.needs_user_action:
                self.notifier.notify(
                    "connection_lost",
                    f"{APP_NAME}: connection lost",
                    "The VPN tunnel went down unexpectedly.",
                    URGENCY_CRITICAL,
                )
                self._schedule_auto_reconnect(previous, snapshot)

    def _cancel_pending_auto_reconnect(self) -> None:
        """Annulla un reconnect programmato, senza cambiare il blocco."""
        self._auto_reconnect_timer.stop()
        self._auto_reconnect_in_progress = False

    def _block_auto_reconnect(self, reason: str) -> None:
        """Nessun reconnect automatico finche' l'utente non chiede un connect.

        Serve per tutto cio' che richiede una persona davanti allo schermo:
        sessione SSO scaduta, tunnel non autenticato, tentativo automatico gia'
        fallito. In quei casi `cato-sdp start` aprirebbe il browser e resterebbe
        appeso fino al timeout, per poi far riavviare il servizio dal recovery.
        """
        self._auto_reconnect_timer.stop()
        if not self._auto_reconnect_blocked:
            self.log.info("auto reconnect disabled until the next manual connect: %s", reason)
        self._auto_reconnect_blocked = True

    def _unblock_auto_reconnect(self, reason: str) -> None:
        if self._auto_reconnect_blocked:
            self.log.info("auto reconnect enabled again: %s", reason)
        self._auto_reconnect_blocked = False
        self._cancel_pending_auto_reconnect()

    def _schedule_auto_reconnect(self, previous: ConnectionState, snapshot: StatusSnapshot) -> None:
        """Programma un reconnect automatico dopo una caduta del tunnel."""
        if self._quitting or self._expected_disconnect:
            return
        if not self.config.auto_reconnect:
            self.log.info("auto reconnect skipped: disabled by config")
            return
        if not previous.is_online:
            return
        if self._auto_reconnect_blocked:
            self.log.info("auto reconnect skipped: waiting for a manual connect")
            return
        if snapshot.auth_url:
            # Il client ha gia' un link SSO da far aprire: e' una scadenza di
            # sessione, non una caduta di rete.
            self._block_auto_reconnect("status returned an authentication link")
            return
        if self._auto_reconnect_in_progress or self._auto_reconnect_timer.isActive():
            self.log.info("auto reconnect skipped: already pending")
            return
        if not self.config.username:
            self.log.warning("auto reconnect skipped: username is not configured")
            return

        delay_ms = self.config.auto_reconnect_delay * 1000
        self._auto_reconnect_in_progress = True
        self.log.info(
            "auto reconnect scheduled in %ss after unexpected disconnect",
            self.config.auto_reconnect_delay,
        )
        self._auto_reconnect_timer.start(delay_ms)

    def _run_auto_reconnect(self) -> None:
        """Esegue il reconnect; `connect()` fara' prima il preflight con status."""
        if self._quitting:
            self._auto_reconnect_in_progress = False
            return
        if not self.config.auto_reconnect:
            self.log.info("auto reconnect cancelled: disabled by config")
            self._auto_reconnect_in_progress = False
            return
        if self._auto_reconnect_blocked:
            self.log.info("auto reconnect cancelled: waiting for a manual connect")
            self._auto_reconnect_in_progress = False
            return
        if self.tray.snapshot.state is not ConnectionState.DISCONNECTED:
            self.log.info(
                "auto reconnect cancelled: current state is %s",
                self.tray.snapshot.state.value,
            )
            self._auto_reconnect_in_progress = False
            return

        self.log.info("auto reconnect requested for %s", self.config.username)
        self.monitor.connect_vpn(self.config.username)

    def _maybe_open_auth_url(self, snapshot: StatusSnapshot) -> None:
        """Only when explicitly enabled: the client normally opens the browser."""
        if not (self.config.open_auth_url and snapshot.auth_url):
            return
        self.log.info("opening authentication URL with xdg-open (open_auth_url=true)")
        try:
            subprocess.Popen(
                ["xdg-open", snapshot.auth_url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            self.log.warning("xdg-open failed: %s", exc)

    # ------------------------------------------------------------------
    def _save_config(self) -> None:
        try:
            self.config.save(self.config_path)
            self.log.debug("configuration saved to %s", self.config_path)
        except OSError as exc:
            self.log.error("cannot save configuration: %s", exc)
            QMessageBox.warning(None, APP_NAME, f"Could not save the configuration:\n{exc}")

    def _shutdown(self) -> None:
        self.log.info("shutting down")
        self._quitting = True
        self._auto_reconnect_timer.stop()
        self.tray.hide()
        self.monitor.stop()


def build_application(argv: list[str] | None = None) -> QApplication:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setDesktopFileName(APP_ID)
    app.setWindowIcon(icons.app_icon())
    app.setQuitOnLastWindowClosed(False)  # closing a dialog must not kill the tray
    return app
