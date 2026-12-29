"""Say whether a fare is low, typical or high, and show the evidence."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import quantiles
from typing import Any, Sequence

from .flight_data import parse_price


MIN_OWN_POINTS = 10


@dataclass(frozen=True)
class PriceInsights:
    """The parts of SerpAPI's `price_insights` that Aero Scout uses."""

    typical_low: float | None = None
    typical_high: float | None = None
    history: tuple[tuple[int, float], ...] = ()


@dataclass(frozen=True)
class Verdict:
    """A judgement on one fare, always with its reason and sample size."""

    label: str  # "Low", "Typical", "High" or "Not enough data"
    reason: str
    basis: str  # "google_range", "own_history" or "none"
    sample_size: int


def parse_price_insights(response: Any) -> PriceInsights:
    """Read `price_insights`, dropping anything missing or malformed."""
    raw = response.get("price_insights") if isinstance(response, dict) else None
    if not isinstance(raw, dict):
        return PriceInsights()

    low = high = None
    typical = raw.get("typical_price_range")
    if isinstance(typical, (list, tuple)) and len(typical) == 2:
        low, high = parse_price(typical[0]), parse_price(typical[1])
        if low is None or high is None or low > high:
            low = high = None

    points: dict[int, float] = {}
    history = raw.get("price_history")
    for entry in history if isinstance(history, (list, tuple)) else ():
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        at, price = entry[0], parse_price(entry[1])
        if isinstance(at, int) and not isinstance(at, bool) and 0 < at < 2**33 and price is not None:
            points[at] = price

    return PriceInsights(low, high, tuple(sorted(points.items())))


def judge(
    price: float,
    typical_low: float | None,
    typical_high: float | None,
    earlier_prices: Sequence[float],
) -> Verdict:
    """Compare a fare with Google's typical range, or with this trip's own past.

    This describes the past. It does not predict where the fare will go.
    """
    count = len(earlier_prices)
    if typical_low is not None and typical_high is not None:
        span = f"Google's typical range of {typical_low:,.0f} to {typical_high:,.0f}"
        if price < typical_low:
            return Verdict("Low", f"Below {span}.", "google_range", count)
        if price > typical_high:
            return Verdict("High", f"Above {span}.", "google_range", count)
        return Verdict("Typical", f"Inside {span}.", "google_range", count)

    if count < MIN_OWN_POINTS:
        seen = f"only {count} earlier {'check' if count == 1 else 'checks'}" if count else "no earlier checks"
        return Verdict(
            "Not enough data",
            f"No typical range from Google, and {seen} of this trip. At least {MIN_OWN_POINTS} are needed.",
            "none",
            count,
        )

    lower, _, upper = quantiles(earlier_prices, n=4, method="inclusive")
    span = f"of {count} earlier checks of this trip"
    if price < lower:
        return Verdict("Low", f"In the cheapest quarter {span}.", "own_history", count)
    if price > upper:
        return Verdict("High", f"In the dearest quarter {span}.", "own_history", count)
    return Verdict("Typical", f"In the middle half {span}.", "own_history", count)
