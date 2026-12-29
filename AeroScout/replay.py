"""Alert rules, and a replay that shows when a rule would have fired.

The live price check and the replay call the same `should_alert`, so a replay
cannot describe a rule that behaves differently in real use.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


CAVEAT = "Past fares do not predict future ones."


@dataclass(frozen=True)
class Rule:
    """When to send an alert."""

    kind: str  # "target", "new_low" or "drop"
    value: float | None = None

    def __post_init__(self) -> None:
        if self.kind not in {"target", "new_low", "drop"}:
            raise ValueError(f"Unknown alert rule: {self.kind}")
        if self.kind == "target" and not (self.value and 0 < self.value < float("inf")):
            raise ValueError("A target price must be more than 0.")
        if self.kind == "drop" and not (self.value and 0 < self.value < 100):
            raise ValueError("A percentage drop must be between 0 and 100.")

    def __str__(self) -> str:
        if self.kind == "target":
            return f"fare reaches {self.value:,.0f}"
        if self.kind == "drop":
            return f"fare is {self.value:g}% below the first one"
        return "fare is the lowest so far"


NEW_LOW = Rule("new_low")


@dataclass(frozen=True)
class Past:
    """Everything a rule may know about earlier fares."""

    first: float | None = None
    lowest: float | None = None
    previous: float | None = None

    def then(self, price: float) -> "Past":
        """Return the past as it looks after one more fare."""
        return Past(
            first=price if self.first is None else self.first,
            lowest=price if self.lowest is None else min(price, self.lowest),
            previous=price,
        )


def should_alert(rule: Rule, price: float, past: Past) -> bool:
    """Decide on one fare, knowing only the fares before it.

    A target or a percentage drop fires when its line is crossed, not again on
    every later check below it. It can fire again once the fare has gone back up.
    """
    if rule.kind == "new_low":
        return past.lowest is not None and price < past.lowest

    if rule.kind == "target":
        line = rule.value
    elif past.first is None:
        return False  # nothing to measure a drop from
    else:
        line = past.first * (1 - rule.value / 100)
    return price <= line and (past.previous is None or past.previous > line)


@dataclass(frozen=True)
class Replay:
    """The alerts a rule would have sent over a list of (time, fare) points."""

    rule: Rule
    alerts: tuple[tuple[int, float], ...]
    sample_size: int
    lowest: tuple[int, float] | None

    @property
    def gap(self) -> float | None:
        """How much more the first alert's fare was than the lowest fare seen."""
        if not self.alerts or self.lowest is None:
            return None
        return self.alerts[0][1] - self.lowest[1]


def replay(rule: Rule, points: Sequence[tuple[int, float]]) -> Replay:
    """Walk the fares in time order and apply the rule at each step."""
    alerts = []
    past = Past()
    ordered = sorted(points, key=lambda point: point[0])
    for at, price in ordered:
        if should_alert(rule, price, past):
            alerts.append((at, price))
        past = past.then(price)
    lowest = min(ordered, key=lambda point: point[1], default=None)
    return Replay(rule, tuple(alerts), len(ordered), lowest)
