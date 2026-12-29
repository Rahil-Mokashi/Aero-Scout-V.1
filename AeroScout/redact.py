"""Remove secrets from any text that leaves the process.

SerpAPI takes its key as a URL parameter, and `requests` puts the full URL in
its error messages. Anything that logs or re-raises those messages would leak
the key, so both the log formatter and the exception text go through here.
"""

from __future__ import annotations

import os
import re
from urllib.parse import quote, quote_plus


REDACTED = "[redacted]"

# Settings whose values must never be shown. The Sheety base URL is included
# because an unprotected Sheety project can be edited by anyone who knows it.
SECRET_ENV_NAMES = (
    "SERPAPI_API_KEY",
    "SHEETY_BASE_URL",
    "SHEETY_USERNAME",
    "SHEETY_PASSWORD",
    "SHEETY_BEARER_TOKEN",
    "TWILIO_ACCOUNT_SID",
    "TWILIO_AUTH_TOKEN",
    "SMTP_PASSWORD",
    "RESEND_API_KEY",
)
# Very short values ("abc") would blank out ordinary words in every message.
MIN_SECRET_LENGTH = 6

_QUERY_SECRET = re.compile(
    r"((?:api[_-]?key|access[_-]?token|auth[_-]?token|token|password|secret)=)[^&\s'\"<>)]+",
    re.IGNORECASE,
)
_AUTH_HEADER = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE)

_registered_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    """Redact a secret that was passed in code instead of the environment."""
    if value and len(value) >= MIN_SECRET_LENGTH:
        _registered_secrets.add(value)


def redact(text: object) -> str:
    """Return text with known secret values and secret-looking fields removed."""
    result = str(text)
    for secret in _secret_forms():
        result = result.replace(secret, REDACTED)
    result = _QUERY_SECRET.sub(rf"\g<1>{REDACTED}", result)
    return _AUTH_HEADER.sub(rf"\g<1> {REDACTED}", result)


def _secret_forms() -> list[str]:
    values = set(_registered_secrets)
    for name in SECRET_ENV_NAMES:
        value = os.getenv(name, "").strip()
        if len(value) >= MIN_SECRET_LENGTH:
            values.add(value)

    forms = {form for value in values for form in (value, quote(value, safe=""), quote_plus(value))}
    # Longest first, so a secret that contains another is removed whole.
    return sorted(forms, key=len, reverse=True)
