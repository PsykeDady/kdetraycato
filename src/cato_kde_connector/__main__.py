"""Entry point.

  cato-kde-connector              start the tray application
  cato-kde-connector --status     print the parsed status and exit (no GUI)
  cato-kde-connector --selftest   check environment and parser, then exit
"""

from __future__ import annotations

import argparse
import fcntl
import os
import signal
import sys
from pathlib import Path

from .config import APP_ID, APP_NAME, CONFIG_DIR, CONFIG_FILE, LOG_FILE, Config
from .logger import setup_logging

VERSION = "1.0.0"


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=APP_ID, description=f"{APP_NAME} tray connector")
    parser.add_argument("--config", type=Path, default=CONFIG_FILE, help="path to config.json")
    parser.add_argument("--status", action="store_true", help="print parsed status and exit")
    parser.add_argument("--selftest", action="store_true", help="verify environment and exit")
    parser.add_argument("--no-console-log", action="store_true", help="log to file only")
    parser.add_argument("--version", action="version", version=f"{APP_ID} {VERSION}")
    return parser.parse_args(argv)


def _acquire_lock() -> object | None:
    """Prevent a second tray instance. Returns the held handle, or None."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = CONFIG_DIR / "instance.lock"
    handle = open(lock_path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    return handle


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = _parse_args(argv)

    config, warnings = Config.load(args.config)
    log = setup_logging(config, console=not args.no_console_log)
    for warning in warnings:
        log.warning("config: %s", warning)

    if args.status or args.selftest:
        return _run_cli(config, log, selftest=args.selftest)

    lock = _acquire_lock()
    if lock is None:
        log.error("another instance is already running (lock: %s)", CONFIG_DIR / "instance.lock")
        print(f"{APP_ID}: already running", file=sys.stderr)
        return 1

    from .app import CatoTrayApplication, build_application

    app = build_application([sys.argv[0]] + argv)
    _install_signal_handlers(app, log)
    tray_app = CatoTrayApplication(app, config, config_path=args.config)
    tray_app.start()
    return app.exec()


def _install_signal_handlers(app, log) -> None:
    """Make Ctrl-C/SIGTERM close the Qt tray app cleanly."""
    from PySide6.QtCore import QTimer

    def request_quit(signum, _frame) -> None:
        name = signal.Signals(signum).name
        log.info("received %s, quitting", name)
        QTimer.singleShot(0, app.quit)

    signal.signal(signal.SIGINT, request_quit)
    signal.signal(signal.SIGTERM, request_quit)

    # Let Python run signal handlers while Qt owns the event loop.
    timer = QTimer(app)
    timer.setInterval(250)
    timer.timeout.connect(lambda: None)
    timer.start()


def _run_cli(config: Config, log, selftest: bool) -> int:
    """Headless paths: useful over SSH and for debugging the parser."""
    from .cato import CatoClient

    client = CatoClient(config)
    if selftest:
        import shutil

        print(f"{APP_ID} {VERSION}")
        print(f"config file        : {CONFIG_FILE} ({'exists' if CONFIG_FILE.exists() else 'defaults'})")
        print(f"log file           : {LOG_FILE}")
        print(f"cato binary        : {shutil.which(config.cato_binary) or 'NOT FOUND'}")
        print(f"service            : {config.service_name}")
        print(f"privilege helper   : {client.privilege_helper_description()}")
        print(f"notify-send        : {shutil.which('notify-send') or 'missing (tray bubbles used)'}")
        print(f"user               : {config.username or '(not set yet)'}")
        print(f"client version     : {client.version().splitlines()[0] if client.version() else 'n/a'}")

    snapshot = client.status()
    print()
    print(f"state              : {snapshot.state.label} ({snapshot.raw_state or 'no STATE_* token'})")
    if snapshot.message:
        print(f"note               : {snapshot.message}")
    for label, value in (
        ("user", snapshot.user),
        ("account", snapshot.account),
        ("pop", snapshot.pop_name),
        ("tunnel ip", snapshot.tunnel_ip),
        ("uptime", snapshot.duration),
        ("latency", snapshot.rtt),
        ("auth url", snapshot.auth_url),
    ):
        if value:
            print(f"{label:<19}: {value}")
    return 0 if snapshot.state.is_online else 2


if __name__ == "__main__":
    sys.exit(main())
