"""Choose which routes to check when searches are limited.

SerpAPI's plans count searches per month, and one route can use two: nonstop
first, then any number of stops. The planner keeps a cautious local count and
spends what is left on the routes that need it most.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from datetime import date
from typing import Iterator, Sequence


HOUR = 60 * 60
DAY = 24 * HOUR
WINDOW_DAYS = 31  # no billing month is longer, whatever day it starts on
SEARCHES_PER_ROUTE = 2  # nonstop, plus the search with stops when that is empty


@dataclass(frozen=True)
class Candidate:
    """A route that could be checked now."""

    destination: str
    last_checked: int | None = None  # time of the last search
    last_price: float | None = None
    recorded_low: float | None = None


@dataclass(frozen=True)
class PlannedCheck:
    destination: str
    score: float
    reason: str


@dataclass(frozen=True)
class Budget:
    """A monthly search budget, spread evenly over the days."""

    monthly: int
    used_window: int = 0
    used_today: int = 0  # in the last 24 hours

    @property
    def daily(self) -> int:
        return max(self.monthly // WINDOW_DAYS, SEARCHES_PER_ROUTE)

    @property
    def available(self) -> int:
        return max(min(self.monthly - self.used_window, self.daily - self.used_today), 0)

    @property
    def allows_a_route(self) -> bool:
        """Whether a route can be checked even if it needs its second search."""
        return self.available >= SEARCHES_PER_ROUTE

    def shortest_gap(self, routes: int) -> float:
        """Seconds between checks of one route that the budget could sustain.

        Without this, one route would use a whole day's searches in the first
        hours and then go unwatched until the next day.
        """
        return routes * DAY / self.daily


def plan(
    candidates: Sequence[Candidate], depart: date, today: date, now: int
) -> Iterator[PlannedCheck]:
    """Yield routes in the order they should be checked, most important first.

    Points for waiting grow without limit while the others are capped, so every
    route reaches the front in the end. Equal scores go in alphabetical order.
    """
    days_left = max((depart - today).days, 0)
    queue = []
    for candidate in candidates:
        score, reason = _score(candidate, days_left, now)
        heapq.heappush(queue, (-score, candidate.destination, reason))
    while queue:
        negative_score, destination, reason = heapq.heappop(queue)
        yield PlannedCheck(destination, round(-negative_score, 2), reason)


def _score(candidate: Candidate, days_left: int, now: int) -> tuple[float, str]:
    if candidate.last_checked is None:
        waiting, waited = float(WINDOW_DAYS), "never checked"
    else:
        hours = max(now - candidate.last_checked, 0) / HOUR
        waiting, waited = hours / 24, f"last checked {_ago(hours)}"

    soon = 1 / (1 + days_left / 14)
    reasons = [waited, f"leaves in {days_left} {'day' if days_left == 1 else 'days'}"]

    closeness = 0.0
    if candidate.last_price and candidate.recorded_low:
        above = candidate.last_price / candidate.recorded_low - 1
        closeness = min(max(1 - above * 4, 0.0), 1.0)  # nothing once 25% above the low
        reasons.append("at its recorded low" if above < 0.005 else f"{above:.0%} above its recorded low")

    return waiting + soon + closeness, ", ".join(reasons)


def _ago(hours: float) -> str:
    if hours < 1:
        return "under an hour ago"
    if hours < 48:
        return f"{hours:.0f} h ago"
    return f"{hours / 24:.0f} days ago"


def monthly_searches(routes: int, interval_seconds: int) -> tuple[int, int]:
    """Return the fewest and most searches a 30-day loop would use without a budget."""
    # Repeats within the 15-minute cache are answered locally.
    cycles = 30 * DAY // max(interval_seconds, 15 * 60)
    return routes * cycles, routes * cycles * SEARCHES_PER_ROUTE
