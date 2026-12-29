"""Application entry point and scheduler for Aero Scout."""

from __future__ import annotations

import math
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

if not __package__:
    # Started as `python AeroScout/main.py`: tell Python which package this file
    # belongs to. Relative imports then work the same way in both start modes,
    # and a missing third-party package is reported by its own name.
    _package_dir = Path(__file__).resolve().parent
    sys.path[0] = str(_package_dir.parent)
    __package__ = _package_dir.name

from .config import load_environment
from .data_manager import DataManager, DataManagerError
from .flight_data import FlightData, find_cheapest_flight
from .flight_search import FlightSearch, FlightSearchError
from .logger import setup_logger
from .notification_manager import NotificationManager
from .redact import redact


DEFAULT_CHECK_INTERVAL_SECONDS = 60 * 60
EXIT_OK = 0
EXIT_ROUTE_FAILED = 1
EXIT_BAD_CONFIG = 2
logger = setup_logger(__name__)


class ConfigError(ValueError):
    """Raised when a setting is missing or cannot work."""


@dataclass
class RouteResult:
    """What happened to one sheet row during a cycle."""

    destination: str
    status: str
    detail: str = ""
    flight: FlightData | None = None
    stored_lowest: float | None = None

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
        today: Callable[[], date] = date.today,
    ) -> None:
        load_environment()

        self.data_manager = data_manager or DataManager()
        self.flight_search = flight_search or FlightSearch()
        self.notification_manager = notification_manager or NotificationManager()
        self._today = today

        self.origin_airport = os.getenv("ORIGIN_AIRPORT", "").strip().upper()
        if not self.origin_airport:
            raise ConfigError("ORIGIN_AIRPORT is required.")

        self.refresh_dates()

    def refresh_dates(self) -> None:
        """Work out the travel dates for this cycle, so rolling dates keep rolling."""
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
        stored_lowest_price = None if is_new_row else self._stored_lowest_price(destination)

        if not row_id or not destination_code or (stored_lowest_price is None and not is_new_row):
            logger.warning("Skipping incomplete destination row: %s", destination)
            return RouteResult(destination_code, "skipped", "The sheet row is incomplete or invalid.")

        flight_response = self.flight_search.check_flights(
            origin=self.origin_airport,
            destination=destination_code,
            from_date=self.from_date,
            return_date=self.return_date,
            is_direct=True,
        )
        cheapest_flight = find_cheapest_flight(flight_response)
        result = RouteResult(
            destination_code, "no_change", flight=cheapest_flight, stored_lowest=stored_lowest_price
        )

        if cheapest_flight is None:
            logger.info("No usable fare found for %s.", destination_code)
            result.status = "no_fares"
            return result

        if stored_lowest_price is None:
            self.data_manager.update_lowest_price(row_id, cheapest_flight.price)
            logger.info(
                "Stored %s as the starting price for %s. Later checks alert below it.",
                cheapest_flight.price,
                destination_code,
            )
            result.status = "baseline"
            return result

        if cheapest_flight.price >= stored_lowest_price:
            logger.info(
                "No cheaper flight found for %s. Stored price: %s.",
                destination_code,
                stored_lowest_price,
            )
            return result

        logger.info(
            "New low price found for %s: %s down from %s.",
            destination_code,
            cheapest_flight.price,
            stored_lowest_price,
        )

        # Send first. If nobody could be told, the old price stays in the sheet
        # and the next cycle finds the same low again and retries.
        delivery = self._send_price_alerts(cheapest_flight, customer_emails)
        if delivery.attempted and not delivery.delivered:
            logger.error(
                "Every alert for %s failed. The sheet was not changed, so the next check retries.",
                destination_code,
            )
            result.status = "alert_failed"
            result.detail = "Every configured alert channel failed."
            return result

        self.data_manager.update_lowest_price(row_id, cheapest_flight.price)
        if delivery.delivered:
            result.status = "alerted"
        else:
            logger.warning(
                "New low for %s was saved, but nothing was sent: no alert channel is configured.",
                destination_code,
            )
            result.status = "recorded"
        return result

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


def read_int_setting(name: str, default: int) -> int:
    """Read a whole-number setting, treating blank as the default."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, not {raw!r}.") from None
    if value < 0:
        raise ConfigError(f"{name} cannot be negative.")
    return value


def main() -> int:
    """Run the Aero Scout automation workflow and return the exit code."""
    load_environment()

    try:
        interval_seconds = read_int_setting("CHECK_INTERVAL_SECONDS", DEFAULT_CHECK_INTERVAL_SECONDS)
        run_once = os.getenv("RUN_ONCE", "false").strip().lower() in {"1", "true", "yes"}
        app = AeroScoutApp()
    except (ValueError, DataManagerError, FlightSearchError) as exc:
        logger.error("Configuration problem: %s", exc)
        return EXIT_BAD_CONFIG

    try:
        if run_once:
            logger.info("Running Aero Scout once.")
            return EXIT_ROUTE_FAILED if app.run_once().failed_routes else EXIT_OK

        logger.info("Running Aero Scout every %s seconds.", interval_seconds)
        app.run_forever(interval_seconds=interval_seconds)
    except ConfigError as exc:
        logger.error("Configuration problem: %s", exc)
        return EXIT_BAD_CONFIG
    except DataManagerError as exc:
        logger.error("%s", exc)
        return EXIT_ROUTE_FAILED
    except KeyboardInterrupt:
        logger.info("Stopped.")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
