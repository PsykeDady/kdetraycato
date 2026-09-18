"""Dialogs: status details, settings and the first-run username prompt."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .config import ALL_NOTIFY_EVENTS, APP_NAME, VALID_CLICK_ACTIONS, Config
from .icons import app_icon, state_color
from .parser import StatusSnapshot


def ask_username(parent: QWidget | None, current: str = "") -> str | None:
    """First-run (or Settings) username prompt. Returns None if cancelled."""
    text, accepted = QInputDialog.getText(
        parent,
        f"{APP_NAME} - user",
        "Cato SDP user (e-mail):",
        QLineEdit.EchoMode.Normal,
        current,
    )
    if not accepted:
        return None
    return text.strip()


class StatusDialog(QDialog):
    """Parsed state plus the raw client output, for troubleshooting.

    The window is non-modal and live: :meth:`update_snapshot` is called on every
    poll, so what it shows never goes stale while it is open.
    """

    #: (row label, attribute or callable) - single source of truth for the form.
    ROWS: tuple[tuple[str, str], ...] = (
        ("Client state", "raw_state"),
        ("User", "user"),
        ("Account", "account"),
        ("PoP", "pop_name"),
        ("Tunnel IP", "tunnel_ip"),
        ("Uptime", "duration"),
        ("Latency (avg)", "rtt"),
        ("Client version", "client_version"),
        ("Last check", "checked_at"),
        ("Exit code", "_exit_code"),
    )

    refreshRequested = Signal()

    def __init__(self, snapshot: StatusSnapshot, config: Config, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} - status")
        self.setWindowIcon(app_icon())
        self.resize(720, 560)
        self._config = config

        layout = QVBoxLayout(self)

        self.badge = QLabel()
        layout.addWidget(self.badge)

        details = QGroupBox("Details")
        form = QFormLayout(details)
        self._value_labels: dict[str, QLabel] = {}
        for label, _ in self.ROWS:
            value_label = QLabel("-")
            value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._value_labels[label] = value_label
            form.addRow(f"{label}:", value_label)

        self.note_label = QLabel()
        self.note_label.setWordWrap(True)
        self.note_row_label = QLabel("Note:")
        form.addRow(self.note_row_label, self.note_label)
        layout.addWidget(details)

        self.auth_box = QGroupBox("Authentication link")
        auth_layout = QVBoxLayout(self.auth_box)
        self.url_field = QLineEdit()
        self.url_field.setReadOnly(True)
        auth_layout.addWidget(self.url_field)
        buttons_row = QHBoxLayout()
        copy_button = QPushButton("Copy link")
        copy_button.clicked.connect(
            lambda: QGuiApplication.clipboard().setText(self.url_field.text())
        )
        buttons_row.addWidget(copy_button)
        buttons_row.addStretch(1)
        auth_layout.addLayout(buttons_row)
        layout.addWidget(self.auth_box)

        raw_box = QGroupBox("Raw output of 'cato-sdp status'")
        raw_layout = QVBoxLayout(raw_box)
        self.raw_view = QPlainTextEdit()
        self.raw_view.setReadOnly(True)
        self.raw_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = self.raw_view.font()
        font.setFamily("monospace")
        self.raw_view.setFont(font)
        raw_layout.addWidget(self.raw_view)
        layout.addWidget(raw_box, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.refresh_button = buttons.addButton("Refresh now", QDialogButtonBox.ButtonRole.ActionRole)
        self.refresh_button.clicked.connect(self.refreshRequested)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

        self.update_snapshot(snapshot)

    # ------------------------------------------------------------------
    def update_snapshot(self, snapshot: StatusSnapshot) -> None:
        """Refresh every widget in place (called on each status poll)."""
        self.badge.setText(snapshot.state.label)
        self.badge.setStyleSheet(
            f"background:{state_color(snapshot.state).name()};color:#ffffff;"
            "padding:8px 12px;border-radius:6px;font-weight:bold;font-size:14px;"
        )

        for label, attribute in self.ROWS:
            if attribute == "_exit_code":
                value = "timeout" if snapshot.timed_out else str(snapshot.rc)
            elif attribute == "user":
                value = snapshot.user or self._config.username
            else:
                value = getattr(snapshot, attribute, "")
            self._value_labels[label].setText(str(value) if value else "-")

        self.note_label.setText(snapshot.message)
        self.note_label.setVisible(bool(snapshot.message))
        self.note_row_label.setVisible(bool(snapshot.message))

        self.auth_box.setVisible(bool(snapshot.auth_url))
        if snapshot.auth_url and snapshot.auth_url != self.url_field.text():
            self.url_field.setText(snapshot.auth_url)

        # Keep the caret/scroll position stable while the text is replaced.
        raw = snapshot.raw_output or "(no output)"
        if raw != self.raw_view.toPlainText():
            scrollbar = self.raw_view.verticalScrollBar()
            position = scrollbar.value()
            self.raw_view.setPlainText(raw)
            scrollbar.setValue(min(position, scrollbar.maximum()))

    def apply_config(self, config: Config) -> None:
        self._config = config


class SettingsDialog(QDialog):
    """Edits a copy of the config; ``values()`` returns the changes."""

    def __init__(self, config: Config, helper_description: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} - settings")
        self.setWindowIcon(app_icon())
        self.setMinimumWidth(520)
        self._config = config

        layout = QVBoxLayout(self)

        account_box = QGroupBox("Account")
        account_form = QFormLayout(account_box)
        self.username_edit = QLineEdit(config.username)
        self.username_edit.setPlaceholderText("Cato SDP user name")
        account_form.addRow("User:", self.username_edit)
        layout.addWidget(account_box)

        timing_box = QGroupBox("Monitoring and timeouts (seconds)")
        timing_form = QFormLayout(timing_box)
        self.poll_spin = self._spin(2, 3600, config.poll_interval)
        self.command_spin = self._spin(3, 600, config.command_timeout)
        self.connect_spin = self._spin(10, 900, config.connect_timeout)
        self.disconnect_spin = self._spin(3, 600, config.disconnect_timeout)
        timing_form.addRow("Status poll interval:", self.poll_spin)
        timing_form.addRow("Command timeout:", self.command_spin)
        timing_form.addRow("Connect timeout:", self.connect_spin)
        timing_form.addRow("Disconnect timeout:", self.disconnect_spin)
        layout.addWidget(timing_box)

        recovery_box = QGroupBox("Automatic recovery")
        recovery_form = QFormLayout(recovery_box)
        self.recovery_check = QCheckBox("Restart cato-client when the client hangs")
        self.recovery_check.setChecked(config.recovery_enabled)
        self.recovery_wait_spin = self._spin(0, 120, config.recovery_wait)
        self.retries_spin = self._spin(0, 5, config.max_retries, suffix="")
        self.retries_spin.setToolTip("0 disables the restart-and-retry recovery cycle")
        self.helper_combo = QComboBox()
        self.helper_combo.addItems(["auto", "pkexec", "sudo", "none"])
        self.helper_combo.setCurrentText(config.privilege_helper)
        self.reconnect_check = QCheckBox("Reconnect after an unexpected drop")
        self.reconnect_check.setChecked(config.auto_reconnect)
        self.reconnect_check.setToolTip(
            "Never applies when the session expired: that needs you to log in again"
        )
        self.reconnect_delay_spin = self._spin(0, 300, config.auto_reconnect_delay)
        recovery_form.addRow(self.recovery_check)
        recovery_form.addRow("Wait after restart:", self.recovery_wait_spin)
        recovery_form.addRow("Retries per command:", self.retries_spin)
        recovery_form.addRow(self.reconnect_check)
        recovery_form.addRow("Wait before reconnecting:", self.reconnect_delay_spin)
        recovery_form.addRow("Privilege helper:", self.helper_combo)
        helper_hint = QLabel(f"Currently using: {helper_description}")
        helper_hint.setWordWrap(True)
        helper_hint.setStyleSheet("color:palette(mid);")
        recovery_form.addRow("", helper_hint)
        layout.addWidget(recovery_box)

        ui_box = QGroupBox("Interface")
        ui_form = QFormLayout(ui_box)
        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["color", "mono"])
        self.theme_combo.setCurrentText(config.icon_theme)
        self.click_combo = QComboBox()
        self.click_combo.addItems(list(VALID_CLICK_ACTIONS))
        self.click_combo.setCurrentText(config.left_click_action)
        self.click_combo.setToolTip(
            "status: open the status window\n"
            "toggle: connect/disconnect\n"
            "menu: show the context menu\n"
            "none: do nothing\n\n"
            "Double click always toggles the connection, where the desktop\n"
            "delivers double clicks at all."
        )
        self.notify_check = QCheckBox("Desktop notifications")
        self.notify_check.setChecked(config.notifications_enabled)
        self.auth_check = QCheckBox("Open the authentication link myself when the session expires")
        self.auth_check.setChecked(config.open_auth_url)
        self.auth_check.setToolTip(
            "The official client normally opens the browser on its own; enable this only\n"
            "if that does not happen on your desktop."
        )
        self.log_combo = QComboBox()
        self.log_combo.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
        self.log_combo.setCurrentText(config.log_level)
        ui_form.addRow("Icon theme:", self.theme_combo)
        ui_form.addRow("Single click on tray:", self.click_combo)
        ui_form.addRow(self.notify_check)
        ui_form.addRow(self.auth_check)
        ui_form.addRow("Log level:", self.log_combo)
        layout.addWidget(ui_box)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _spin(minimum: int, maximum: int, value: int, suffix: str = " s") -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(value)
        spin.setSuffix(suffix)
        return spin

    def values(self) -> dict:
        events = self._config.notify_events or list(ALL_NOTIFY_EVENTS)
        return {
            "username": self.username_edit.text().strip(),
            "poll_interval": self.poll_spin.value(),
            "command_timeout": self.command_spin.value(),
            "connect_timeout": self.connect_spin.value(),
            "disconnect_timeout": self.disconnect_spin.value(),
            "recovery_enabled": self.recovery_check.isChecked(),
            "recovery_wait": self.recovery_wait_spin.value(),
            "max_retries": self.retries_spin.value(),
            "auto_reconnect": self.reconnect_check.isChecked(),
            "auto_reconnect_delay": self.reconnect_delay_spin.value(),
            "privilege_helper": self.helper_combo.currentText(),
            "icon_theme": self.theme_combo.currentText(),
            "left_click_action": self.click_combo.currentText(),
            "notifications_enabled": self.notify_check.isChecked(),
            "notify_events": events,
            "open_auth_url": self.auth_check.isChecked(),
            "log_level": self.log_combo.currentText(),
        }
