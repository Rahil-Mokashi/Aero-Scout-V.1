"""Read-only API and page for the local dashboard.

It reads the fare history file and nothing else. No route here searches for
flights, sends a message or changes the sheet, and only fields built by hand
below are returned, so settings and contact details cannot slip out.
"""

from __future__ import annotations

import math
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterator, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..app import plan_routes, read_budget, read_usage
from ..cli import budget_payload, replay_payload, series_points, trip_payload, verdict_payload
from ..config import load_environment
from ..demo import DEMO_BUDGET, build_demo_app
from ..history import FareHistory, HistoryError, Route, Series
from ..replay import Rule


STATIC = Path(__file__).with_name("static")
SPARK_POINTS = 30

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}

HistorySource = Callable[[], Iterator["FareHistory | None"]]


def create_demo_dashboard() -> FastAPI:
    """Serve made-up fares, including one demo check made just now."""
    app = build_demo_app()
    app.run_once()

    def source() -> Iterator[FareHistory]:
        yield app.history

    return create_dashboard(source, demo=True, monthly_budget=DEMO_BUDGET)


def create_live_dashboard() -> FastAPI:
    """Serve the local history file, opened read-only for each request."""
    load_environment()

    def source() -> Iterator[FareHistory | None]:
        if not Path(FareHistory.configured_path()).exists():
            yield None
            return
        history = FareHistory(read_only=True)
        try:
            yield history
        finally:
            history.close()

    return create_dashboard(source, demo=False, monthly_budget=read_budget())


def create_dashboard(source: HistorySource, *, demo: bool, monthly_budget: int | None) -> FastAPI:
    # The built-in API pages load scripts from a CDN, so they stay off.
    app = FastAPI(title="Aero Scout", docs_url=None, redoc_url=None, openapi_url=None)
    # A page on another site could point its own domain at 127.0.0.1 and read
    # this server. Checking the Host header stops that.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Callable[..., Any]) -> Any:
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.exception_handler(HistoryError)
    def history_problem(request: Request, exc: HistoryError) -> JSONResponse:
        return JSONResponse({"detail": "The fare history file could not be read."}, status_code=503)

    @app.get("/api/overview")
    def overview(history: FareHistory | None = Depends(source)) -> dict[str, Any]:
        reply = {"demo": demo, "has_history": history is not None, "routes": [], "searches": None}
        if history is None:
            return reply
        routes = history.routes()
        reply["routes"] = [row for route in routes if (row := _board_row(history, route))]
        reply["searches"] = _searches(history, routes, monthly_budget)
        return reply

    @app.get("/api/trips/{trip_id}")
    def trip(trip_id: int, history: FareHistory | None = Depends(source)) -> dict[str, Any]:
        series = _find(history, trip_id)
        observed = history.observations(series.id)
        latest = observed[-1]
        return {
            "demo": demo,
            "id": series.id,
            **trip_payload(series),
            "city": _city(history, series),
            "price": latest.price,
            "stops": latest.stops,
            "checked_at": latest.at,
            "typical": [latest.typical_low, latest.typical_high] if latest.typical_low else None,
            "verdict": verdict_payload(history.verdict(series.id)),
            "points": series_points(history, series.id),
            "alerts": [vars(alert) for alert in history.alerts(series.id)],
            "other_trips": [
                {"id": other.id, "depart_date": other.depart_date, "return_date": other.return_date,
                 "stop_filter": other.stop_filter, "currency": other.currency}
                for other in history.route_series(series.origin, series.destination)
                if other.id != series.id
            ],
        }

    @app.get("/api/trips/{trip_id}/replay")
    def replay_rule(
        trip_id: int,
        rule: Literal["target", "new_low", "drop"],
        value: float | None = Query(default=None),
        history: FareHistory | None = Depends(source),
    ) -> dict[str, Any]:
        series = _find(history, trip_id)
        if value is not None and not math.isfinite(value):
            raise HTTPException(422, "Enter a number.")
        try:
            chosen = Rule(rule, None if rule == "new_low" else value)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return replay_payload(history, series, chosen)

    @app.get("/")
    def page() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _find(history: FareHistory | None, trip_id: int) -> Series:
    in_range = abs(trip_id) < 2**63  # SQLite's largest whole number
    series = history.get_series(trip_id) if history and in_range else None
    if series is None or not history.observations(series.id):
        raise HTTPException(404, "This trip is not in the fare history.")
    return series


def _city(history: FareHistory, series: Series) -> str:
    return next(
        (
            route.city
            for route in history.routes()
            if (route.origin, route.destination) == (series.origin, series.destination)
        ),
        "",
    )


def _board_row(history: FareHistory, route: Route) -> dict[str, Any] | None:
    """Describe the most recently checked trip on a route."""
    trips = history.route_series(route.origin, route.destination)
    if not trips:
        return {"id": None, "origin": route.origin, "destination": route.destination, "city": route.city}
    series = trips[0]
    observed = history.observations(series.id)
    return {
        "id": series.id,
        **trip_payload(series),
        "city": route.city,
        "price": observed[-1].price,
        "change": observed[-1].price - observed[-2].price if len(observed) > 1 else None,
        "verdict": verdict_payload(history.verdict(series.id)),
        "checked_at": observed[-1].at,
        "spark": [seen.price for seen in observed[-SPARK_POINTS:]],
    }


def _searches(history: FareHistory, routes: list[Route], monthly: int | None) -> dict[str, Any]:
    now, today = int(time.time()), date.today()
    trips = [history.route_series(route.origin, route.destination)[:1] for route in routes]
    departures = [date.fromisoformat(trip.depart_date) for found in trips for trip in found]
    checks = plan_routes(
        history,
        [(route.origin, route.destination, route.recorded_low) for route in routes],
        max(departures, default=today),
        today,
        now,
    )
    usage = read_usage(history, monthly or 0, now)
    return {
        "used_last_31_days": usage.used_window,
        "budget": budget_payload(usage) if monthly else None,
        "next": [{"destination": check.destination, "reason": check.reason} for check in checks],
    }
