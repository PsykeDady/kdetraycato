"""Persistent configuration for the Cato KDE Connector.

The whole application reads its tunables from a single :class:`Config`
instance, loaded from ``~/.config/cato-kde-connector/config.json``.
Unknown keys in the file are preserved-but-ignored so that downgrading the
application never destroys settings written by a newer version.
"""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

APP_ID = "cato-kde-connector"
APP_NAME = "Cato VPN"


def _xdg(env_var: str, default: Path) -> Path:
    value = os.environ.get(env_var)
    return Path(value).expanduser() if value else default


CONFIG_DIR = _xdg("XDG_CONFIG_HOME", Path.home() / ".config") / APP_ID
CONFIG_FILE = CONFIG_DIR / "config.json"
STATE_DIR = _xdg("XDG_STATE_HOME", Path.home() / ".local" / "state")
LOG_FILE = STATE_DIR / f"{APP_ID}.log"

#: Events that can trigger a desktop notification (see notifications.py).
ALL_NOTIFY_EVENTS = [
    "connected",
    "disconnected",
    "connection_lost",
    "session_expired",
    "auth_required",
    "service_restarted",
    "error",
]

VALID_PRIVILEGE_HELPERS = ("auto", "pkexec", "sudo", "none")
VALID_ICON_THEMES = ("color", "mono")
VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
#: What a single left click on the tray icon does.
VALID_CLICK_ACTIONS = ("status", "toggle", "menu", "none")


@dataclass
class Config:
    """Runtime configuration. Every field maps 1:1 to a JSON key."""

    # --- identity -----------------------------------------------------
    username: str = ""

    # --- backend ------------------------------------------------------
    cato_binary: str = "cato-sdp"
    service_name: str = "cato-client"
    extra_start_args: list[str] = field(default_factory=list)

    # --- monitoring / timeouts (seconds) ------------------------------
    # The client can wedge completely: no output, no exit, every subsequent
    # command stuck too. Timeouts are the only way to detect that, so they are
    # generous enough not to fire on a merely slow client - a connect includes
    # the interactive browser login and can legitimately take minutes.
    poll_interval: int = 10
    command_timeout: int = 30
    connect_timeout: int = 240
    disconnect_timeout: int = 30

    # --- stuck-client recovery ----------------------------------------
    recovery_enabled: bool = True
    recovery_wait: int = 6
    max_retries: int = 1
    # Off by default: the tunnel also drops when nobody is at the PC, and a
    # reconnect then just leaves an SSO page waiting in the browser.
    auto_reconnect: bool = False
    auto_reconnect_delay: int = 3
    privilege_helper: str = "auto"  # auto | pkexec | sudo | none

    # --- UI -----------------------------------------------------------
    icon_theme: str = "color"  # color | mono
    left_click_action: str = "status"  # status | toggle | menu | none
    notifications_enabled: bool = True
    notify_events: list[str] = field(default_factory=lambda: list(ALL_NOTIFY_EVENTS))
    open_auth_url: bool = False  # the official client already opens the browser

    # --- logging ------------------------------------------------------
    log_level: str = "INFO"
    log_max_bytes: int = 1_048_576
    log_backup_count: int = 3

    # Chiavi presenti nel JSON ma sconosciute a questa versione.
    # Restano ignorate a runtime, ma vengono riscritte al salvataggio cosi'
    # una versione piu' vecchia non distrugge impostazioni di una versione nuova.
    _unknown_keys: dict[str, Any] = field(default_factory=dict, init=False, repr=False)

    # ------------------------------------------------------------------
    # loading / saving
    # ------------------------------------------------------------------
    @classmethod
    def load(cls, path: Path | None = None) -> tuple["Config", list[str]]:
        """Load the config, returning ``(config, warnings)``.

        A missing or corrupt file never raises: defaults are used and the
        problem is reported through ``warnings`` so the caller can log it.
        """
        path = path or CONFIG_FILE
        warnings: list[str] = []
        raw: dict[str, Any] = {}

        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    warnings.append(f"{path}: expected a JSON object, using defaults")
                    raw = {}
            except (OSError, ValueError) as exc:
                warnings.append(f"{path}: unreadable ({exc}), using defaults")

        known = {f.name: f for f in fields(cls)}
        cfg = cls()
        for key, value in raw.items():
            if key not in known or key.startswith("_"):
                cfg._unknown_keys[key] = copy.deepcopy(value)
                warnings.append(f"unknown config key preserved but ignored: {key!r}")
                continue
            try:
                setattr(cfg, key, _coerce(known[key], value))
            except (TypeError, ValueError):
                warnings.append(f"invalid value for {key!r}: {value!r}, keeping default")

        warnings.extend(cfg.sanitize())
        return cfg, warnings

    def save(self, path: Path | None = None) -> None:
        """Atomically write the config (0600 - it holds the username)."""
        path = path or CONFIG_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        payload = json.dumps(self.as_dict(), indent=2, ensure_ascii=False) + "\n"
        tmp.write_text(payload, encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def as_dict(self) -> dict[str, Any]:
        payload = dict(self._unknown_keys)
        payload.update(
            {f.name: getattr(self, f.name) for f in fields(self) if not f.name.startswith("_")}
        )
        return payload

    def replace(self, **changes: Any) -> None:
        """In-place update used by the settings dialog."""
        known = {f.name: f for f in fields(self)}
        for key, value in changes.items():
            if key in known and not key.startswith("_"):
                setattr(self, key, _coerce(known[key], value))
        self.sanitize()

    # ------------------------------------------------------------------
    def sanitize(self) -> list[str]:
        """Clamp values to sane ranges. Returns a list of adjustments made."""
        notes: list[str] = []

        def clamp(name: str, low: int, high: int) -> None:
            value = int(getattr(self, name))
            fixed = max(low, min(high, value))
            if fixed != value:
                notes.append(f"{name} clamped from {value} to {fixed}")
            setattr(self, name, fixed)

        clamp("poll_interval", 2, 3600)
        clamp("command_timeout", 3, 600)
        clamp("connect_timeout", 10, 900)
        clamp("disconnect_timeout", 3, 600)
        clamp("recovery_wait", 0, 120)
        clamp("max_retries", 0, 5)
        clamp("auto_reconnect_delay", 0, 300)
        clamp("log_max_bytes", 4096, 100_000_000)
        clamp("log_backup_count", 0, 20)

        if self.privilege_helper not in VALID_PRIVILEGE_HELPERS:
            notes.append(f"privilege_helper {self.privilege_helper!r} invalid, using 'auto'")
            self.privilege_helper = "auto"
        if self.icon_theme not in VALID_ICON_THEMES:
            notes.append(f"icon_theme {self.icon_theme!r} invalid, using 'color'")
            self.icon_theme = "color"
        if self.left_click_action not in VALID_CLICK_ACTIONS:
            notes.append(f"left_click_action {self.left_click_action!r} invalid, using 'status'")
            self.left_click_action = "status"
        self.log_level = str(self.log_level).upper()
        if self.log_level not in VALID_LOG_LEVELS:
            notes.append(f"log_level {self.log_level!r} invalid, using 'INFO'")
            self.log_level = "INFO"

        unknown = [e for e in self.notify_events if e not in ALL_NOTIFY_EVENTS]
        if unknown:
            notes.append(f"unknown notify_events ignored: {unknown}")
            self.notify_events = [e for e in self.notify_events if e in ALL_NOTIFY_EVENTS]

        self.username = self.username.strip()
        return notes


def _coerce(field_def: Any, value: Any) -> Any:
    """Best-effort conversion of a JSON value to the dataclass field type."""
    target = field_def.type
    if isinstance(target, str):  # from __future__ annotations -> strings
        target = target.replace(" ", "")
    if target in ("int", int):
        if isinstance(value, bool):
            raise TypeError("bool is not an int here")
        return int(value)
    if target in ("bool", bool):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if target in ("str", str):
        return str(value)
    if target in ("list[str]", "list"):
        if not isinstance(value, (list, tuple)):
            raise TypeError("expected a list")
        return [str(v) for v in value]
    return value
