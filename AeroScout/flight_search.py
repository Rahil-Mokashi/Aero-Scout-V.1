"""Flight search service integration for Aero Scout."""

from __future__ import annotations

import os
from typing import Any, Protocol

import requests
import requests_cache

from .config import load_environment
from .logger import setup_logger
from .redact import redact, register_secret


logger = setup_logger(__name__)


class FlightSearchError(RuntimeError):
    """Raised when flight search configuration or API communication fails."""


class SearchCounter(Protocol):
    """Told about every search, so the monthly budget can be kept."""

    def begin(self, origin: str, destination: str) -> Any: ...

    def cancel(self, token: Any) -> None: ...


class FlightSearch:
    """Search for flights through SerpAPI Google Flights."""

    SEARCH_URL = "https://serpapi.com/search.json"

    def __init__(
        self,
        api_key: str | None = None,
        session: requests.Session | None = None,
        cache_name: str = "aero_scout_flights_cache",
        cache_expire_seconds: int = 900,
        timeout: int = 30,
    ) -> None:
        load_environment()

        self.api_key = api_key or os.getenv("SERPAPI_API_KEY", "")
        if not self.api_key:
            raise FlightSearchError("SERPAPI_API_KEY is required.")
        register_secret(self.api_key)

        self.timeout = timeout
        self.counter: SearchCounter | None = None
        self.session = session or requests_cache.CachedSession(
            cache_name=cache_name,
            expire_after=cache_expire_seconds,
            # The key is already left out of cached URLs. Keep it out of cached replies too.
            filter_fn=lambda response: self.api_key not in response.text,
        )

    def check_flights(
        self,
        origin: str,
        destination: str,
        from_date: str,
        return_date: str,
        is_direct: bool = True,
    ) -> dict[str, Any]:
        """Search for flights, retrying with stopovers if direct flights are empty.

        Args:
            origin: Origin airport code, such as "LON".
            destination: Destination airport code, such as "PAR".
            from_date: Outbound date in YYYY-MM-DD format.
            return_date: Return date in YYYY-MM-DD format.
            is_direct: Whether to search direct flights first.
        """
        direct_result = self._search(
            origin=origin,
            destination=destination,
            from_date=from_date,
            return_date=return_date,
            direct_only=is_direct,
        )

        if not is_direct or self._has_flights(direct_result):
            return direct_result

        return self._search(
            origin=origin,
            destination=destination,
            from_date=from_date,
            return_date=return_date,
            direct_only=False,
        )

    def _search(
        self,
        origin: str,
        destination: str,
        from_date: str,
        return_date: str,
        direct_only: bool,
    ) -> dict[str, Any]:
        params = {
            "engine": "google_flights",
            "api_key": self.api_key,
            "departure_id": origin,
            "arrival_id": destination,
            "outbound_date": from_date,
            "return_date": return_date,
            "currency": "USD",
            "hl": "en",
            "type": "1",
        }

        if direct_only:
            # SerpAPI: 1 means nonstop only. Leaving `stops` out means any number.
            params["stops"] = "1"

        # Counted before the request: a search that fails may still be billed.
        token = self.counter.begin(origin, destination) if self.counter else None
        try:
            response = self.session.get(self.SEARCH_URL, params=params, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            logger.exception("SerpAPI request failed for %s to %s.", origin, destination)
            raise FlightSearchError(
                f"SerpAPI flight search failed for {origin} to {destination}: {redact(exc)}"
            ) from None  # the cause holds the request URL, which contains the key

        from_cache = bool(getattr(response, "from_cache", False))
        if self.counter and from_cache:
            self.counter.cancel(token)

        try:
            data = response.json()
        except ValueError as exc:
            logger.exception("SerpAPI returned invalid JSON for %s to %s.", origin, destination)
            raise FlightSearchError("SerpAPI returned invalid JSON.") from exc

        if not isinstance(data, dict):
            logger.error("SerpAPI returned unexpected response type: %s", type(data).__name__)
            raise FlightSearchError("SerpAPI returned an unexpected response.")

        if "error" in data and not self._is_empty_result(data):
            logger.error("SerpAPI error for %s to %s: %s", origin, destination, data["error"])
            raise FlightSearchError(f"SerpAPI error: {redact(data['error'])}")

        data["search_metadata"] = {
            **data.get("search_metadata", {}),
            "direct_only": direct_only,
            "from_cache": from_cache,
            "origin": origin,
            "destination": destination,
            "from_date": from_date,
            "return_date": return_date,
        }
        logger.info(
            "Fetched %s flight results for %s to %s.",
            "direct" if direct_only else "stopover",
            origin,
            destination,
        )
        return data

    @staticmethod
    def _is_empty_result(data: dict[str, Any]) -> bool:
        """Tell "nothing found" from a real failure.

        SerpAPI reports both in `error`. A search that merely found nothing has
        the status "Success", and must not block the search with stops.
        """
        metadata = data.get("search_metadata")
        status = metadata.get("status") if isinstance(metadata, dict) else None
        return status == "Success" or "returned any results" in str(data["error"])

    @staticmethod
    def _has_flights(data: dict[str, Any]) -> bool:
        best_flights = data.get("best_flights") or []
        other_flights = data.get("other_flights") or []
        return bool(best_flights or other_flights)
