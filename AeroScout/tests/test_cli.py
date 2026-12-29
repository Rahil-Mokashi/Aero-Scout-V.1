import json

import pytest

from AeroScout import app as app_module
from AeroScout import main as main_module
from AeroScout.demo import DEMO_ROUTES, build_demo_history, demo_fares
from AeroScout.history import FareHistory
from AeroScout.main import main


def run_json(capsys, *argv):
    code = main([*argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_demo_needs_no_settings_and_no_network(capsys, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("Demo mode built a real client.")

    for name in ("DataManager", "FlightSearch", "NotificationManager"):
        monkeypatch.setattr(app_module, name, refuse)
    # Keys being present must make no difference.
    monkeypatch.setenv("SERPAPI_API_KEY", "real-looking-key")
    monkeypatch.setenv("SHEETY_BASE_URL", "https://api.sheety.co/someone/flights")
    monkeypatch.setenv("RESEND_API_KEY", "real-looking-key")

    code, reply = run_json(capsys, "--demo", "--once")
    assert code == 0 == reply["exit_code"]
    assert reply["demo"] is True
    assert reply["schema_version"] == "1.0"
    labels = {route["destination"]: route["verdict"]["label"] for route in reply["routes"]}
    assert labels == {
        "DXB": "Low",
        "SIN": "High",
        "DEL": "Typical",
        "LHR": "Typical",
        "BKK": "Low",
        "NRT": "Not enough data",
    }


def test_demo_leaves_no_history_file(tmp_path, capsys):
    main(["--demo", "--once"])
    assert "Demo data" in capsys.readouterr().out
    assert not list(tmp_path.glob("*.sqlite"))


def test_demo_fares_are_the_same_every_time():
    assert [demo_fares(route) for route in DEMO_ROUTES] == [demo_fares(route) for route in DEMO_ROUTES]


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--help"])
    assert stop.value.code == 0
    assert "--demo" in capsys.readouterr().out


def test_history_keeps_two_trips_apart(capsys):
    code, reply = run_json(capsys, "history", "bom/del", "--demo")
    assert code == 0
    assert len(reply["trips"]) == 2
    assert len({trip["depart_date"] for trip in reply["trips"]}) == 2

    later = max(trip["depart_date"] for trip in reply["trips"])
    _, only = run_json(capsys, "history", "BOM-DEL", "--demo", "--depart", later)
    assert [trip["depart_date"] for trip in only["trips"]] == [later]


def test_history_labels_where_each_point_came_from(capsys):
    _, reply = run_json(capsys, "history", "BOM-DXB", "--demo")
    assert {point["source"] for point in reply["trips"][0]["points"]} == {"google", "observed"}


def test_history_reads_the_real_file(capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("HISTORY_DB", str(tmp_path / "mine.sqlite"))
    history = FareHistory()
    history.add_observation(
        history.series_id("BOM", "GOI", "2030-01-01", "2030-01-08", "INR", "nonstop"), 4200, 0
    )
    assert main(["history", "BOM-GOI"]) == 0
    text = capsys.readouterr().out
    assert "INR 4,200.00" in text and "Not enough data" in text and "Demo" not in text


def test_missing_history_is_exit_code_1(capsys, tmp_path):
    code, reply = run_json(capsys, "history", "BOM-DXB")
    assert code == 1 and "no fare history" in reply["error"]
    assert not list(tmp_path.glob("*.sqlite"))
    code, reply = run_json(capsys, "history", "BOM-XXX", "--demo")
    assert code == 1 and "No fares are stored" in reply["error"]


def test_json_loop_is_refused(capsys):
    code, reply = run_json(capsys)
    assert code == 2 and "--once" in reply["error"]


@pytest.mark.parametrize("argv", [["history", "nonsense"], ["history", "A-B", "--depart", "soon"], ["--nope"]])
def test_bad_options_exit_2(argv):
    with pytest.raises(SystemExit) as stop:
        main(argv)
    assert stop.value.code == 2


def test_no_options_still_loops(monkeypatch):
    started = []

    class App:
        def run_forever(self, interval_seconds):
            started.append(interval_seconds)
            raise KeyboardInterrupt

    monkeypatch.setattr(main_module, "AeroScoutApp", App)
    monkeypatch.setenv("CHECK_INTERVAL_SECONDS", "120")
    assert main([]) == 0
    assert started == [120]


def test_demo_history_has_a_drop_a_rise_and_a_short_series():
    from datetime import date

    history = build_demo_history(date(2030, 1, 1), now=1_893_456_000)
    counts = {
        route.code: len(history.observations(history.route_series("BOM", route.code)[0].id))
        for route in DEMO_ROUTES
    }
    assert counts["DXB"] == 45 and counts["NRT"] == 3
