"""Start the dashboard: python -m AeroScout.dashboard [--demo]"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m AeroScout.dashboard",
        description="Show stored fares in a browser. It only reads: it never searches, sends or edits.",
    )
    parser.add_argument("--demo", action="store_true", help="show made-up fares; needs no keys or history")
    parser.add_argument("--port", type=int, default=8765, help="local port (default: 8765)")
    args = parser.parse_args(argv)

    try:
        import uvicorn

        from .app import create_demo_dashboard, create_live_dashboard
    except ModuleNotFoundError as exc:
        print(
            f"The dashboard needs the {exc.name!r} package. Install it with:\n"
            "  python -m pip install -r AeroScout/requirements-dashboard.txt",
            file=sys.stderr,
        )
        return 2

    try:
        dashboard = create_demo_dashboard() if args.demo else create_live_dashboard()
    except ValueError as exc:
        print(f"Configuration problem: {exc}", file=sys.stderr)
        return 2

    print(f"Aero Scout dashboard: http://127.0.0.1:{args.port}  (Ctrl+C stops it)", flush=True)
    # Loopback only. There is deliberately no option to open it to the network.
    uvicorn.run(dashboard, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
