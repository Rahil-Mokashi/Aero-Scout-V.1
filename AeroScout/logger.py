"""Logging configuration for Aero Scout."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

try:
    from .config import load_environment
    from .redact import redact
except ImportError:
    from config import load_environment
    from redact import redact


LOG_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"


class RedactingFormatter(logging.Formatter):
    """Formatter that removes secrets from messages and tracebacks."""

    def formatException(self, ei) -> str:  # noqa: N802 - name set by logging
        # logging caches this text on the record, so clean it before that.
        return redact(super().formatException(ei))

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logger(name: str = "aero_scout") -> logging.Logger:
    """Return an application logger configured for console and file output."""
    load_environment()

    logger = logging.getLogger(name)
    if logger.handlers:
        return logger

    log_level = os.getenv("LOG_LEVEL", "INFO").upper()
    log_file = Path(os.getenv("LOG_FILE", "logs/aero_scout.log"))
    log_file.parent.mkdir(parents=True, exist_ok=True)

    logger.setLevel(getattr(logging, log_level, logging.INFO))
    logger.propagate = False

    formatter = RedactingFormatter(LOG_FORMAT)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=int(os.getenv("LOG_MAX_BYTES", "1048576")),
        backupCount=int(os.getenv("LOG_BACKUP_COUNT", "3")),
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger
