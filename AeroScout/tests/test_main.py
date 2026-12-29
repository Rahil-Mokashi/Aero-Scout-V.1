import runpy
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from AeroScout import app as app_module
from AeroScout import main as main_module
from AeroScout.main import AeroScoutApp
from AeroScout.config import ConfigError
from fakes import SEARCH_DOWN, FakeNotifier, FakeSearch, FakeSheet


REPO = Path(__file__).resolve().parents[2]


class Stop(BaseException):
    """End the endless loop from inside a test."""


@pytest.fixture(autouse=True)
def origin(monkeypatch):
    monkeypatch.setenv("ORIGIN_AIRPORT", "bom")


def row(row_id, code, lowest):
    return {"id": row_id, "iataCode": code, "lowestPrice": lowest}


def build(rows, prices, notifier=None, **kwargs):
    sheet = FakeSheet(rows)
    notifier = notifier or FakeNotifier()
    sheet.log = notifier.log
    app = AeroScoutApp(sheet, FakeSearch(prices), notifier, **kwargs)
    return app, sheet, notifier


def test_cheaper_fare_is_sent_then_saved():
    app, sheet, notifier = build([row(1, "DXB", 300)], {"DXB": 250})
    report = app.run_once()

    assert [r.status for r in report.routes] == ["alerted"]
    assert notifier.log == ["send", "update"]
    assert sheet.updates == [(1, 250.0)]
    assert notifier.sent[0][2] == "person@example.com"


def test_equal_or_higher_fare_does_nothing():
    app, sheet, notifier = build([row(1, "DXB", 300), row(2, "SIN", 200)], {"DXB": 300, "SIN": 210})
    assert [r.status for r in app.run_once().routes] == ["no_change", "no_change"]
    assert not sheet.updates and not notifier.sent


def test_one_failed_route_does_not_stop_the_others():
    app, sheet, _ = build(
        [row(1, "DXB", 300), row(2, "SIN", 300)], {"DXB": SEARCH_DOWN, "SIN": 200}
    )
    report = app.run_once()
    assert [r.status for r in report.routes] == ["failed", "alerted"]
    assert sheet.updates == [(2, 200.0)]


def test_low_is_not_saved_when_every_channel_fails_and_is_retried():
    notifier = FakeNotifier(email=True, whatsapp=True, failing={"email", "whatsapp"})
    app, sheet, _ = build([row(1, "DXB", 300)], {"DXB": 250}, notifier)

    assert app.run_once().routes[0].status == "alert_failed"
    assert not sheet.updates

    notifier.failing.clear()
    assert app.run_once().routes[0].status == "alerted"
    assert sheet.updates == [(1, 250.0)]


def test_one_working_channel_is_enough():
    notifier = FakeNotifier(email=True, whatsapp=True, sms=True, failing={"email", "sms"})
    app, sheet, _ = build([row(1, "DXB", 300)], {"DXB": 250}, notifier)
    assert app.run_once().routes[0].status == "alerted"
    assert [channel for channel, *_ in notifier.sent] == ["whatsapp"]
    assert sheet.updates == [(1, 250.0)]


def test_low_is_saved_when_no_channel_is_configured():
    app, sheet, notifier = build([row(1, "DXB", 300)], {"DXB": 250}, FakeNotifier(email=False))
    assert app.run_once().routes[0].status == "recorded"
    assert sheet.updates == [(1, 250.0)]
    assert not notifier.sent


@pytest.mark.parametrize("blank", [None, "", "  "])
def test_blank_price_becomes_a_baseline_without_an_alert(blank):
    app, sheet, notifier = build([row(1, "DXB", blank)], {"DXB": 250})
    assert app.run_once().routes[0].status == "baseline"
    assert sheet.updates == [(1, 250.0)]
    assert not notifier.sent
    assert app.run_once().routes[0].status == "no_change"


@pytest.mark.parametrize("bad", ["cheap", "nan", 0, -5])
def test_invalid_price_text_is_still_skipped(bad):
    app, sheet, _ = build([row(1, "DXB", bad)], {"DXB": 250})
    assert app.run_once().routes[0].status == "skipped"
    assert not sheet.updates


def test_rolling_dates_move_with_the_calendar():
    today = [date(2030, 1, 1)]
    app, _, _ = build([row(1, "DXB", 300)], {"DXB": 400}, today=lambda: today[0])
    app.run_once()
    today[0] = date(2030, 1, 20)
    app.run_once()
    assert app.flight_search.calls == [
        ("DXB", "2030-01-02", "2030-01-09"),
        ("DXB", "2030-01-21", "2030-01-28"),
    ]


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"FROM_DATE": "2029-12-31", "RETURN_DATE": "2030-02-01"}, "in the past"),
        ({"FROM_DATE": "2030-03-01", "RETURN_DATE": "2030-02-01"}, "before the departure"),
        ({"FROM_DATE": "01/03/2030"}, "must look like"),
        ({"FROM_DAYS_AHEAD": "soon"}, "whole number"),
    ],
)
def test_dates_that_cannot_work_are_refused(monkeypatch, settings, message):
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=message):
        build([], {}, today=lambda: date(2030, 1, 1))


def test_loop_survives_a_sheet_outage(monkeypatch):
    app, sheet, _ = build([row(1, "DXB", 300)], {"DXB": 250})
    sheet.fail_reads = 1
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise Stop

    monkeypatch.setattr(app_module.time, "sleep", sleep)
    with pytest.raises(Stop):
        app.run_forever(interval_seconds=60)
    assert sleeps == [60, 60]
    assert sheet.updates == [(1, 250.0)]


@pytest.mark.parametrize(("price", "code"), [(250, 0), (SEARCH_DOWN, 1)])
def test_run_once_exit_code(monkeypatch, price, code):
    app, _, _ = build([row(1, "DXB", 300)], {"DXB": price})
    monkeypatch.setenv("RUN_ONCE", "true")
    monkeypatch.setattr(main_module, "AeroScoutApp", lambda: app)
    assert main_module.main([]) == code


def test_missing_settings_give_exit_code_2_without_a_traceback(tmp_path):
    env = {"PATH": "", "LOG_FILE": str(tmp_path / "x.log"), "SHEETY_BASE_URL": "", "RUN_ONCE": "true"}
    for command in ([str(REPO / "AeroScout" / "main.py")], ["-m", "AeroScout.main"]):
        done = subprocess.run(
            [sys.executable, *command], cwd=REPO, env=env, capture_output=True, text=True, timeout=60
        )
        assert done.returncode == 2
        assert "SHEETY_BASE_URL is required" in done.stderr
        assert "Traceback" not in done.stderr


def test_missing_dependency_is_reported_by_its_own_name(monkeypatch):
    for name in [n for n in sys.modules if n.split(".")[0] in {"AeroScout", "twilio"}]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "twilio", None)
    monkeypatch.setattr(sys, "path", [str(REPO / "AeroScout"), *sys.path])
    with pytest.raises(ImportError, match="twilio"):
        runpy.run_path(str(REPO / "AeroScout" / "main.py"), run_name="not_main")


def test_contact_details_in_the_wrong_sheet_column_are_not_kept(monkeypatch):
    lines = []
    monkeypatch.setattr(
        app_module.logger, "warning", lambda text, *args: lines.append(text % args)
    )
    rows = [
        {**row(1, "DXB", 300), "city": "someone@example.com"},
        row(2, "someone@example.com", 300),
        {"id": 3, "phone": 7000000001},
    ]
    app, _, _ = build(rows, {"DXB": 400})
    report = app.run_once()

    assert [r.status for r in report.routes] == ["no_change", "skipped", "skipped"]
    assert "someone@" not in "\n".join(app.history._db.iterdump()).lower()
    assert "someone@" not in str(report).lower()
    assert "7000000001" not in "\n".join(lines)
