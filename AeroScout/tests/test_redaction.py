import logging
import traceback

import pytest
import requests

from AeroScout.data_manager import DataManager, DataManagerError
from AeroScout.flight_search import FlightSearch, FlightSearchError
from AeroScout.logger import setup_logger
from AeroScout.redact import redact


FAKE_KEY = "fake+serp/key-0123456789"


class UnauthorizedSession:
    """Return a real requests 401 response, whose error text contains the URL."""

    def get(self, url, params, timeout):
        response = requests.Response()
        response.status_code = 401
        response.reason = "Unauthorized"
        response.url = requests.Request("GET", url, params=params).prepare().url
        return response


class OfflineSession:
    """Fail the way urllib3 does, with the query string in the message."""

    def get(self, url, params, timeout):
        path = requests.Request("GET", url, params=params).prepare().path_url
        raise requests.ConnectionError(f"Max retries exceeded with url: {path} (refused)")


@pytest.fixture
def log_file(tmp_path, monkeypatch):
    """Attach a fresh, really configured log file to the search module."""
    path = tmp_path / "leak-check.log"
    monkeypatch.setenv("LOG_FILE", str(path))
    fresh = setup_logger(f"leak-check-{tmp_path.name}")
    monkeypatch.setattr("AeroScout.flight_search.logger", fresh)
    monkeypatch.setattr("AeroScout.data_manager.logger", fresh)
    yield path
    for handler in list(fresh.handlers):
        handler.close()
        fresh.removeHandler(handler)


@pytest.mark.parametrize("session", [UnauthorizedSession(), OfflineSession()])
@pytest.mark.parametrize("key_from_env", [True, False])
def test_serpapi_key_never_reaches_exception_or_log(monkeypatch, log_file, session, key_from_env):
    if key_from_env:
        monkeypatch.setenv("SERPAPI_API_KEY", FAKE_KEY)
    search = FlightSearch(api_key=None if key_from_env else FAKE_KEY, session=session)

    with pytest.raises(FlightSearchError) as caught:
        search.check_flights("BOM", "DXB", "2030-01-01", "2030-01-08")

    log_text = log_file.read_text(encoding="utf-8")
    shown = "".join(traceback.format_exception(caught.value))
    assert "SerpAPI request failed" in log_text
    assert "Traceback" in log_text
    for text in (str(caught.value), shown, log_text):
        assert FAKE_KEY not in text
        assert "fake%2Bserp%2Fkey-0123456789" not in text
        assert "0123456789" not in text


def test_sheety_address_and_token_are_not_shown(monkeypatch, log_file):
    monkeypatch.setenv("SHEETY_BEARER_TOKEN", "sheety-token-123456")

    class Session:
        headers: dict = {}

        def request(self, method, url, timeout, **kwargs):
            raise requests.ConnectionError(f"{url} refused Authorization: Bearer sheety-token-123456")

    manager = DataManager(base_url="https://api.sheety.co/private-user/flights", session=Session())
    with pytest.raises(DataManagerError) as caught:
        manager.get_destination_data()

    for text in (str(caught.value), log_file.read_text(encoding="utf-8")):
        assert "private-user" not in text
        assert "sheety-token-123456" not in text


def test_redact_keeps_ordinary_text():
    assert redact("No cheaper flight found for DXB. Stored price: 300.") == (
        "No cheaper flight found for DXB. Stored price: 300."
    )


def test_formatter_cleans_the_traceback_cached_on_the_record():
    from AeroScout.logger import RedactingFormatter

    try:
        raise ValueError("url?api_key=abcdef123456&x=1")
    except ValueError as exc:
        record = logging.LogRecord("t", logging.ERROR, "f", 1, "failed", (), (type(exc), exc, exc.__traceback__))
    text = RedactingFormatter("%(message)s").format(record)
    assert "abcdef123456" not in text
    assert "abcdef123456" not in record.exc_text
    assert "&x=1" in text


def test_emails_and_phone_numbers_are_masked():
    text = redact("Alert failed for priya.sharma@example.com, whatsapp:+919812345678")
    assert text == "Alert failed for p***@example.com, whatsapp:+*****78"


def test_network_error_in_twilio_is_a_notification_error(monkeypatch, tmp_path):
    from AeroScout.notification_manager import NotificationError, NotificationManager
    from fakes import flight_response
    from AeroScout.flight_data import find_cheapest_flight

    path = tmp_path / "twilio.log"
    monkeypatch.setenv("LOG_FILE", str(path))
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "+10000000000")
    monkeypatch.setenv("NOTIFICATION_PHONE_TO", "+919812345678")
    monkeypatch.setattr("AeroScout.notification_manager.logger", setup_logger(f"twilio-{tmp_path.name}"))

    class Client:
        class messages:  # noqa: N801 - mirrors the Twilio client
            @staticmethod
            def create(**kwargs):
                raise requests.ConnectionError("network unreachable")

    flight = find_cheapest_flight(flight_response("BOM", "DXB", "2030-01-01", "2030-01-08", 100))
    with pytest.raises(NotificationError):
        NotificationManager(twilio_client=Client()).send_whatsapp(flight)
    assert "919812345678" not in path.read_text(encoding="utf-8")


def test_sheety_path_is_hidden_when_the_host_is_reported_separately():
    # The real text of a requests connection error names the host and path apart.
    from AeroScout.redact import register_secret

    register_secret("https://api.sheety.co/private-user/flights")
    text = redact("HTTPSConnectionPool(host='api.sheety.co', port=443): url: /private-user/flights/prices")
    assert "private-user" not in text
    assert text.endswith("/prices")


@pytest.mark.parametrize(
    "contact",
    ["_ravi.k@example.com", "ravi.k%40example.com", "rávi.k@example.com",
     "+91 98123 45678", "+91-98123-45678", "+1 (415) 555-0123", "%2B919812345678"],
)
def test_less_common_contact_formats_are_masked(contact):
    text = redact(f"Rejected {contact} today")
    assert "vi.k" not in text and "98123" not in text and "555" not in text
    assert text.startswith("Rejected ") and text.endswith(" today")


def test_a_reply_containing_the_key_is_not_cached(tmp_path):
    from AeroScout.flight_search import FlightSearch

    search = FlightSearch(api_key=FAKE_KEY, cache_name=str(tmp_path / "cache"))
    reply = requests.Response()
    reply._content = f"Invalid key {FAKE_KEY}".encode()
    assert not search.session.settings.filter_fn(reply)
    reply._content = b"{}"
    assert search.session.settings.filter_fn(reply)
