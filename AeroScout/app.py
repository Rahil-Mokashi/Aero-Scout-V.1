"""The price-check cycle: read the sheet, search, alert, then update the sheet."""

from __future__ import annotations

import math
import os
import sqlite3
import time
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any, Callable

from .config import ConfigError, load_environment, read_int_setting
from .data_manager import DataManager
from .flight_data import FlightData, find_cheapest_flight, format_money
from .flight_search import FlightSearch
from .history import FareHistory, HistoryError
from .insights import Verdict, parse_price_insights
from .logger import setup_logger
from .notification_manager import NotificationManager
from .planner import (
    DAY,
    WINDOW_DAYS,
    Budget,
    Candidate,
    PlannedCheck,
    monthly_searches,
    plan,
)
from .redact import redact
from .replay import NEW_LOW, Past, Rule, should_alert


DEFAULT_CHECK_INTERVAL_SECONDS = 60 * 60
SERPAPI_FREE_SEARCHES = 250  # a month, on the free plan as listed in December 2026
logger = setup_logger(__name__)


@dataclass
class RouteResult:
    """What happened to one sheet row during a cycle."""

    destination: str
    status: str
    detail: str = ""
    flight: FlightData | None = None
    stored_lowest: float | None = None
    verdict: Verdict | None = None
    target: float | None = None
    reasons: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return self.status in {"failed", "alert_failed"}


@dataclass
class CycleReport:
    """Results of one complete price-check cycle."""

    routes: list[RouteResult] = field(default_factory=list)

    @property
    def failed_routes(self) -> list[RouteResult]:
        return [route for route in self.routes if route.failed]


@dataclass
class Delivery:
    """How many alert messages were tried and how many got through."""

    attempted: int = 0
    delivered: int = 0


class HistoryCounter:
    """Keep the search count in the history file."""

    def __init__(self, app: "AeroScoutApp") -> None:
        self._app = app

    def begin(self, origin: str, destination: str) -> int | None:
        app = self._app
        search_id = app._with_history(
            lambda history: history.count_search(origin, destination, at=int(app._now()))
        )
        if search_id is None and app.monthly_budget is not None:
            raise HistoryError("The search was not made, because it could not be counted.")
        return search_id

    def cancel(self, token: int | None) -> None:
        if token is not None:
            self._app._with_history(lambda history: history.uncount_search(token))


class AeroScoutApp:
    """Coordinate sheet reads, flight searches, price updates, and alerts."""

    def __init__(
        self,
        data_manager: DataManager | None = None,
        flight_search: FlightSearch | None = None,
        notification_manager: NotificationManager | None = None,
        *,
        history: FareHistory | None = None,
        origin_airport: str | None = None,
        travel_dates: tuple[date, date] | None = None,
        monthly_budget: int | None = None,
        today: Callable[[], date] = date.today,
        now: Callable[[], float] = time.time,
    ) -> None:
        load_environment()

        self.data_manager = data_manager or DataManager()
        self.flight_search = flight_search or FlightSearch()
        self.notification_manager = notification_manager or NotificationManager()
        self._today = today
        self._now = now
        self._fixed_dates = travel_dates

        self.origin_airport = (origin_airport or os.getenv("ORIGIN_AIRPORT", "")).strip().upper()
        if not self.origin_airport:
            raise ConfigError("ORIGIN_AIRPORT is required.")

        self.refresh_dates()
        self.history = history or self._open_history()
        self._loop_interval: int | None = None

        self.monthly_budget = monthly_budget or read_budget()
        if self.monthly_budget is not None and self.history is None:
            raise ConfigError("MONTHLY_SEARCH_BUDGET needs a working HISTORY_DB to count searches.")
        self.flight_search.counter = HistoryCounter(self)

    def refresh_dates(self) -> None:
        """Work out the travel dates for this cycle, so rolling dates keep rolling."""
        if self._fixed_dates:
            from_date, return_date = self._fixed_dates
        else:
            from_date = self._travel_date("FROM_DATE", "FROM_DAYS_AHEAD", 1)
            return_date = self._travel_date("RETURN_DATE", "RETURN_DAYS_AHEAD", 8)

        if from_date < self._today():
            raise ConfigError(f"The departure date {from_date} is in the past. Update FROM_DATE.")
        if return_date < from_date:
            raise ConfigError(
                f"The return date {return_date} is before the departure date {from_date}. "
                "Check FROM_DATE, RETURN_DATE and the *_DAYS_AHEAD settings."
            )

        self.from_date = from_date.isoformat()
        self.return_date = return_date.isoformat()

    def run_once(self) -> CycleReport:
        """Run one complete price-check cycle. One bad route does not stop the rest."""
        logger.info("Starting Aero Scout price check.")
        self.refresh_dates()
        destinations = self.data_manager.get_destination_data()
        customer_emails = self.data_manager.get_customer_emails()

        self._save_routes(destinations)
        self._warn_about_quota(len(destinations))

        if self.monthly_budget is None:
            results = [self._check_safely(row, customer_emails) for row in destinations]
        else:
            results = self._check_within_budget(destinations, customer_emails)
        report = CycleReport(results)

        failed = len(report.failed_routes)
        if failed:
            logger.error(
                "Finished Aero Scout price check. %s of %s routes failed.", failed, len(report.routes)
            )
        else:
            logger.info("Finished Aero Scout price check.")
        return report

    def run_forever(self, interval_seconds: int = DEFAULT_CHECK_INTERVAL_SECONDS) -> None:
        """Run the price-check cycle forever with a fixed sleep interval."""
        self._loop_interval = interval_seconds
        while True:
            try:
                self.run_once()
            except ConfigError:
                raise  # Waiting will not repair a bad setting.
            except Exception:
                logger.exception("This price check failed. Trying again in %s seconds.", interval_seconds)
            time.sleep(interval_seconds)

    # Search budget

    def budget(self) -> Budget | None:
        """Return the budget and what has been used of it."""
        if self.monthly_budget is None:
            return None
        return read_usage(self.history, self.monthly_budget, int(self._now()))

    def plan_checks(self) -> list[PlannedCheck]:
        """Return the current order of routes without searching for anything."""
        return self._planned(self.data_manager.get_destination_data())

    def _planned(self, rows: list[dict[str, Any]]) -> list[PlannedCheck]:
        lows = {self._destination_code(row): self._stored_lowest_price(row) for row in rows if self._usable(row)}
        return plan_routes(
            self.history,
            [(self.origin_airport, code, low) for code, low in lows.items()],
            date.fromisoformat(self.from_date),
            self._today(),
            int(self._now()),
        )

    def _check_within_budget(
        self, rows: list[dict[str, Any]], customer_emails: list[str]
    ) -> list[RouteResult]:
        """Check the most important routes first, and stop before the budget runs out."""
        results: dict[int, RouteResult] = {
            index: self._check_safely(row, customer_emails)  # skipped without a search
            for index, row in enumerate(rows)
            if not self._usable(row)
        }
        planned = self._planned(rows)
        gap = self.budget().shortest_gap(len(planned))

        for check in planned:
            last = self.history.last_search(self.origin_airport, check.destination)
            too_soon = last is not None and self._now() - last < gap
            for index, row in enumerate(rows):
                if index in results or self._destination_code(row) != check.destination:
                    continue
                if too_soon:
                    results[index] = self._deferred(check, "Checked recently enough for this budget.")
                elif not self.budget().allows_a_route:
                    results[index] = self._deferred(check, "The search budget is used up for now.")
                else:
                    results[index] = self._check_safely(row, customer_emails)
        return [results[index] for index in sorted(results)]

    @staticmethod
    def _deferred(check: PlannedCheck, why: str) -> RouteResult:
        logger.info("Not checking %s now. %s", check.destination, why)
        return RouteResult(check.destination, "deferred", why)

    def _warn_about_quota(self, routes: int) -> None:
        """Say once, at the start of a loop, if it would outgrow the free plan."""
        interval, self._loop_interval = self._loop_interval, None
        if interval is None or self.monthly_budget is not None:
            return
        fewest, most = monthly_searches(routes, interval)
        if fewest > SERPAPI_FREE_SEARCHES:
            logger.warning(
                "%s routes every %s seconds need %s to %s searches in 30 days. SerpAPI's free plan "
                "has %s a month. Set MONTHLY_SEARCH_BUDGET to stay within a limit.",
                routes,
                interval,
                fewest,
                most,
                SERPAPI_FREE_SEARCHES,
            )

    def _save_routes(self, rows: list[dict[str, Any]]) -> None:
        routes = [
            (self._destination_code(row), redact(row.get("city") or ""), self._stored_lowest_price(row))
            for row in rows
            if self._usable(row)
        ]
        self._with_history(lambda history: history.save_routes(self.origin_airport, routes))

    @classmethod
    def _usable(cls, row: dict[str, Any]) -> bool:
        priced = cls._is_blank_price(row) or cls._stored_lowest_price(row) is not None
        return bool(row.get("id") and cls._destination_code(row) and priced)

    # One route

    def _check_safely(self, destination: dict[str, Any], customer_emails: list[str]) -> RouteResult:
        try:
            return self._check_destination(destination, customer_emails)
        except Exception as exc:
            code = self._destination_code(destination)
            logger.exception("Route %s failed. Continuing with the next one.", code)
            return RouteResult(code, "failed", redact(exc))

    def _check_destination(
        self, destination: dict[str, Any], customer_emails: list[str]
    ) -> RouteResult:
        row_id = destination.get("id")
        destination_code = self._destination_code(destination)
        if not self._usable(destination):
            # Not the whole row: other columns may hold anything, such as contact details.
            logger.warning(
                "Skipping incomplete destination row %s (%s).", row_id, destination_code or "no airport code"
            )
            return RouteResult(destination_code, "skipped", "The sheet row is incomplete or invalid.")

        sheet_lowest = self._stored_lowest_price(destination)  # None on a new row
        stored_lowest = self._finish_earlier_update(row_id, destination_code, sheet_lowest)
        flight_response = self.flight_search.check_flights(
            origin=self.origin_airport,
            destination=destination_code,
            from_date=self.from_date,
            return_date=self.return_date,
            is_direct=True,
        )
        flight = find_cheapest_flight(flight_response)
        result = RouteResult(destination_code, "no_change", flight=flight, stored_lowest=stored_lowest)

        if flight is None:
            logger.info("No usable fare found for %s.", destination_code)
            result.status = "no_fares"
            return result

        series_id, result.verdict = self._remember_fare(destination_code, flight, flight_response)

        result.target = self._target_price(destination)
        is_new_low = should_alert(NEW_LOW, flight.price, Past(lowest=stored_lowest))
        hits_target = self._hits_target(row_id, destination_code, flight.price, result.target)
        if is_new_low:
            before = format_money(stored_lowest, flight.currency)
            result.reasons.append(f"New low. The lowest before was {before}.")
        if hits_target:
            result.reasons.append(f"Reached the target of {format_money(result.target, flight.currency)}.")

        if result.reasons:
            logger.info("Alert for %s at %s: %s", destination_code, flight.price, " ".join(result.reasons))
            # Send first. If nobody could be told, nothing is saved, so the next
            # cycle finds the same fare again and retries.
            delivery = self._send_price_alerts(self._with_notes(flight, result), customer_emails)
            if delivery.attempted and not delivery.delivered:
                logger.error(
                    "Every alert for %s failed. The sheet was not changed, so the next check retries.",
                    destination_code,
                )
                result.status = "alert_failed"
                result.detail = "Every configured alert channel failed."
                return result

            if delivery.delivered:
                result.status = "alerted"
                if series_id is not None:
                    # Saved before the sheet, so a failed sheet update cannot cause a repeat.
                    self._with_history(
                        lambda history: history.add_alert(
                            series_id,
                            row_id,
                            " and ".join(["New low"] * is_new_low + ["Target reached"] * hits_target),
                            flight.price,
                            sheet_lowest,
                            at=int(self._now()),
                            sheet_updated=not is_new_low,
                        )
                    )
            else:
                result.status = "recorded"
                logger.warning(
                    "Nothing was sent for %s: no alert channel is configured.", destination_code
                )
        else:
            logger.info(
                "No cheaper flight found for %s. Stored price: %s.", destination_code, stored_lowest
            )

        if result.target is not None:
            self._with_history(
                lambda history: history.save_target_check(
                    row_id, self.origin_airport, destination_code, result.target, flight.price
                )
            )

        if is_new_low:
            self.data_manager.update_lowest_price(row_id, flight.price)
            self._with_history(lambda history: history.mark_sheet_updated(row_id, sheet_lowest))
        elif stored_lowest is None:
            self.data_manager.update_lowest_price(row_id, flight.price)
            logger.info(
                "Stored %s as the starting price for %s. Later checks alert below it.",
                flight.price,
                destination_code,
            )
            if not result.reasons:
                result.status = "baseline"
        return result

    def _hits_target(
        self, row_id: int | str, destination: str, price: float, target: float | None
    ) -> bool:
        """Apply the optional `targetPrice` column."""
        if target is None:
            return False

        def check(history: FareHistory) -> bool:
            previous = history.last_target_check(row_id, self.origin_airport, destination, target)
            return should_alert(Rule("target", target), price, Past(previous=previous))

        # Without history there is no way to tell a crossing from a repeat, and
        # a repeat every cycle would be worse than no target alert.
        return bool(self._with_history(check))

    def _finish_earlier_update(
        self, row_id: int | str, destination: str, sheet_lowest: float | None
    ) -> float | None:
        """Return the price to beat, repairing the sheet if an update was missed.

        If an alert went out but the sheet update after it failed, the sheet still
        shows the old price. Comparing with that would send the same alert again.
        """
        if sheet_lowest is None:
            return None
        announced = self._with_history(
            lambda history: history.unsaved_low(
                self.origin_airport, destination, row_id, sheet_lowest
            )
        )
        if announced is None:
            return sheet_lowest

        try:
            self.data_manager.update_lowest_price(row_id, announced)
        except Exception:
            logger.exception("The sheet still cannot be updated for %s.", destination)
        else:
            self._with_history(lambda history: history.mark_sheet_updated(row_id, sheet_lowest))
        return announced

    def _remember_fare(
        self, destination: str, flight: FlightData, response: dict[str, Any]
    ) -> tuple[int | None, Verdict | None]:
        metadata = response.get("search_metadata") or {}
        insights = parse_price_insights(response)

        def save(history: FareHistory) -> tuple[int, Verdict | None]:
            series_id = history.series_id(
                self.origin_airport,
                destination,
                self.from_date,
                self.return_date,
                flight.currency,
                "nonstop" if metadata.get("direct_only") else "any",
            )
            # A cached reply is the same look-up again, not a new data point.
            if not metadata.get("from_cache"):
                history.add_observation(
                    series_id, flight.price, flight.stops, insights, at=int(self._now())
                )
            return series_id, history.verdict(series_id)

        return self._with_history(save) or (None, None)

    @staticmethod
    def _with_notes(flight: FlightData, result: RouteResult) -> FlightData:
        notes = [f"Why: {' '.join(result.reasons)}"]
        if result.verdict:
            notes.append(f"Fare check: {result.verdict.label}. {result.verdict.reason}")
        return replace(flight, notes=tuple(notes))

    @staticmethod
    def _open_history() -> FareHistory | None:
        try:
            return FareHistory()
        except HistoryError as exc:
            logger.warning("%s Checks and alerts continue without history.", exc)
            return None

    def _with_history(self, action: Callable[[FareHistory], Any]) -> Any:
        """Use the history file. A problem with it must never stop a price check."""
        if self.history is None:
            return None
        try:
            return action(self.history)
        except sqlite3.Error:
            logger.exception("The fare history could not be used. Checks and alerts continue.")
            return None

    def _send_price_alerts(self, flight: FlightData, customer_emails: list[str]) -> Delivery:
        notifier = self.notification_manager
        delivery = Delivery()

        if notifier.email_configured:
            for email in customer_emails:
                self._deliver(delivery, "Email", notifier.send_email, flight, email)
        if notifier.whatsapp_configured:
            self._deliver(delivery, "WhatsApp", notifier.send_whatsapp, flight)
        if notifier.sms_configured:
            self._deliver(delivery, "SMS", notifier.send_sms, flight)
        return delivery

    @staticmethod
    def _deliver(delivery: Delivery, channel: str, send: Callable[..., Any], *args: Any) -> None:
        delivery.attempted += 1
        try:
            send(*args)
        except Exception:
            # Whatever went wrong here must not stop the other channels.
            logger.exception("%s alert failed.", channel)
        else:
            delivery.delivered += 1

    @staticmethod
    def _destination_code(destination: dict[str, Any]) -> str:
        value = destination.get("iataCode") or destination.get("iata_code")
        code = str(value).strip().upper() if value else ""
        return "" if "@" in code else code  # an email in the wrong column is not a route

    @staticmethod
    def _raw_lowest_price(destination: dict[str, Any]) -> Any:
        value = destination.get("lowestPrice")
        return destination.get("lowest_price") if value is None or value == "" else value

    @classmethod
    def _is_blank_price(cls, destination: dict[str, Any]) -> bool:
        value = cls._raw_lowest_price(destination)
        return value is None or not str(value).strip()

    @classmethod
    def _stored_lowest_price(cls, destination: dict[str, Any]) -> float | None:
        return _positive(cls._raw_lowest_price(destination))

    @classmethod
    def _target_price(cls, destination: dict[str, Any]) -> float | None:
        raw = destination.get("targetPrice")
        target = _positive(raw)
        if target is None and str(raw or "").strip():
            logger.warning(
                "Ignoring the targetPrice of %s, which is not a price.", cls._destination_code(destination)
            )
        return target

    def _travel_date(self, fixed_name: str, days_name: str, default_days: int) -> date:
        fixed = os.getenv(fixed_name, "").strip()
        if fixed:
            try:
                return date.fromisoformat(fixed)
            except ValueError:
                raise ConfigError(f"{fixed_name} must look like 2027-01-31, not {fixed!r}.") from None
        return self._today() + timedelta(days=read_int_setting(days_name, default_days))


def _positive(value: Any) -> float | None:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def read_budget() -> int | None:
    """Read MONTHLY_SEARCH_BUDGET. Unset means no limit."""
    if not os.getenv("MONTHLY_SEARCH_BUDGET", "").strip():
        return None
    budget = read_int_setting("MONTHLY_SEARCH_BUDGET", 0)
    if budget < 2:
        raise ConfigError("MONTHLY_SEARCH_BUDGET must be at least 2, because one route can need 2 searches.")
    return budget


def read_usage(history: FareHistory, monthly: int, now: int) -> Budget:
    """Combine a budget with the searches already counted."""
    return Budget(
        monthly=monthly,
        used_window=history.searches_since(now - WINDOW_DAYS * DAY),
        used_today=history.searches_since(now - DAY),
    )


def plan_routes(
    history: FareHistory | None,
    routes: list[tuple[str, str, float | None]],
    depart: date,
    today: date,
    now: int,
) -> list[PlannedCheck]:
    """Rank (origin, destination, recorded low) routes using what the history knows."""
    candidates = [
        Candidate(
            destination,
            last_checked=history.last_search(origin, destination) if history else None,
            last_price=history.last_price(origin, destination) if history else None,
            recorded_low=low,
        )
        for origin, destination, low in routes
    ]
    return list(plan(candidates, depart, today, now))
