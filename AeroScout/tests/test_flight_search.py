import pytest
import requests

from AeroScout.flight_search import FlightSearch, FlightSearchError


class Reply:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class Session:
    def __init__(self, *payloads):
        self.payloads = list(payloads)
        self.params = []

    def get(self, url, params, timeout):
        self.params.append(dict(params))
        payload = self.payloads.pop(0)
        if isinstance(payload, requests.RequestException):
            raise payload
        return Reply(payload)


FOUND = {"best_flights": [{"price": 1}]}
ROUTE = ("BOM", "DXB", "2030-01-01", "2030-01-08")


def test_nonstop_search_uses_the_documented_parameter():
    session = Session(dict(FOUND))
    data = FlightSearch("test-key", session).check_flights(*ROUTE)
    assert session.params[0]["stops"] == "1"
    assert "max_stops" not in session.params[0]
    assert data["search_metadata"]["direct_only"] is True


def test_fallback_search_allows_any_number_of_stops():
    session = Session({}, dict(FOUND))
    data = FlightSearch("test-key", session).check_flights(*ROUTE)
    assert len(session.params) == 2
    assert "stops" not in session.params[1]
    assert data["search_metadata"]["direct_only"] is False
    assert data["search_metadata"]["return_date"] == "2030-01-08"


def test_no_nonstop_flights_still_falls_back_to_stops():
    empty = {
        "search_metadata": {"status": "Success"},
        "error": "Google Flights hasn't returned any results for this query.",
    }
    session = Session(empty, dict(FOUND))
    assert FlightSearch("test-key", session).check_flights(*ROUTE)["best_flights"]
    assert len(session.params) == 2


def test_direct_false_searches_once():
    session = Session({})
    FlightSearch("test-key", session).check_flights(*ROUTE, is_direct=False)
    assert len(session.params) == 1


@pytest.mark.parametrize(
    "payload",
    [requests.Timeout("slow"), ValueError("not json"), ["a list"], {"error": "Invalid API key."}],
)
def test_bad_replies_become_flight_search_errors(payload):
    with pytest.raises(FlightSearchError):
        FlightSearch("test-key", Session(payload)).check_flights(*ROUTE)


def test_key_is_required():
    with pytest.raises(FlightSearchError, match="SERPAPI_API_KEY"):
        FlightSearch()
