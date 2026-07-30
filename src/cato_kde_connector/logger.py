"""Logging setup: every executed command, its output and every retry.

The log lives in ``~/.local/state/cato-kde-connector.log`` and is rotated,
so a stuck client looping over retries can never fill the disk.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

from .config import APP_ID, LOG_FILE, Config

LOGGER_NAME = "cato"
_MAX_OUTPUT_CHARS = 2000


def setup_logging(config: Config, log_file: Path | None = None, console: bool = True) -> logging.Logger:
    """Configure and return the application logger (idempotent)."""
    log_file = log_file or LOG_FILE
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(getattr(logging, config.log_level, logging.INFO))
    logger.propagate = False

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    fmt = logging.Formatter(
        fmt="%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=config.log_max_bytes,
            backupCount=config.log_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(fmt)
        logger.addHandler(file_handler)
    except OSError as exc:  # read-only home, quota, ...
        print(f"{APP_ID}: cannot open log file {log_file}: {exc}", file=sys.stderr)

    if console:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(fmt)
        logger.addHandler(stream)

    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def set_level(level: str) -> None:
    get_logger().setLevel(getattr(logging, str(level).upper(), logging.INFO))


def _truncate(text: str) -> str:
    text = text.strip()
    if len(text) <= _MAX_OUTPUT_CHARS:
        return text
    return text[:_MAX_OUTPUT_CHARS] + f"... [{len(text) - _MAX_OUTPUT_CHARS} more chars]"


def log_command_result(logger: logging.Logger, result, attempt: int = 1) -> None:
    """Log one command execution: argv, exit code, duration, stdout, stderr."""
    prefix = f"cmd[{result.label}] attempt={attempt}"
    logger.info(
        "%s argv=%s rc=%s timed_out=%s duration=%.2fs",
        prefix,
        " ".join(result.argv),
        result.rc,
        result.timed_out,
        result.duration,
    )
    if result.stdout.strip():
        logger.debug("%s stdout:\n%s", prefix, _truncate(result.stdout))
    if result.stderr.strip():
        level = logging.WARNING if not result.ok else logging.DEBUG
        logger.log(level, "%s stderr:\n%s", prefix, _truncate(result.stderr))
    if result.timed_out:
        logger.warning("%s timed out after %.1fs and was killed", prefix, result.duration)
