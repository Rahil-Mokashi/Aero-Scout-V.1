# Aero Scout

Aero Scout is a Python automation project that monitors flight prices for predefined destinations stored in Google Sheets. It checks prices through SerpAPI Google Flights, compares new prices against the stored lowest price, notifies customers through WhatsApp, SMS, and email when a better fare appears, and then updates the sheet.

## Overview

The project is designed as a small production-style automation service:

- Google Sheets is the source of truth for tracked destinations and registered users.
- Sheety exposes the Google Sheet as a REST API.
- SerpAPI Google Flights provides flight price data.
- Twilio sends WhatsApp and SMS alerts.
- SMTP or Resend sends email alerts.
- A local SQLite file keeps the fare history, sent alerts and search count.
- An optional dashboard shows that history in a browser.
- Requests Cache reduces repeated flight API calls.
- Pytest covers every module with stand-ins for the outside services.

## Architecture

```text
Google Form -> Google Sheet users tab
Google Sheet prices tab -> Sheety API -> DataManager -> AeroScoutApp

AeroScoutApp -> planner (only with a budget) -> FlightSearch -> SerpAPI
SerpAPI reply -> FlightData parser + price insights -> FareHistory (SQLite)
Alert rules -> NotificationManager -> WhatsApp, SMS, email
            -> then DataManager updates the sheet

FareHistory -> history and replay commands, dashboard (read-only)
```

Core flow:

1. Load destinations from the `prices` tab and customer emails from the `users` tab.
2. Search nonstop flights for each destination, then any number of stops if there are none.
3. Pick the cheapest valid flight and store it in the local history.
4. If it beats `lowestPrice`, or crosses an optional `targetPrice`, send the alerts.
5. Update the sheet only after an alert went out, or if no channel is set up. If every channel fails, the sheet stays as it was and the next check tries again.
6. Repeat every hour by default. A route that fails is logged and does not stop the others.

Design choices:

- **One series per exact trip.** Fares are compared only when origin, destination, both dates, currency and stop filter match. With rolling dates, each day therefore starts a new series.
- **Plain `sqlite3`.** A few local tables do not need an ORM or a server.
- **A priority queue for the budget** (`planner.py`). Points for waiting keep growing while the others are capped, so no route is left out.
- **One rule function** (`replay.py`) for live alerts and Alert Replay, so they cannot drift apart.

## Tech Stack

- Python
- Google Sheets
- Google Forms
- Sheety API
- SerpAPI Google Flights
- Twilio WhatsApp
- Twilio SMS
- SMTP or Resend email
- SQLite
- FastAPI, HTML, CSS and JavaScript (optional dashboard)
- Requests
- Requests Cache
- python-dotenv
- Logging
- Pytest

## Installation

Clone the repository:

```bash
git clone https://github.com/Rahil-Mokashi/Aero-Scout-V.1.git
cd Aero-Scout-V.1
```

On macOS or Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r AeroScout/requirements.txt
```

On Windows:

```bat
py -m venv .venv
.venv\Scripts\activate
python -m pip install -r AeroScout\requirements.txt
```

For the dashboard, install `requirements-dashboard.txt` instead. It includes the base packages.

## Environment Setup

Create a local `.env` file from the example. On macOS or Linux:

```bash
cp AeroScout/.env.example AeroScout/.env
```

On Windows:

```bat
copy AeroScout\.env.example AeroScout\.env
```

Configure these values:

```env
SHEETY_BASE_URL=
SHEETY_USERNAME=
SHEETY_PASSWORD=
SHEETY_BEARER_TOKEN=

SERPAPI_API_KEY=

TWILIO_ACCOUNT_SID=
TWILIO_AUTH_TOKEN=
TWILIO_WHATSAPP_FROM=
TWILIO_SMS_FROM=
NOTIFICATION_PHONE_TO=

SMTP_HOST=
SMTP_PORT=587
SMTP_USERNAME=
SMTP_PASSWORD=
EMAIL_FROM=
RESEND_API_KEY=
RESEND_API_URL=https://api.resend.com/emails

ORIGIN_AIRPORT=
FROM_DATE=
RETURN_DATE=
FROM_DAYS_AHEAD=1
RETURN_DAYS_AHEAD=8
CHECK_INTERVAL_SECONDS=3600
RUN_ONCE=false
MONTHLY_SEARCH_BUDGET=
HISTORY_DB=aero_scout_history.sqlite

LOG_LEVEL=INFO
LOG_FILE=logs/aero_scout.log
LOG_MAX_BYTES=1048576
LOG_BACKUP_COUNT=3
```

Notes:

- Use either `SHEETY_BEARER_TOKEN` or `SHEETY_USERNAME` plus `SHEETY_PASSWORD`.
- `ORIGIN_AIRPORT` is required, for example `JFK`, `LHR`, or `BOM`.
- Use `FROM_DATE` and `RETURN_DATE` for fixed dates.
- If dates are empty, Aero Scout uses `FROM_DAYS_AHEAD` and `RETURN_DAYS_AHEAD`.
- A fixed date in the past, or a return before the departure, is refused.
- Set `RUN_ONCE=true` for local testing, or use the `--once` option.
- `HISTORY_DB` is relative to the folder you start from. Start the checks and the dashboard from the same folder, or give a full path.
- With `RESEND_API_KEY` set, email goes through Resend instead of SMTP.

### Search budget

SerpAPI's free plan had 250 searches a month when this was written (December 2026). Checking every hour uses more than most people expect:

| Routes, checked hourly | Searches in 30 days |
|---|---|
| 1 | 720 to 1,440 |
| 8 | 5,760 to 11,520 |

The higher number applies when no nonstop flight exists, because that route needs a second search. Identical searches within 15 minutes are answered from a local cache.

Set `MONTHLY_SEARCH_BUDGET=250` to stay within a limit:

- Aero Scout never starts a check that could pass the limit over any 31 days, and it spreads searches over the days.
- Each cycle picks routes by how long they have waited, how soon the trip is, and how close the fare is to its lowest.
- `python AeroScout/main.py --plan` shows the order and the reasons without searching.
- It is a local count from this history file. Searches made elsewhere with the same key are not in it.

With the setting empty, every route is checked in every cycle.

## Google Sheet Setup

Aero Scout expects two Google Sheet tabs:

```text
prices
users
```

The `prices` tab stores tracked destinations.

Recommended columns:

```text
city
iataCode
lowestPrice
targetPrice   (optional)
```

- Leave `lowestPrice` empty on a new row. The first check stores its fare as the starting price without an alert, and later checks alert below it.
- `targetPrice` sends one alert when the fare reaches it, and another only after the fare has gone back above it. Use the same currency as the fares, which is USD.

The `users` tab stores customer registrations from Google Forms.

Recommended form fields:

```text
First Name
Last Name
Email
```

See `GOOGLE_FORM_SETUP.md` for the detailed setup guide.

## Running

The commands below are the same on every system once the virtual environment is active.

```bash
python AeroScout/main.py                  # check on a loop, as set in .env
python AeroScout/main.py --once           # check once and print a summary
python AeroScout/main.py --plan           # show the order of the next checks, without searching
python AeroScout/main.py history BOM-DXB  # show stored fares
python AeroScout/main.py replay BOM-DXB --target 210
python -m AeroScout.dashboard             # open the stored fares in a browser
```

Add `--demo` to any of them to use made-up fares without keys, and `--json` to the `main.py` commands for output a program can read. `python -m AeroScout.main` works too. All options, JSON fields and exit codes are in [docs/cli.md](../docs/cli.md).

### Dashboard

The dashboard reads the history file and nothing else. It cannot search, send alerts or change the sheet. It answers only on `127.0.0.1`, refuses other host names, and loads nothing from the internet.

Example alert:

```text
LOW PRICE ALERT

Price: $199.99
Origin: JFK
Destination: LAX
Departure: 2026-06-01
Stops: 0

Why: New low. The lowest before was $240.00.
Fare check: Low. Below Google's typical range of 220 to 310.
```

## Folder Structure

```text
AeroScout/
  main.py                  entry point
  cli.py                   options, text and JSON output
  app.py                   the price-check cycle
  data_manager.py          Sheety
  flight_search.py         SerpAPI
  flight_data.py           reply parser
  insights.py              low, typical or high
  history.py               SQLite storage
  planner.py               search budget
  replay.py                alert rules and Alert Replay
  notification_manager.py  WhatsApp, SMS, email
  redact.py                keeps secrets out of logs
  demo.py                  made-up data
  config.py, logger.py
  dashboard/               local API and page
  tests/
```

## Testing

```bash
python -m pytest
```

There are 178 tests. Without the dashboard packages, 152 run and the dashboard file is skipped. The dashboard tests also need the `httpx2` package.

The tests block network connections and never read a real `.env`, so they do not call Google Sheets, SerpAPI, Twilio or an email server. This also means they do not prove that the live services accept every request.

## Logging

Logs are written to console and to a rotating file.

Default file:

```text
logs/aero_scout.log
```

API keys, tokens and the Sheety address are removed from log text and tracebacks. Email addresses and phone numbers are masked.

If you ran a version from before this change and shared a log file, replace your SerpAPI key: a failed search used to write it to the log.

Tracked events include:

- API failures
- Invalid API responses
- Loaded destinations and users
- Skipped sheet rows
- Price comparisons
- Price updates
- Notification success and failure

## Future Improvements

- Add a hosted deployment target such as Render, Railway, or a VPS.
- Add richer alert templates with booking links.
- Add per-user destination preferences.
- Add short retries for brief API failures. For now, a failed route waits for the next cycle.
- Add structured JSON logging for production observability.
- Add currency and locale configuration per user.
