"""Demo mode: made-up fares, no keys, no network.

Everything here is fictional and generated from a fixed seed. The demo runs the
real price-check cycle, but with these stand-ins, so no Sheety, SerpAPI, Twilio
or email client is ever created, even if keys are present.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .app import AeroScoutApp
from .flight_search import SearchCounter
from .history import FareHistory
from .insights import PriceInsights
from .logger import setup_logger
from .replay import NEW_LOW, replay


DEMO_LABEL = "Demo data"
DEMO_ORIGIN = "BOM"
DEMO_CURRENCY = "INR"
DEMO_TRIP_START = 38  # days from today
DEMO_TRIP_LENGTH = 7
DEMO_BUDGET = 250
DAY = 24 * 60 * 60

logger = setup_logger(__name__)


@dataclass(frozen=True)
class DemoRoute:
    """A fictional route: its fares over time and what the sheet says about it."""

    code: str
    city: str
    days: int  # how many past days have a check
    start: int  # first fare
    end: int  # last fare before today
    today: int  # fare the demo search returns
    wobble: int  # size of the daily noise
    typical: tuple[int, int] | None = None
    stops: int = 0
    target: int | None = None


DEMO_ROUTES = (
    DemoRoute("DXB", "Dubai", 45, 24400, 21200, 17850, 700, typical=(19000, 26500)),
    DemoRoute("SIN", "Singapore", 45, 21800, 31900, 33600, 800, typical=(20500, 29000)),
    DemoRoute("DEL", "Delhi", 45, 8450, 8450, 8450, 0),
    DemoRoute("LHR", "London", 45, 63800, 59600, 56900, 2600, (51000, 66000), stops=1, target=57000),
    DemoRoute("BKK", "Bangkok", 45, 19600, 15400, 14200, 520),
    DemoRoute("NRT", "Tokyo", 3, 47200, 46100, 46800, 600, stops=1),
)


def demo_dates(today: date) -> tuple[date, date]:
    depart = today + timedelta(days=DEMO_TRIP_START)
    return depart, depart + timedelta(days=DEMO_TRIP_LENGTH)


def demo_fares(route: DemoRoute, seed_note: str = "") -> list[int]:
    """Return one fare per past day. The same route always gives the same fares."""
    rng = random.Random(f"aero-scout-{route.code}{seed_note}")
    fares = []
    for day in range(route.days):
        progress = day / max(route.days - 1, 1)
        base = route.start + (route.end - route.start) * progress
        fares.append(int(round((base + rng.uniform(-1, 1) * route.wobble) / 50) * 50))
    return fares


def build_demo_history(today: date, now: float | None = None) -> FareHistory:
    """Create an in-memory history holding the past of every demo route."""
    now = int(time.time() if now is None else now)
    history = FareHistory(":memory:")
    depart, back = demo_dates(today)

    for route in DEMO_ROUTES:
        _seed_series(history, route, depart, back, now)

    # A second trip on one route shows that travel dates are never mixed.
    delhi = next(route for route in DEMO_ROUTES if route.code == "DEL")
    later = DemoRoute("DEL", delhi.city, 20, 7900, 7350, 7300, 180)
    _seed_series(history, later, depart + timedelta(28), back + timedelta(28), now, " later")

    history.save_routes(
        DEMO_ORIGIN, [(route.code, route.city, min(demo_fares(route))) for route in DEMO_ROUTES]
    )
    _seed_searches(history, now)
    return history


def _seed_searches(history: FareHistory, now: int) -> None:
    """Invent a search count: one route after another, with a fallback where needed."""
    for day in range(30, 0, -1):
        for route in DEMO_ROUTES:
            if day <= route.days:
                for _ in range(2 if route.stops else 1):
                    history.count_search(DEMO_ORIGIN, route.code, at=now - day * DAY)


def build_demo_app(**options: Any) -> AeroScoutApp:
    """Return the real app, wired to stand-ins only."""
    today = date.today()
    return AeroScoutApp(
        DemoSheet(),
        DemoFlightSearch(),
        DemoNotifier(),
        history=build_demo_history(today),
        origin_airport=DEMO_ORIGIN,
        travel_dates=demo_dates(today),
        **options,
    )


def _seed_series(
    history: FareHistory, route: DemoRoute, depart: date, back: date, now: int, note: str = ""
) -> None:
    series_id = history.series_id(
        DEMO_ORIGIN,
        route.code,
        depart.isoformat(),
        back.isoformat(),
        DEMO_CURRENCY,
        "nonstop" if route.stops == 0 else "any",
    )
    first_check = now - route.days * DAY
    fares = demo_fares(route, note)
    for index, fare in enumerate(fares):
        insights = _demo_insights(route, first_check, with_history=index == 0)
        history.add_observation(series_id, fare, route.stops, insights, at=first_check + index * DAY)

    # The alerts this tool would have sent, found with the real rule.
    seen = [(first_check + index * DAY, float(fare)) for index, fare in enumerate(fares)]
    for at, fare in replay(NEW_LOW, seen).alerts:
        history.add_alert(series_id, "demo", "New low", fare, None, at=at, sheet_updated=True)


def _demo_insights(route: DemoRoute, first_check: int, with_history: bool) -> PriceInsights:
    """Invent what Google would send, including fares from before our first check."""
    if route.typical is None:
        return PriceInsights()
    low, high = route.typical
    points = []
    if with_history:
        rng = random.Random(f"google-{route.code}")
        for day in range(20, 0, -1):
            fare = route.start + rng.uniform(-1, 1) * (high - low) * 0.25
            points.append((first_check - day * DAY, float(round(fare / 50) * 50)))
    return PriceInsights(float(low), float(high), tuple(points))


class DemoSheet:
    """Stands in for DataManager. Nothing is read from or written to a real sheet."""

    def __init__(self) -> None:
        self._rows = [
            {
                "id": number,
                "city": route.city,
                "iataCode": route.code,
                "lowestPrice": min(demo_fares(route)),
                "targetPrice": route.target or "",
            }
            for number, route in enumerate(DEMO_ROUTES, start=2)
        ]

    def get_destination_data(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._rows]

    def get_customer_emails(self) -> list[str]:
        return ["traveller@example.com"]

    def update_lowest_price(self, row_id: int | str, lowest_price: float) -> dict[str, Any]:
        for row in self._rows:
            if row["id"] == row_id:
                row["lowestPrice"] = lowest_price
        return {}


class DemoFlightSearch:
    """Stands in for FlightSearch and answers in SerpAPI's shape."""

    counter: SearchCounter | None = None

    def check_flights(
        self, origin: str, destination: str, from_date: str, return_date: str, is_direct: bool = True
    ) -> dict[str, Any]:
        route = next(route for route in DEMO_ROUTES if route.code == destination)
        for _ in range(2 if route.stops else 1):
            if self.counter:
                self.counter.begin(origin, destination)
        response: dict[str, Any] = {
            "search_parameters": {"currency": DEMO_CURRENCY},
            "search_metadata": {
                "direct_only": route.stops == 0,
                "from_date": from_date,
                "return_date": return_date,
            },
            "best_flights": [
                {
                    "price": route.today,
                    "stops": route.stops,
                    "flights": [
                        {
                            "departure_airport": {"id": origin, "time": f"{from_date} 09:30"},
                            "arrival_airport": {"id": destination, "time": f"{from_date} 15:10"},
                        }
                    ],
                }
            ],
        }
        if route.typical:
            response["price_insights"] = {"typical_price_range": list(route.typical)}
        return response


class DemoNotifier:
    """Stands in for NotificationManager and sends nothing."""

    email_configured = True
    whatsapp_configured = False
    sms_configured = False

    def __init__(self) -> None:
        self.messages: list[str] = []

    def send_email(self, flight: Any, recipients: Any) -> None:
        from .notification_manager import NotificationManager

        self.messages.append(NotificationManager.format_low_price_alert(flight))
        logger.info("%s: an alert for %s would go out now. Nothing was sent.", DEMO_LABEL, flight.destination)
