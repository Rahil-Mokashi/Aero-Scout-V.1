"""Offline stand-ins for the sheet, the flight search and the alert channels."""

from __future__ import annotations

from AeroScout.data_manager import DataManagerError
from AeroScout.flight_search import FlightSearchError
from AeroScout.notification_manager import NotificationError


def flight_response(origin, destination, from_date, return_date, price, **extra):
    """Build a small response in SerpAPI's shape."""
    flights = []
    if price is not None:
        flights = [
            {
                "price": price,
                "flights": [
                    {
                        "departure_airport": {"id": origin, "time": f"{from_date} 08:00"},
                        "arrival_airport": {"id": destination, "time": f"{from_date} 12:00"},
                    }
                ],
            }
        ]
    return {
        "best_flights": flights,
        "search_metadata": {
            "return_date": return_date,
            "from_date": from_date,
            "origin": origin,
            "destination": destination,
            "direct_only": True,
        },
        **extra,
    }


class FakeSheet:
    def __init__(self, rows, emails=("person@example.com",)):
        self.rows = [dict(row) for row in rows]
        self.emails = list(emails)
        self.updates = []
        self.fail_updates = False
        self.fail_reads = 0
        self.log = []

    def get_destination_data(self):
        if self.fail_reads:
            self.fail_reads -= 1
            raise DataManagerError("Sheety GET request failed for prices")
        return [dict(row) for row in self.rows]

    def get_customer_emails(self):
        return list(self.emails)

    def update_lowest_price(self, row_id, lowest_price):
        self.log.append("update")
        if self.fail_updates:
            raise DataManagerError("Sheety PUT request failed")
        self.updates.append((row_id, lowest_price))
        for row in self.rows:
            if row["id"] == row_id:
                row["lowestPrice"] = lowest_price
        return {}


class FakeSearch:
    """Return a price per destination. A price of `Exception` type raises."""

    def __init__(self, prices, **extra):
        self.prices = dict(prices)
        self.extra = extra
        self.calls = []

    def check_flights(self, origin, destination, from_date, return_date, is_direct=True):
        self.calls.append((destination, from_date, return_date))
        price = self.prices[destination]
        if isinstance(price, Exception):
            raise price
        return flight_response(origin, destination, from_date, return_date, price, **self.extra)


class FakeNotifier:
    def __init__(self, email=True, whatsapp=False, sms=False, failing=(), log=None):
        self.email_configured = email
        self.whatsapp_configured = whatsapp
        self.sms_configured = sms
        self.failing = set(failing)
        self.sent = []
        self.log = log if log is not None else []

    def _send(self, channel, flight, to=None):
        if channel in self.failing:
            raise NotificationError(f"{channel} is down")
        self.log.append("send")
        self.sent.append((channel, flight, to))

    def send_email(self, flight, recipients):
        self._send("email", flight, recipients)

    def send_whatsapp(self, flight, to_number=None):
        self._send("whatsapp", flight, to_number)

    def send_sms(self, flight, to_number=None):
        self._send("sms", flight, to_number)


SEARCH_DOWN = FlightSearchError("SerpAPI flight search failed")
