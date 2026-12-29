import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="the dashboard packages are optional")

try:
    from fastapi.testclient import TestClient
except (ImportError, RuntimeError):
    pytest.skip("the test client needs the httpx2 package", allow_module_level=True)

from AeroScout.dashboard import app as dashboard_app  # noqa: E402
from AeroScout.dashboard.app import create_demo_dashboard, create_live_dashboard  # noqa: E402
from AeroScout.history import FareHistory  # noqa: E402

LOCAL = "http://127.0.0.1:8765"
STATIC = Path(dashboard_app.__file__).with_name("static")


@pytest.fixture
def demo():
    return TestClient(create_demo_dashboard(), base_url=LOCAL)


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("HISTORY_DB", str(tmp_path / "fares.sqlite"))
    return TestClient(create_live_dashboard(), base_url=LOCAL)


def test_board_lists_every_demo_route(demo):
    reply = demo.get("/api/overview").json()
    assert reply["demo"] is True
    assert {row["destination"] for row in reply["routes"]} == {"DXB", "SIN", "DEL", "LHR", "BKK", "NRT"}
    dubai = next(row for row in reply["routes"] if row["destination"] == "DXB")
    assert dubai["price"] == 17850 and dubai["change"] < 0 and dubai["verdict"]["label"] == "Low"
    assert reply["searches"]["budget"]["monthly"] == 250
    assert len(reply["searches"]["next"]) == 6


def test_trip_page_has_points_alerts_and_other_dates(demo):
    rows = demo.get("/api/overview").json()["routes"]
    delhi = next(row["id"] for row in rows if row["destination"] == "DEL")
    trip = demo.get(f"/api/trips/{delhi}").json()
    assert len(trip["other_trips"]) == 1
    assert trip["typical"] is None
    assert {point["source"] for point in trip["points"]} == {"observed"}


def test_replay_matches_the_shared_rules(demo):
    reply = demo.get("/api/trips/1/replay", params={"rule": "target", "value": 21000}).json()
    assert reply["alert_count"] >= 1
    assert all(alert["price"] <= 21000 for alert in reply["alerts"])
    assert "do not predict" in reply["caveat"]
    assert demo.get("/api/trips/1/replay", params={"rule": "new_low"}).status_code == 200


@pytest.mark.parametrize(
    "query", ["rule=target", "rule=target&value=0", "rule=target&value=nan", "rule=target&value=inf",
              "rule=drop&value=100", "rule=magic&value=1", "rule=target&value=x", ""]
)
def test_impossible_rules_are_refused(demo, query):
    assert demo.get(f"/api/trips/1/replay?{query}").status_code == 422


@pytest.mark.parametrize("trip_id", ["999", "-1", "9" * 30])
def test_unknown_trip(demo, trip_id):
    assert demo.get(f"/api/trips/{trip_id}").status_code == 404


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.evil.example", "192.168.1.5:8765", "testserver"])
def test_other_hosts_are_rejected(demo, host):
    for path in ("/", "/api/overview", "/static/app.js"):
        assert demo.get(path, headers={"Host": host}).status_code == 400


def test_localhost_is_accepted(demo):
    assert demo.get("/api/overview", headers={"Host": "localhost:8765"}).status_code == 200


def test_security_headers_are_on_every_reply(demo):
    for path in ("/", "/static/app.js", "/api/overview", "/api/trips/999"):
        policy = demo.get(path).headers["content-security-policy"]
        assert "default-src 'none'" in policy and "unsafe" not in policy


def test_nothing_can_be_changed(demo):
    for path in ("/", "/api/overview", "/api/trips/1", "/api/trips/1/replay"):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert demo.request(method, path).status_code == 405


def test_page_uses_no_outside_address_and_no_html_injection():
    for path in STATIC.iterdir():
        text = path.read_text(encoding="utf-8")
        outside = set(re.findall(r"https?://[^\s\"')]+", text)) - {"http://www.w3.org/2000/svg"}
        assert not outside, path.name
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", text), path.name


def test_live_without_history_is_an_empty_state(live, tmp_path):
    reply = live.get("/api/overview").json()
    assert reply == {"demo": False, "has_history": False, "routes": [], "searches": None}
    assert live.get("/api/trips/1").status_code == 404
    assert not (tmp_path / "fares.sqlite").exists()


def test_broken_history_is_reported_without_its_path(live, tmp_path):
    (tmp_path / "fares.sqlite").write_text("not a database " * 100)
    reply = live.get("/api/overview")
    assert reply.status_code == 503
    assert str(tmp_path) not in reply.text


def test_secrets_and_contacts_appear_in_no_reply(live, monkeypatch, tmp_path):
    seeded = {
        "SERPAPI_API_KEY": "seeded-serp-key-111",
        "SHEETY_BASE_URL": "https://api.sheety.co/seeded-user/flights",
        "SHEETY_BEARER_TOKEN": "seeded-sheety-222",
        "TWILIO_AUTH_TOKEN": "seeded-twilio-333",
        "SMTP_PASSWORD": "seeded-smtp-444",
        "RESEND_API_KEY": "seeded-resend-555",
        "NOTIFICATION_PHONE_TO": "+919812345678",
        "EMAIL_FROM": "seeded.owner@example.com",
    }
    for name, value in seeded.items():
        monkeypatch.setenv(name, value)
    history = FareHistory()
    series = history.series_id("BOM", "GOI", "2030-01-01", "2030-01-08", "INR", "nonstop")
    history.add_observation(series, 4200, 0)
    history.add_alert(series, "row-secret-9", "New low", 4200, 5000)
    history.save_routes("BOM", [("GOI", "Goa", 4200.0), ("IXM", "Madurai", None)])
    history.close()

    paths = ["/", "/api/overview", f"/api/trips/{series}", f"/api/trips/{series}/replay?rule=new_low", "/api/trips/77"]
    replies = [live.get(path) for path in paths]
    assert [reply.status_code for reply in replies] == [200, 200, 200, 200, 404]
    for reply in replies:
        shown = reply.text + str(reply.headers)
        for value in [*seeded.values(), "seeded", "row-secret-9", "fares.sqlite"]:
            assert value not in shown
    rows = replies[1].json()["routes"]
    assert [row["id"] for row in rows] == [series, None]


def test_live_dashboard_never_builds_a_client(live, monkeypatch):
    from AeroScout import app as core

    def refuse(*args, **kwargs):
        raise AssertionError("The dashboard built a client.")

    for name in ("DataManager", "FlightSearch", "NotificationManager"):
        monkeypatch.setattr(core, name, refuse)
    assert live.get("/api/overview").status_code == 200
