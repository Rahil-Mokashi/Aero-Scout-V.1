"""Command-line options and output.

Results go to stdout and logs go to stderr, so `--json` output can be piped
straight into another program.
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timezone
from typing import Any, Callable

from .app import CycleReport, RouteResult
from .demo import DEMO_LABEL
from .flight_data import format_money
from .history import FareHistory, Series
from .insights import Verdict
from .planner import Budget, monthly_searches
from .replay import CAVEAT, NEW_LOW, Rule, replay


SCHEMA_VERSION = "1.0"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_CONFIG = 2

EPILOG = """\
With no options, Aero Scout checks every route on a loop, as set in AeroScout/.env.

exit codes:
  0  finished
  1  a route or service failed, or nothing was found
  2  a setting or option is wrong
"""


class NothingFound(LookupError):
    """Raised when the history holds nothing for a request."""


def build_parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False)
    for name, text in (
        ("--demo", "use made-up fares; needs no keys and contacts no service"),
        ("--json", "print one JSON object instead of text"),
    ):
        # SUPPRESS lets the flag stand before or after a command.
        shared.add_argument(name, action="store_true", default=argparse.SUPPRESS, help=text)

    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Watch flight prices and send an alert when a cheaper fare appears.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[shared],
    )
    parser.add_argument("--once", action="store_true", help="check every route once, then stop")
    parser.add_argument(
        "--plan", action="store_true", help="show which routes would be checked next, without searching"
    )

    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    history = commands.add_parser("history", parents=[shared], help="show stored fares for a route")
    _add_route(history)

    replay_command = commands.add_parser(
        "replay", parents=[shared], help="show when an alert rule would have fired on stored fares"
    )
    _add_route(replay_command)
    rule = replay_command.add_mutually_exclusive_group(required=True)
    rule.add_argument("--target", type=_rule("target"), dest="rule", metavar="PRICE", help="fare reaches a price")
    rule.add_argument("--drop", type=_rule("drop"), dest="rule", metavar="PERCENT", help="fare falls below the first one by a percentage")
    rule.add_argument("--new-low", action="store_const", const=NEW_LOW, dest="rule", help="fare is the lowest so far")
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.demo = getattr(args, "demo", False)
    args.json = getattr(args, "json", False)
    return args


def _add_route(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("route", type=_route, help="origin and destination, such as BOM-DXB")
    parser.add_argument("--depart", type=_iso_date, help="only the trip leaving on this date (YYYY-MM-DD)")


def _route(text: str) -> tuple[str, str]:
    parts = text.upper().replace("/", "-").split("-")
    if len(parts) != 2 or not all(part.isalnum() for part in parts):
        raise argparse.ArgumentTypeError("write the route like BOM-DXB")
    return parts[0], parts[1]


def _rule(kind: str) -> Callable[[str], Rule]:
    def read(text: str) -> Rule:
        try:
            return Rule(kind, float(text))
        except ValueError as exc:
            known = str(exc) if str(exc).startswith("A ") else f"{text!r} is not a number"
            raise argparse.ArgumentTypeError(known) from None

    return read


def _iso_date(text: str) -> str:
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError("write the date like 2027-01-31") from None


# Building results


def envelope(command: str, demo: bool, exit_code: int, **payload: Any) -> dict[str, Any]:
    """Wrap a result in the fields every JSON reply has."""
    return {
        "schema_version": SCHEMA_VERSION,
        "command": command,
        "demo": demo,
        "generated_at": iso_time(datetime.now(timezone.utc).timestamp()),
        "exit_code": exit_code,
        "error": None,
        **payload,
    }


def check_payload(report: CycleReport, app: Any) -> dict[str, Any]:
    return {
        "origin": app.origin_airport,
        "depart_date": app.from_date,
        "return_date": app.return_date,
        "routes": [_route_payload(route) for route in report.routes],
    }


def _route_payload(route: RouteResult) -> dict[str, Any]:
    flight = route.flight
    return {
        "destination": route.destination,
        "status": route.status,
        "detail": route.detail or None,
        "price": flight.price if flight else None,
        "currency": flight.currency if flight else None,
        "stops": flight.stops if flight else None,
        "previous_lowest": route.stored_lowest,
        "target_price": route.target,
        "alert_reasons": route.reasons,
        "verdict": verdict_payload(route.verdict),
    }


def plan_payload(app: Any, interval_seconds: int) -> dict[str, Any]:
    checks = app.plan_checks()
    budget = app.budget()
    fewest, most = monthly_searches(len(checks), interval_seconds)
    if budget:
        fewest, most = min(fewest, budget.monthly), min(most, budget.monthly)
    return {
        "budget": budget_payload(budget),
        "projected_30_day_searches": {"fewest": fewest, "most": most},
        "routes": [
            {"position": number, "destination": check.destination, "score": check.score, "reason": check.reason}
            for number, check in enumerate(checks, start=1)
        ],
    }


def budget_payload(budget: Budget | None) -> dict[str, Any] | None:
    if budget is None:
        return None
    return {
        "monthly": budget.monthly,
        "used_last_31_days": budget.used_window,
        "daily": budget.daily,
        "used_last_24_hours": budget.used_today,
        "available_now": budget.available,
    }


def verdict_payload(verdict: Verdict | None) -> dict[str, Any] | None:
    if verdict is None:
        return None
    return {
        "label": verdict.label,
        "reason": verdict.reason,
        "basis": verdict.basis,
        "sample_size": verdict.sample_size,
    }


def find_trips(history: FareHistory, route: tuple[str, str], depart: str | None) -> list[Series]:
    trips = [t for t in history.route_series(*route) if depart is None or t.depart_date == depart]
    if not trips:
        when = f" leaving on {depart}" if depart else ""
        raise NothingFound(f"No fares are stored for {route[0]}-{route[1]}{when} yet.")
    return trips


def trip_payload(trip: Series) -> dict[str, Any]:
    return {
        "origin": trip.origin,
        "destination": trip.destination,
        "depart_date": trip.depart_date,
        "return_date": trip.return_date,
        "currency": trip.currency,
        "stop_filter": trip.stop_filter,
    }


def series_points(history: FareHistory, series_id: int) -> list[dict[str, Any]]:
    """Return every stored fare in time order, saying where each one came from."""
    points = [
        {"at": at, "price": price, "source": "google"} for at, price in history.google_points(series_id)
    ]
    points += [
        {"at": seen.at, "price": seen.price, "source": "observed"}
        for seen in history.observations(series_id)
    ]
    return sorted(points, key=lambda point: point["at"])


def history_payload(
    history: FareHistory, route: tuple[str, str], depart: str | None
) -> dict[str, Any]:
    trips = []
    for trip in find_trips(history, route, depart):
        trips.append(
            {
                **trip_payload(trip),
                "verdict": verdict_payload(history.verdict(trip.id)),
                "points": [
                    {**point, "at": iso_time(point["at"])} for point in series_points(history, trip.id)
                ],
                "alerts": [
                    {"at": iso_time(sent.at), "price": sent.price, "reason": sent.reason}
                    for sent in history.alerts(trip.id)
                ],
            }
        )
    return {"trips": trips}


def replay_payload(history: FareHistory, trip: Series, rule: Rule) -> dict[str, Any]:
    points = series_points(history, trip.id)
    result = replay(rule, [(point["at"], point["price"]) for point in points])
    lowest = result.lowest
    return {
        "trip": trip_payload(trip),
        "rule": {"kind": rule.kind, "value": rule.value, "text": str(rule)},
        "alerts": [{"at": iso_time(at), "price": price} for at, price in result.alerts],
        "alert_count": len(result.alerts),
        "lowest": {"at": iso_time(lowest[0]), "price": lowest[1]} if lowest else None,
        "first_alert_above_lowest": result.gap,
        "sample": {
            "size": result.sample_size,
            "observed": sum(point["source"] == "observed" for point in points),
            "google": sum(point["source"] == "google" for point in points),
        },
        "caveat": CAVEAT,
    }


def iso_time(at: float) -> str:
    return datetime.fromtimestamp(int(at), timezone.utc).isoformat().replace("+00:00", "Z")


# Printing


def print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, allow_nan=False))


def print_check(payload: dict[str, Any]) -> None:
    _print_label(payload)
    print(f"From {payload['origin']}, {payload['depart_date']} to {payload['return_date']}\n")
    rows = []
    for route in payload["routes"]:
        verdict = route["verdict"]
        rows.append(
            (
                route["destination"] or "?",
                _money(route["price"], route["currency"]),
                _money(route["previous_lowest"], route["currency"]),
                verdict["label"] if verdict else "-",
                route["status"].replace("_", " "),
            )
        )
    _print_table(("TO", "FARE", "LOWEST BEFORE", "VERDICT", "RESULT"), rows)


def print_plan(payload: dict[str, Any]) -> None:
    _print_label(payload)
    budget, projected = payload["budget"], payload["projected_30_day_searches"]
    if budget:
        print(
            f"Budget: {budget['used_last_31_days']} of {budget['monthly']} searches used in the last 31 days, "
            f"{budget['used_last_24_hours']} of {budget['daily']} in the last 24 hours."
        )
    else:
        print("Budget: none set, so every route is checked in every cycle.")
    print(f"A 30-day loop would use {projected['fewest']} to {projected['most']} searches.")
    print("This is a local count, not SerpAPI's own.\n")
    rows = [
        (str(route["position"]), route["destination"], f"{route['score']:.2f}", route["reason"])
        for route in payload["routes"]
    ]
    _print_table(("#", "TO", "SCORE", "WHY"), rows)


def print_history(payload: dict[str, Any]) -> None:
    _print_label(payload)
    for trip in payload["trips"]:
        print(_trip_title(trip))
        verdict = trip["verdict"]
        print(f"{verdict['label']}: {verdict['reason']}\n")
        rows = [
            (
                point["at"][:10],
                _money(point["price"], trip["currency"]),
                "your check" if point["source"] == "observed" else "Google history",
            )
            for point in trip["points"]
        ]
        _print_table(("DATE", "FARE", "SOURCE"), rows)
        for sent in trip["alerts"]:
            print(f"Alert sent {sent['at'][:10]}: {_money(sent['price'], trip['currency'])} ({sent['reason']})")
        print()


def print_replay(payload: dict[str, Any]) -> None:
    _print_label(payload)
    trip, lowest, sample = payload["trip"], payload["lowest"], payload["sample"]
    currency = trip["currency"]
    print(_trip_title(trip))
    print(f"Rule: {payload['rule']['text']}\n")
    if payload["alerts"]:
        _print_table(
            ("ALERT", "FARE"), [(a["at"][:10], _money(a["price"], currency)) for a in payload["alerts"]]
        )
    else:
        print("This rule would not have sent an alert.")
    print(f"\nLowest fare seen: {_money(lowest['price'], currency)} on {lowest['at'][:10]}.")
    if payload["alerts"]:
        print(f"The first alert was {_money(payload['first_alert_above_lowest'], currency)} above that.")
    print(
        f"Based on {sample['size']} fares: {sample['observed']} of your checks and "
        f"{sample['google']} from Google's history. {payload['caveat']}"
    )


def _trip_title(trip: dict[str, Any]) -> str:
    stops = "nonstop only" if trip["stop_filter"] == "nonstop" else "any number of stops"
    return (
        f"{trip['origin']} to {trip['destination']}, "
        f"{trip['depart_date']} to {trip['return_date']}, {stops}"
    )


def _print_label(payload: dict[str, Any]) -> None:
    if payload["demo"]:
        print(f"{DEMO_LABEL}: these fares are made up.\n")


def _money(price: float | None, currency: str | None) -> str:
    return "-" if price is None else format_money(price, currency or "USD")


def _print_table(head: tuple[str, ...], rows: list[tuple[str, ...]]) -> None:
    widths = [max(len(row[i]) for row in [head, *rows]) for i in range(len(head))]
    for row in [head, *rows]:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
