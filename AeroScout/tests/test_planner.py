import json
from datetime import date

import pytest

from AeroScout.app import AeroScoutApp
from AeroScout.config import ConfigError
from AeroScout.flight_search import FlightSearch
from AeroScout.history import FareHistory
from AeroScout.main import main
from AeroScout.planner import DAY, HOUR, Budget, Candidate, monthly_searches, plan
from fakes import FakeNotifier, FakeSearch, FakeSheet


TODAY, NOW = date(2030, 1, 1), 1_893_456_000
DEPART = date(2030, 3, 1)


def order(candidates, depart=DEPART):
    return [check.destination for check in plan(candidates, depart, TODAY, NOW)]


def test_ties_are_alphabetical_every_time():
    routes = [Candidate(code) for code in ("SIN", "BKK", "DXB", "AMS")]
    assert order(routes) == order(routes[::-1]) == ["AMS", "BKK", "DXB", "SIN"]


def test_longest_wait_goes_first_and_new_routes_before_all():
    routes = [Candidate("AAA", NOW - HOUR), Candidate("BBB", NOW - 5 * DAY), Candidate("CCC")]
    assert order(routes) == ["CCC", "BBB", "AAA"]


def test_closeness_to_the_low_breaks_an_equal_wait():
    routes = [Candidate("AAA", NOW - DAY, 200, 100), Candidate("BBB", NOW - DAY, 101, 100)]
    assert order(routes) == ["BBB", "AAA"]


def test_waiting_always_wins_in_the_end():
    favourite = Candidate("HOT", NOW - HOUR, 100, 100)
    assert order([favourite, Candidate("OLD", NOW - 3 * DAY, 900, 100)], depart=TODAY)[0] == "OLD"


def test_reason_names_every_factor():
    [check] = plan([Candidate("DXB", NOW - 3 * DAY, 110, 100)], DEPART, TODAY, NOW)
    assert check.reason == "last checked 3 days ago, leaves in 59 days, 10% above its recorded low"


def test_budget_keeps_two_searches_in_reserve():
    assert Budget(250).daily == 8
    assert Budget(250, used_today=6).allows_a_route
    assert not Budget(250, used_today=7).allows_a_route
    assert not Budget(250, used_window=249).allows_a_route


def test_projection_matches_the_arithmetic():
    assert monthly_searches(1, 3600) == (720, 1440)
    assert monthly_searches(8, 3600) == (5760, 11520)


class CountingSearch(FakeSearch):
    """Report searches the way the real one does: two when nonstop is empty."""

    counter = None

    def __init__(self, prices, two_step):
        super().__init__(prices)
        self.two_step = two_step
        self.used = 0

    def check_flights(self, origin, destination, *args, **kwargs):
        for _ in range(2 if destination in self.two_step else 1):
            self.used += 1
            self.counter.begin(origin, destination)
        return super().check_flights(origin, destination, *args, **kwargs)


CODES = ["AMS", "BKK", "DEL", "DXB", "GOI", "LHR", "NRT", "SIN"]


@pytest.mark.parametrize("two_step", [set(), {"AMS", "LHR"}, set(CODES)])
def test_thirty_days_stay_inside_the_budget_and_reach_every_route(two_step):
    clock = [NOW]
    sheet = FakeSheet(
        [{"id": i, "iataCode": code, "lowestPrice": 100} for i, code in enumerate(CODES, start=2)]
    )
    search = CountingSearch({code: 100 + 40 * i for i, code in enumerate(CODES)}, two_step)
    history = FareHistory(":memory:")
    app = AeroScoutApp(
        sheet, search, FakeNotifier(), history=history, origin_airport="BOM",
        travel_dates=(DEPART, DEPART), monthly_budget=250, today=lambda: TODAY, now=lambda: clock[0],
    )
    checked: dict[str, list[int]] = {code: [] for code in CODES}
    for _ in range(30 * 24):
        for route in app.run_once().routes:
            if route.status != "deferred":
                checked[route.destination].append(clock[0])
        clock[0] += HOUR

    assert search.used <= 250
    assert history.searches_since(0) == search.used
    for code, times in checked.items():
        gaps = [later - earlier for earlier, later in zip(times, times[1:])]
        assert len(times) >= 10, code
        assert max(gaps) <= 3 * DAY, code


def test_no_budget_checks_everything_as_before():
    sheet = FakeSheet([{"id": i, "iataCode": c, "lowestPrice": 1} for i, c in enumerate(CODES, start=2)])
    app = AeroScoutApp(
        sheet, FakeSearch({c: 5 for c in CODES}), FakeNotifier(), history=FareHistory(":memory:"), origin_airport="BOM"
    )
    for _ in range(3):
        assert [route.status for route in app.run_once().routes] == ["no_change"] * 8


def test_failed_searches_count_and_cached_ones_do_not():
    import requests

    class Reply:
        from_cache = False

        def raise_for_status(self): ...

        def json(self):
            return {"best_flights": [{}]}

    class Session:
        def get(self, *args, **kwargs):
            if self.reply is None:
                raise requests.Timeout("slow")
            return self.reply

    session = Session()
    search = FlightSearch("test-key", session)
    history = FareHistory(":memory:")
    app = AeroScoutApp(
        FakeSheet([{"id": 2, "iataCode": "DXB", "lowestPrice": 5}]), search, FakeNotifier(),
        history=history, origin_airport="BOM",
    )
    session.reply = None
    app.run_once()
    assert history.searches_since(0) == 1
    session.reply = Reply()
    app.run_once()
    assert history.searches_since(0) == 2
    session.reply.from_cache = True
    app.run_once()
    assert history.searches_since(0) == 2


@pytest.mark.parametrize("value", ["1", "0", "lots", "-3"])
def test_impossible_budgets_are_refused(monkeypatch, value):
    monkeypatch.setenv("MONTHLY_SEARCH_BUDGET", value)
    with pytest.raises(ConfigError):
        AeroScoutApp(FakeSheet([]), FakeSearch({}), FakeNotifier(), origin_airport="BOM")


def test_plan_prints_order_and_projection_without_searching(capsys):
    assert main(["--plan", "--demo", "--json"]) == 0
    reply = json.loads(capsys.readouterr().out)
    assert len(reply["routes"]) == 6
    assert reply["budget"]["monthly"] == 250
    assert reply["projected_30_day_searches"]["most"] == 250
    assert all(route["reason"] for route in reply["routes"])

    assert main(["--plan", "--demo"]) == 0
    assert "Demo data" in capsys.readouterr().out
