"""Application entry point for Aero Scout."""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

if not __package__:
    # Started as `python AeroScout/main.py`: tell Python which package this file
    # belongs to. Relative imports then work the same way in both start modes,
    # and a missing third-party package is reported by its own name.
    _package_dir = Path(__file__).resolve().parent
    sys.path[0] = str(_package_dir.parent)
    __package__ = _package_dir.name

from . import cli
from .app import DEFAULT_CHECK_INTERVAL_SECONDS, AeroScoutApp
from .config import ConfigError, load_environment, read_int_setting
from .data_manager import DataManagerError
from .demo import (
    DEMO_BUDGET,
    DEMO_ORIGIN,
    DemoFlightSearch,
    DemoNotifier,
    DemoSheet,
    build_demo_history,
    demo_dates,
)
from .flight_search import FlightSearchError
from .history import FareHistory, HistoryError
from .logger import setup_logger
from .redact import redact


logger = setup_logger(__name__)


def main(argv: list[str] | None = None) -> int:
    """Run Aero Scout and return the exit code."""
    args = cli.parse_args(argv)
    load_environment()
    command = args.command or ("plan" if args.plan else "check")

    try:
        if command == "history":
            return _show_history(args)
        if command == "replay":
            return _show_replay(args)
        if command == "plan":
            return _show_plan(args)
        return _check(args)
    except (ValueError, HistoryError) as exc:
        return _fail(args, command, cli.EXIT_BAD_CONFIG, f"Configuration problem: {exc}")
    except (DataManagerError, FlightSearchError, cli.NothingFound) as exc:
        return _fail(args, command, cli.EXIT_FAILED, str(exc))
    except KeyboardInterrupt:
        logger.info("Stopped.")
        return cli.EXIT_OK


def _check(args) -> int:
    interval_seconds = read_int_setting("CHECK_INTERVAL_SECONDS", DEFAULT_CHECK_INTERVAL_SECONDS)
    once_by_setting = os.getenv("RUN_ONCE", "false").strip().lower() in {"1", "true", "yes"}
    run_once = args.once or args.demo or once_by_setting
    if args.json and not run_once:
        raise ConfigError("--json prints one result, so use it with --once.")

    app = _demo_app() if args.demo else _real_app()
    if not run_once:
        logger.info("Running Aero Scout every %s seconds.", interval_seconds)
        app.run_forever(interval_seconds=interval_seconds)

    logger.info("Running Aero Scout once.")
    report = app.run_once()
    exit_code = cli.EXIT_FAILED if report.failed_routes else cli.EXIT_OK
    payload = cli.envelope("check", args.demo, exit_code, **cli.check_payload(report, app))
    if args.json:
        cli.print_json(payload)
    elif args.once or args.demo:
        cli.print_check(payload)
    return exit_code


def _show_plan(args) -> int:
    interval_seconds = read_int_setting("CHECK_INTERVAL_SECONDS", DEFAULT_CHECK_INTERVAL_SECONDS)
    app = _demo_app(monthly_budget=DEMO_BUDGET) if args.demo else _real_app()
    payload = cli.envelope("plan", args.demo, cli.EXIT_OK, **cli.plan_payload(app, interval_seconds))
    (cli.print_json if args.json else cli.print_plan)(payload)
    return cli.EXIT_OK


def _real_app() -> AeroScoutApp:
    try:
        return AeroScoutApp()
    except (DataManagerError, FlightSearchError) as exc:
        # While starting up, these mean a missing setting.
        raise ConfigError(str(exc)) from None


def _demo_app(**options) -> AeroScoutApp:
    today = date.today()
    return AeroScoutApp(
        DemoSheet(),
        DemoFlightSearch(),
        DemoNotifier(),
        history=build_demo_history(today),
        origin_airport=DEMO_ORIGIN,
        travel_dates=demo_dates(today),
        **options,
    )


def _show_history(args) -> int:
    history = _open_history(args)
    payload = cli.history_payload(history, args.route, args.depart)
    reply = cli.envelope("history", args.demo, cli.EXIT_OK, **payload)
    (cli.print_json if args.json else cli.print_history)(reply)
    return cli.EXIT_OK


def _show_replay(args) -> int:
    history = _open_history(args)
    trip = cli.find_trips(history, args.route, args.depart)[0]  # the most recently checked
    payload = cli.envelope("replay", args.demo, cli.EXIT_OK, **cli.replay_payload(history, trip, args.rule))
    (cli.print_json if args.json else cli.print_replay)(payload)
    return cli.EXIT_OK


def _open_history(args) -> FareHistory:
    if args.demo:
        return build_demo_history(date.today())
    history_path = FareHistory.configured_path()
    if not Path(history_path).exists():
        raise cli.NothingFound(f"There is no fare history yet at {history_path}. Run a check first.")
    return FareHistory(read_only=True)


def _fail(args, command: str, exit_code: int, message: str) -> int:
    message = redact(message)
    logger.error("%s", message)
    if args.json:
        cli.print_json({**cli.envelope(command, args.demo, exit_code), "error": message})
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
