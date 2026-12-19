# Aero Scout

[![CI](https://github.com/Rahil-Mokashi/Aero-Scout-V.1/actions/workflows/ci.yml/badge.svg)](https://github.com/Rahil-Mokashi/Aero-Scout-V.1/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Python automation that watches flight prices for destinations stored in a Google Sheet and sends WhatsApp, SMS and email alerts when a cheaper fare appears. Prices come from SerpAPI Google Flights; the sheet is read and updated through Sheety.

The full documentation (architecture, environment variables, Google Sheet layout, tests) is in [`AeroScout/README.md`](AeroScout/README.md).

## Quick start

```bash
git clone https://github.com/Rahil-Mokashi/Aero-Scout-V.1.git
cd Aero-Scout-V.1
py -m venv .venv
.venv\Scripts\activate
py -m pip install -r AeroScout\requirements.txt
copy AeroScout\.env.example AeroScout\.env
```

Fill in `AeroScout\.env` (set `RUN_ONCE=true` for a first local run), then follow the run and test steps in [`AeroScout/README.md`](AeroScout/README.md).

## Screenshots

Aero Scout is a headless scheduler with no UI, so the useful evidence is its test run and the alert it sends.

**Test suite** (all 11 tests pass; CI runs the same suite on every push):

![pytest run](docs/test-run.png)

**Alert message** (produced by `NotificationManager.format_low_price_alert` with sample flight data, sent over WhatsApp, SMS and email):

```text
LOW PRICE ALERT

Price: $199.99
Origin: JFK
Destination: LAX
Departure: 2026-06-01
Stops: 0
```
