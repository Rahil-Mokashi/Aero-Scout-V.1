import json

import pytest

from AeroScout.app import AeroScoutApp
from AeroScout.history import FareHistory
from AeroScout.main import main
from AeroScout.notification_manager import NotificationManager
from AeroScout.replay import NEW_LOW, Rule, replay
from fakes import FakeNotifier, FakeSearch, FakeSheet


# Day:   1    2    3    4    5    6    7
FARES = [500, 460, 440, 470, 445, 400, 420]
POINTS = list(enumerate(map(float, FARES), start=1))


@pytest.mark.parametrize(
    ("rule", "days", "gap"),
    [
        # Crosses 450 on day 3, goes back above on day 4, crosses again on day 5.
        (Rule("target", 450), [3, 5], 40),
        (Rule("target", 500), [1], 100),
        (Rule("target", 399), [], None),
        # Lowest so far on days 2, 3 and 6. Day 1 is only the starting point.
        (NEW_LOW, [2, 3, 6], 60),
        # 10% below the first fare is 450, 20% is 400.
        (Rule("drop", 10), [3, 5], 40),
        (Rule("drop", 20), [6], 0),
    ],
)
def test_worked_example(rule, days, gap):
    result = replay(rule, POINTS)
    assert [at for at, _ in result.alerts] == days
    assert result.gap == gap
    assert result.lowest == (6, 400.0)
    assert result.sample_size == 7


@pytest.mark.parametrize("rule", [Rule("target", 450), NEW_LOW, Rule("drop", 10)])
def test_empty_series(rule):
    result = replay(rule, [])
    assert (result.alerts, result.lowest, result.gap, result.sample_size) == ((), None, None, 0)


def test_one_point_series():
    assert replay(Rule("target", 450), [(1, 440.0)]).alerts == ((1, 440.0),)
    assert replay(NEW_LOW, [(1, 440.0)]).alerts == ()
    assert replay(Rule("drop", 10), [(1, 440.0)]).alerts == ()


@pytest.mark.parametrize("rule", [Rule("target", 450), NEW_LOW, Rule("drop", 10)])
def test_a_later_fare_never_changes_an_earlier_alert(rule):
    original = replay(rule, POINTS).alerts
    for index in range(len(POINTS)):
        for other in (1.0, 9999.0):
            changed = [*POINTS[:index], (POINTS[index][0], other), *POINTS[index + 1 :]]
            day = POINTS[index][0]
            assert [a for a in replay(rule, changed).alerts if a[0] < day] == [
                a for a in original if a[0] < day
            ]


def test_points_are_walked_in_time_order():
    assert replay(NEW_LOW, POINTS[::-1]) == replay(NEW_LOW, POINTS)


@pytest.mark.parametrize(
    ("kind", "value"), [("target", 0), ("target", None), ("target", float("nan")), ("drop", 100), ("magic", 1)]
)
def test_impossible_rules_are_refused(kind, value):
    with pytest.raises(ValueError):
        Rule(kind, value)


# Live target prices


def live(target, lowest=100, notifier=None):
    row = {"id": 2, "iataCode": "DXB", "lowestPrice": lowest}
    if target is not None:
        row["targetPrice"] = target
    notifier = notifier or FakeNotifier()
    app = AeroScoutApp(
        FakeSheet([row]), FakeSearch({"DXB": 0}), notifier, history=FareHistory(":memory:"), origin_airport="BOM"
    )

    def check(price):
        app.flight_search.prices["DXB"] = price
        return app.run_once().routes[0]

    return app, notifier, check


def test_live_target_alerts_exactly_when_the_replay_says():
    _, notifier, check = live(450)
    fired = [day for day, fare in POINTS if check(fare).status == "alerted"]
    assert fired == [at for at, _ in replay(Rule("target", 450), POINTS).alerts] == [3, 5]


def test_target_alert_leaves_the_lowest_price_alone():
    app, notifier, check = live(450)
    assert check(440).reasons == ["Reached the target of $450.00."]
    assert app.data_manager.updates == []


def test_new_low_and_target_together_send_one_alert():
    app, notifier, check = live(450, lowest=460)
    assert check(440).status == "alerted"
    assert len(notifier.sent) == 1
    text = NotificationManager.format_low_price_alert(notifier.sent[0][1])
    assert text.startswith("LOW PRICE ALERT\n\nPrice: $440.00\nOrigin: BOM\nDestination: DXB\nDeparture: ")
    assert "Stops: 0\n\nWhy: New low. The lowest before was $460.00. Reached the target of $450.00." in text
    assert app.data_manager.updates == [(2, 440.0)]


def test_failed_target_alert_is_retried():
    notifier = FakeNotifier(failing={"email"})
    _, _, check = live(450, notifier=notifier)
    assert check(440).status == "alert_failed"
    notifier.failing.clear()
    assert check(440).status == "alerted"
    assert check(440).status == "no_change"


def test_changed_target_starts_afresh():
    app, _, check = live(430)
    assert check(440).status == "no_change"
    app.data_manager.rows[0]["targetPrice"] = 450
    assert check(440).status == "alerted"


@pytest.mark.parametrize("target", [None, "", "soon", 0, -1])
def test_absent_or_invalid_target_changes_nothing(target):
    app, notifier, check = live(target)
    assert check(440).status == "no_change"
    assert not notifier.sent and not app.data_manager.updates


def test_no_target_alerts_without_history():
    app, notifier, check = live(450)
    app.history.close()
    assert check(440).status == "no_change"
    assert not notifier.sent


# Command


def test_replay_command(capsys):
    assert main(["replay", "BOM-DXB", "--target", "21000", "--demo", "--json"]) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply["alert_count"] == len(reply["alerts"]) >= 1
    assert all(alert["price"] <= 21000 for alert in reply["alerts"])
    assert reply["sample"]["size"] == reply["sample"]["observed"] + reply["sample"]["google"]
    assert "do not predict" in reply["caveat"]

    assert main(["replay", "BOM-DXB", "--drop", "15", "--demo"]) == 0
    text = capsys.readouterr().out
    assert "Based on 65 fares" in text and "do not predict" in text
    assert main(["replay", "BOM-DXB", "--target", "1", "--demo"]) == 0
    assert "would not have sent" in capsys.readouterr().out


@pytest.mark.parametrize("rule", [[], ["--target", "0"], ["--drop", "abc"], ["--new-low", "--drop", "5"]])
def test_replay_needs_one_valid_rule(rule):
    with pytest.raises(SystemExit) as stop:
        main(["replay", "BOM-DXB", "--demo", *rule])
    assert stop.value.code == 2
