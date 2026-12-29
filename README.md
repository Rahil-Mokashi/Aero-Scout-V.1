# Aero Scout

[![CI](https://github.com/Rahil-Mokashi/Aero-Scout-V.1/actions/workflows/ci.yml/badge.svg)](https://github.com/Rahil-Mokashi/Aero-Scout-V.1/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Aero Scout watches flight prices for the destinations in your Google Sheet. When a cheaper fare appears, it sends a WhatsApp, SMS or email alert that says why. It runs on your own computer and keeps its fare history in one local file.

![Departures board with six demo routes, their fares and a low, typical or high verdict](docs/dashboard-board.png)

*Demo data. Every fare in these screenshots is made up.*

## Try it in a minute, without any keys

macOS or Linux:

```bash
git clone https://github.com/Rahil-Mokashi/Aero-Scout-V.1.git
cd Aero-Scout-V.1
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r AeroScout/requirements-dashboard.txt
python -m AeroScout.dashboard --demo
```

Windows:

```bat
git clone https://github.com/Rahil-Mokashi/Aero-Scout-V.1.git
cd Aero-Scout-V.1
py -m venv .venv
.venv\Scripts\activate
python -m pip install -r AeroScout\requirements-dashboard.txt
python -m AeroScout.dashboard --demo
```

Then open http://127.0.0.1:8765. For the command line alone, install the smaller `AeroScout/requirements.txt` and run `python AeroScout/main.py --demo --once`.

## What it does

- **Checks fares** through SerpAPI Google Flights, nonstop first, then with stops.
- **Alerts on a new low**, or when a fare reaches an optional target price. If every channel fails, it tries again at the next check.
- **Explains the fare.** Low, typical or high, always with the reason and the number of checks behind it.
- **Replays a rule before you rely on it.** Alert Replay shows when a target, a new low or a percentage drop would have alerted you on the fares stored so far.
- **Stays inside a search budget** if you set one, by checking the routes that need it most.
- **Works in scripts.** `--json` prints stable output with clear exit codes: see [docs/cli.md](docs/cli.md).

![Trip page with a boarding pass, a fare chart and Alert Replay](docs/dashboard-trip.png)

## Use it with your own routes

You need a SerpAPI key and a Google Sheet shared through Sheety. Alert channels are optional. [AeroScout/README.md](AeroScout/README.md) covers settings, how it works, and tests. [AeroScout/GOOGLE_FORM_SETUP.md](AeroScout/GOOGLE_FORM_SETUP.md) covers the sheet.

## Limits

- Fares come from a third party and can be late, incomplete or different at booking.
- Verdicts and Alert Replay describe past fares. They do not predict future ones.
- The tests use stand-ins for SerpAPI, Sheety, Twilio and email. The upgrade that added the dashboard was not run against the live services.
- The search count is kept locally. Your SerpAPI account has the official one.
