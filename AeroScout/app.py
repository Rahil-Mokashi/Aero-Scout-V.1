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
from .flight_data import FlightData, find_cheapest_flight
from .flight_search import FlightSearch
from .history import FareHistory, HistoryError
from .insights import Verdict, parse_price_insights
from .logger import setup_logger
from .notification_manager import NotificationManager
from .redact import redact


DEFAULT_CHECK_INTERVAL_SECONDS = 60 * 60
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

        report = CycleReport()
        for destination in destinations:
            report.routes.append(self._check_safely(destination, customer_emails))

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
        while True:
            try:
                self.run_once()
            except ConfigError:
                raise  # Waiting will not repair a bad setting.
            except Exception:
                logger.exception("This price check failed. Trying again in %s seconds.", interval_seconds)
            time.sleep(interval_seconds)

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
        is_new_row = self._is_blank_price(destination)
        sheet_lowest = None if is_new_row else self._stored_lowest_price(destination)

        if not row_id or not destination_code or (sheet_lowest is None and not is_new_row):
            logger.warning("Skipping incomplete destination row: %s", destination)
            return RouteResult(destination_code, "skipped", "The sheet row is incomplete or invalid.")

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

        if stored_lowest is None:
            self.data_manager.update_lowest_price(row_id, flight.price)
            logger.info(
                "Stored %s as the starting price for %s. Later checks alert below it.",
                flight.price,
                destination_code,
            )
            result.status = "baseline"
            return result

        if flight.price >= stored_lowest:
            logger.info(
                "No cheaper flight found for %s. Stored price: %s.", destination_code, stored_lowest
            )
            return result

        logger.info(
            "New low price found for %s: %s down from %s.",
            destination_code,
            flight.price,
            stored_lowest,
        )

        # Send first. If nobody could be told, the old price stays in the sheet
        # and the next cycle finds the same low again and retries.
        delivery = self._send_price_alerts(self._with_notes(flight, result.verdict), customer_emails)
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
            # Saved before the sheet, so a failed sheet update cannot cause a repeat.
            self._with_history(
                lambda history: history.add_alert(
                    series_id, row_id, "New low", flight.price, sheet_lowest, at=int(self._now())
                )
                if series_id is not None
                else None
            )
        else:
            logger.warning(
                "New low for %s was saved, but nothing was sent: no alert channel is configured.",
                destination_code,
            )
            result.status = "recorded"

        self.data_manager.update_lowest_price(row_id, flight.price)
        self._with_history(lambda history: history.mark_sheet_updated(row_id, sheet_lowest))
        return result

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
    def _with_notes(flight: FlightData, verdict: Verdict | None) -> FlightData:
        if verdict is None:
            return flight
        return replace(flight, notes=(f"Fare check: {verdict.label}. {verdict.reason}",))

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
        return str(value).strip().upper() if value else ""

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
        try:
            price = float(cls._raw_lowest_price(destination))
        except (TypeError, ValueError):
            return None
        return price if math.isfinite(price) and price > 0 else None

    def _travel_date(self, fixed_name: str, days_name: str, default_days: int) -> date:
        fixed = os.getenv(fixed_name, "").strip()
        if fixed:
            try:
                return date.fromisoformat(fixed)
            except ValueError:
                raise ConfigError(f"{fixed_name} must look like 2027-01-31, not {fixed!r}.") from None
        return self._today() + timedelta(days=read_int_setting(days_name, default_days))
