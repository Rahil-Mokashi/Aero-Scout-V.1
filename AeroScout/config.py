"""Configuration helpers for Aero Scout."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv


class ConfigError(ValueError):
    """Raised when a setting is missing or cannot work."""


def load_environment() -> None:
    """Load environment variables from the package-local .env file."""
    load_dotenv(dotenv_path=Path(__file__).with_name(".env"))


def read_int_setting(name: str, default: int) -> int:
    """Read a whole-number setting, treating blank as the default."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, not {raw!r}.") from None
    if value < 0:
        raise ConfigError(f"{name} cannot be negative.")
    return value
