"""Local fare history in SQLite.

A fare only means something for one exact trip, so every price belongs to a
"series": origin, destination, both travel dates, currency and stop filter.
Prices for different travel dates are never joined into one trend.

All times are whole seconds since 1970 (UTC).
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator

from .insights import PriceInsights, Verdict, judge


DEFAULT_HISTORY_DB = "aero_scout_history.sqlite"
SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE series (
    id           INTEGER PRIMARY KEY,
    origin       TEXT NOT NULL,
    destination  TEXT NOT NULL,
    depart_date  TEXT NOT NULL,
    return_date  TEXT NOT NULL,
    currency     TEXT NOT NULL,
    stop_filter  TEXT NOT NULL CHECK (stop_filter IN ('nonstop', 'any')),
    UNIQUE (origin, destination, depart_date, return_date, currency, stop_filter)
);

-- One row per fare this tool looked up itself.
CREATE TABLE observations (
    id           INTEGER PRIMARY KEY,
    series_id    INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
    observed_at  INTEGER NOT NULL,
    price        REAL NOT NULL CHECK (price > 0),
    stops        INTEGER NOT NULL CHECK (stops >= 0),
    typical_low  REAL,
    typical_high REAL
);
CREATE INDEX observations_by_time ON observations (series_id, observed_at);

-- Daily points Google supplied with a search result. Kept apart on purpose.
CREATE TABLE google_points (
    series_id    INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
    at           INTEGER NOT NULL,
    price        REAL NOT NULL CHECK (price > 0),
    PRIMARY KEY (series_id, at)
) WITHOUT ROWID;

-- Alerts that at least one channel accepted.
CREATE TABLE alerts (
    id            INTEGER PRIMARY KEY,
    series_id     INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
    sheet_row     TEXT NOT NULL,
    reason        TEXT NOT NULL,
    price         REAL NOT NULL CHECK (price > 0),
    sheet_lowest  REAL,
    sent_at       INTEGER NOT NULL,
    sheet_updated INTEGER NOT NULL DEFAULT 0 CHECK (sheet_updated IN (0, 1))
);
CREATE INDEX alerts_by_series ON alerts (series_id, sent_at);
CREATE INDEX alerts_waiting ON alerts (sheet_row) WHERE sheet_updated = 0;

-- Every search that was attempted, for the monthly budget.
CREATE TABLE searches (
    id           INTEGER PRIMARY KEY,
    origin       TEXT NOT NULL,
    destination  TEXT NOT NULL,
    at           INTEGER NOT NULL
);
CREATE INDEX searches_by_time ON searches (at);
CREATE INDEX searches_by_route ON searches (origin, destination, at);

-- The routes seen in the sheet at the last check, for the plan and dashboard.
CREATE TABLE routes (
    origin       TEXT NOT NULL,
    destination  TEXT NOT NULL,
    city         TEXT NOT NULL DEFAULT '',
    recorded_low REAL,
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    PRIMARY KEY (origin, destination)
) WITHOUT ROWID;

-- The last fare compared with a target price, so a target alerts on crossing.
CREATE TABLE targets (
    sheet_row    TEXT NOT NULL,
    origin       TEXT NOT NULL,
    destination  TEXT NOT NULL,
    target       REAL NOT NULL CHECK (target > 0),
    last_fare    REAL NOT NULL CHECK (last_fare > 0),
    PRIMARY KEY (sheet_row, origin, destination)
) WITHOUT ROWID;
"""


class HistoryError(RuntimeError):
    """Raised when the history file cannot be used."""


@dataclass(frozen=True)
class Series:
    """One exact trip whose fares may be compared with each other."""

    id: int
    origin: str
    destination: str
    depart_date: str
    return_date: str
    currency: str
    stop_filter: str


@dataclass(frozen=True)
class Observation:
    at: int
    price: float
    stops: int
    typical_low: float | None
    typical_high: float | None


@dataclass(frozen=True)
class SentAlert:
    at: int
    price: float
    reason: str


@dataclass(frozen=True)
class Route:
    """A route from the sheet, with what the history knows about it."""

    origin: str
    destination: str
    city: str
    recorded_low: float | None


class FareHistory:
    """Store and read fares, Google's price history, and sent alerts."""

    def __init__(self, path: str | Path | None = None, *, read_only: bool = False) -> None:
        self.path = str(path or self.configured_path())
        self._lock = threading.RLock()
        try:
            self._db = self._open(read_only)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA foreign_keys = ON")
            self._prepare(read_only)
        except sqlite3.Error as exc:
            raise HistoryError(f"The fare history file could not be opened: {exc}") from exc

    @staticmethod
    def configured_path() -> str:
        """Return the file named by HISTORY_DB, or the default in the current folder."""
        return os.getenv("HISTORY_DB", "").strip() or DEFAULT_HISTORY_DB

    def close(self) -> None:
        self._db.close()

    # Writing

    def series_id(
        self, origin: str, destination: str, depart: str, back: str, currency: str, stop_filter: str
    ) -> int:
        """Return the id of a trip, creating it on first use."""
        key = (origin, destination, depart, back, currency, stop_filter)
        with self._write() as db:
            db.execute(
                "INSERT INTO series (origin, destination, depart_date, return_date, currency, stop_filter)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                key,
            )
            row = db.execute(
                "SELECT id FROM series WHERE origin = ? AND destination = ? AND depart_date = ?"
                " AND return_date = ? AND currency = ? AND stop_filter = ?",
                key,
            ).fetchone()
        return row["id"]

    def add_observation(
        self,
        series_id: int,
        price: float,
        stops: int,
        insights: PriceInsights = PriceInsights(),
        at: int | None = None,
    ) -> None:
        """Save a fare this tool just looked up, plus whatever Google sent with it."""
        with self._write() as db:
            db.execute(
                "INSERT INTO observations (series_id, observed_at, price, stops, typical_low, typical_high)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (series_id, _now(at), price, stops, insights.typical_low, insights.typical_high),
            )
            db.executemany(
                "INSERT INTO google_points (series_id, at, price) VALUES (?, ?, ?)"
                " ON CONFLICT (series_id, at) DO UPDATE SET price = excluded.price",
                [(series_id, point_at, point) for point_at, point in insights.history],
            )

    def add_alert(
        self,
        series_id: int,
        sheet_row: int | str,
        reason: str,
        price: float,
        sheet_lowest: float | None,
        at: int | None = None,
        sheet_updated: bool = False,
    ) -> int:
        """Record a delivered alert before the sheet is touched."""
        with self._write() as db:
            cursor = db.execute(
                "INSERT INTO alerts (series_id, sheet_row, reason, price, sheet_lowest, sent_at, sheet_updated)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (series_id, str(sheet_row), reason, price, sheet_lowest, _now(at), int(sheet_updated)),
            )
        return int(cursor.lastrowid)

    def mark_sheet_updated(self, sheet_row: int | str, sheet_lowest: float) -> None:
        with self._write() as db:
            db.execute(
                "UPDATE alerts SET sheet_updated = 1 WHERE sheet_row = ? AND sheet_lowest = ?",
                (str(sheet_row), sheet_lowest),
            )

    def count_search(self, origin: str, destination: str, at: int | None = None) -> int:
        """Count a search before it is made, so a crash cannot hide one."""
        with self._write() as db:
            cursor = db.execute(
                "INSERT INTO searches (origin, destination, at) VALUES (?, ?, ?)",
                (origin, destination, _now(at)),
            )
        return int(cursor.lastrowid)

    def uncount_search(self, search_id: int) -> None:
        """Take back a search that was answered from the local cache."""
        with self._write() as db:
            db.execute("DELETE FROM searches WHERE id = ?", (search_id,))

    def save_routes(self, origin: str, routes: Iterable[tuple[str, str, float | None]]) -> None:
        """Remember the sheet's current routes as (destination, city, lowest price)."""
        with self._write() as db:
            db.execute("UPDATE routes SET active = 0")
            db.executemany(
                "INSERT INTO routes (origin, destination, city, recorded_low) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (origin, destination) DO UPDATE SET"
                " city = excluded.city, recorded_low = excluded.recorded_low, active = 1",
                [(origin, destination, city, low) for destination, city, low in routes],
            )

    def save_target_check(
        self, sheet_row: int | str, origin: str, destination: str, target: float, fare: float
    ) -> None:
        with self._write() as db:
            db.execute(
                "INSERT INTO targets (sheet_row, origin, destination, target, last_fare)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (sheet_row, origin, destination)"
                " DO UPDATE SET target = excluded.target, last_fare = excluded.last_fare",
                (str(sheet_row), origin, destination, target, fare),
            )

    # Reading

    def last_target_check(
        self, sheet_row: int | str, origin: str, destination: str, target: float
    ) -> float | None:
        """Return the last fare held against this target. A changed target starts afresh."""
        row = self._one(
            "SELECT last_fare FROM targets"
            " WHERE sheet_row = ? AND origin = ? AND destination = ? AND target = ?",
            (str(sheet_row), origin, destination, target),
        )
        return row["last_fare"] if row else None

    def searches_since(self, at: int) -> int:
        """Count searches made after a moment."""
        return self._one("SELECT COUNT(*) AS n FROM searches WHERE at > ?", (at,))["n"]

    def last_search(self, origin: str, destination: str) -> int | None:
        row = self._one(
            "SELECT MAX(at) AS at FROM searches WHERE origin = ? AND destination = ?",
            (origin, destination),
        )
        return row["at"]

    def last_price(self, origin: str, destination: str) -> float | None:
        """Return the newest fare seen on a route, whatever the travel dates."""
        row = self._one(
            "SELECT o.price FROM observations o JOIN series s ON s.id = o.series_id"
            " WHERE s.origin = ? AND s.destination = ? ORDER BY o.observed_at DESC, o.id DESC LIMIT 1",
            (origin, destination),
        )
        return row["price"] if row else None

    def routes(self) -> list[Route]:
        """Return the routes that were in the sheet at the last check."""
        rows = self._all(
            "SELECT origin, destination, city, recorded_low FROM routes WHERE active = 1"
            " ORDER BY origin, destination"
        )
        return [Route(**row) for row in rows]

    def unsaved_low(
        self, origin: str, destination: str, sheet_row: int | str, sheet_lowest: float
    ) -> float | None:
        """Return a low that people were told about but the sheet never received.

        It only counts while the sheet still shows the old number. If the owner
        has edited the price since, their number wins.
        """
        row = self._one(
            "SELECT MIN(a.price) AS price FROM alerts a JOIN series s ON s.id = a.series_id"
            " WHERE a.sheet_updated = 0 AND a.sheet_row = ? AND a.sheet_lowest = ?"
            " AND s.origin = ? AND s.destination = ?",
            (str(sheet_row), sheet_lowest, origin, destination),
        )
        return row["price"]

    def get_series(self, series_id: int) -> Series | None:
        row = self._one("SELECT * FROM series WHERE id = ?", (series_id,))
        return Series(**row) if row else None

    def route_series(self, origin: str, destination: str) -> list[Series]:
        """Return every trip stored for a route, most recently checked first."""
        rows = self._all(
            "SELECT s.* FROM series s JOIN observations o ON o.series_id = s.id"
            " WHERE s.origin = ? AND s.destination = ?"
            " GROUP BY s.id ORDER BY MAX(o.observed_at) DESC, MAX(o.id) DESC",
            (origin, destination),
        )
        return [Series(**row) for row in rows]

    def observations(self, series_id: int) -> list[Observation]:
        rows = self._all(
            "SELECT observed_at AS at, price, stops, typical_low, typical_high FROM observations"
            " WHERE series_id = ? ORDER BY observed_at, id",
            (series_id,),
        )
        return [Observation(**row) for row in rows]

    def google_points(self, series_id: int) -> list[tuple[int, float]]:
        rows = self._all(
            "SELECT at, price FROM google_points WHERE series_id = ? ORDER BY at", (series_id,)
        )
        return [(row["at"], row["price"]) for row in rows]

    def alerts(self, series_id: int) -> list[SentAlert]:
        rows = self._all(
            "SELECT sent_at AS at, price, reason FROM alerts WHERE series_id = ? ORDER BY sent_at, id",
            (series_id,),
        )
        return [SentAlert(**row) for row in rows]

    def verdict(self, series_id: int) -> Verdict | None:
        """Judge the latest fare of a trip, or None if there is no fare yet."""
        observed = self.observations(series_id)
        if not observed:
            return None
        latest = observed[-1]
        return judge(
            latest.price,
            latest.typical_low,
            latest.typical_high,
            [point.price for point in observed[:-1]],
        )

    # Internals

    def _open(self, read_only: bool) -> sqlite3.Connection:
        if read_only:
            uri = f"{Path(self.path).resolve().as_uri()}?mode=ro"
            return sqlite3.connect(uri, uri=True, timeout=10, check_same_thread=False)
        if self.path != ":memory:":
            try:
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HistoryError(f"The fare history folder could not be created: {exc}") from exc
        return sqlite3.connect(self.path, timeout=10, check_same_thread=False)

    def _prepare(self, read_only: bool) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version != 0 or read_only:
            raise HistoryError(
                f"The fare history file has format {version}, but this version reads {SCHEMA_VERSION}."
            )
        self._db.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._db:
            yield self._db

    def _one(self, sql: str, values: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute(sql, values).fetchone()

    def _all(self, sql: str, values: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, values).fetchall()


def _now(at: int | None) -> int:
    return int(time.time()) if at is None else int(at)
