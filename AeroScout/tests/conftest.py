"""Keep every test offline and away from the developer's real settings."""

from __future__ import annotations

import os
import socket
import tempfile

import pytest


# Module-level loggers open their file on import, so redirect it first.
os.environ["LOG_FILE"] = os.path.join(tempfile.mkdtemp(prefix="aeroscout-tests-"), "test.log")

from AeroScout import config  # noqa: E402

config.load_dotenv = lambda *args, **kwargs: False  # never read a real .env

SETTING_PREFIXES = (
    "SHEETY_", "SERPAPI_", "TWILIO_", "SMTP_", "RESEND_", "EMAIL_", "NOTIFICATION_", "ORIGIN_",
    "FROM_", "RETURN_", "CHECK_INTERVAL", "RUN_ONCE", "HISTORY_", "MONTHLY_",
)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path):
    """Start each test with no Aero Scout settings, no network, and a temp folder."""
    for name in list(os.environ):
        if name.startswith(SETTING_PREFIXES):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)

    def refuse(*args, **kwargs):
        raise AssertionError("A test tried to open a network connection.")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
