"""Remove secrets and personal data from any text that leaves the process.

SerpAPI takes its key as a URL parameter, and `requests` puts the full URL in
its error messages. Anything that logs or re-raises those messages would leak
the key, so both the log formatter and the exception text go through here.
"""

from __future__ import annotations

import os
import re
from urllib.parse import quote, quote_plus, urlsplit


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
    "NOTIFICATION_PHONE_TO",
)
# Very short values ("abc") would blank out ordinary words in every message.
MIN_SECRET_LENGTH = 6

_QUERY_SECRET = re.compile(
    r"((?:api[_-]?key|access[_-]?token|auth[_-]?token|token|password|secret)=)[^&\s'\"<>)]+",
    re.IGNORECASE,
)
_AUTH_HEADER = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE)
_EMAIL = re.compile(r"(?<![\w.%+-])([\w.%+-])[\w.%+-]*(@|%40)(?=[\w-]+\.)")
# International numbers, with or without the usual spaces, dots, dashes and brackets.
_PHONE = re.compile(r"(?:\+|%2B)\d(?:[ ().-]{0,2}\d){6,14}", re.IGNORECASE)

_registered_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    """Redact a secret that was passed in code instead of the environment."""
    if value and len(value) >= MIN_SECRET_LENGTH:
        _registered_secrets.add(value)


def redact(text: object) -> str:
    """Return text without known secrets, and with emails and phone numbers masked."""
    result = str(text)
    for secret in _secret_forms():
        result = result.replace(secret, REDACTED)
    result = _QUERY_SECRET.sub(rf"\g<1>{REDACTED}", result)
    result = _AUTH_HEADER.sub(rf"\g<1> {REDACTED}", result)
    result = _EMAIL.sub(r"\g<1>***\g<2>", result)
    return _PHONE.sub(lambda match: "+*****" + re.sub(r"\D", "", match[0])[-2:], result)


def _secret_forms() -> list[str]:
    values = set(_registered_secrets)
    for name in SECRET_ENV_NAMES:
        value = os.getenv(name, "").strip()
        if len(value) >= MIN_SECRET_LENGTH:
            values.add(value)

    # Connection errors name the host and path separately, so an address such as
    # SHEETY_BASE_URL must also be recognised by its path alone.
    paths = {urlsplit(value).path.strip("/") for value in values if "://" in value}
    values |= {path for path in paths if len(path) >= MIN_SECRET_LENGTH}

    forms = {form for value in values for form in (value, quote(value, safe=""), quote_plus(value))}
    # Longest first, so a secret that contains another is removed whole.
    return sorted(forms, key=len, reverse=True)
