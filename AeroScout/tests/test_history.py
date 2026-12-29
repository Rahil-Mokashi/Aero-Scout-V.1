import sqlite3

import pytest

from AeroScout.app import AeroScoutApp
from AeroScout.flight_search import FlightSearch
from AeroScout.history import FareHistory, HistoryError
from AeroScout.insights import PriceInsights, judge, parse_price_insights
from fakes import FakeNotifier, FakeSearch, FakeSheet


TRIP = ("BOM", "DXB", "2030-01-01", "2030-01-08", "INR", "nonstop")


@pytest.fixture
def history():
    return FareHistory(":memory:")


def app_with(history, sheet, prices, notifier=None, **extra):
    return AeroScoutApp(
        sheet, FakeSearch(prices, **extra), notifier or FakeNotifier(), history=history, origin_airport="BOM"
    )


def sheet_with(lowest):
    return FakeSheet([{"id": 2, "iataCode": "DXB", "lowestPrice": lowest}])


# Insights


def test_price_insights_are_read():
    insights = parse_price_insights(
        {"price_insights": {"typical_price_range": [570, 1050], "price_history": [[1691100000, 575], [1691013600, 570]]}}
    )
    assert (insights.typical_low, insights.typical_high) == (570.0, 1050.0)
    assert insights.history == ((1691013600, 570.0), (1691100000, 575.0))


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "high",
        [],
        {},
        {"typical_price_range": [570]},
        {"typical_price_range": [1050, 570]},
        {"typical_price_range": ["cheap", None]},
        {"typical_price_range": [True, 5]},
        {"price_history": "none"},
        {"price_history": [None, [1], [1, 2, 3], ["today", 5], [-1, 5], [1691013600, 0], [True, 9]]},
    ],
)
def test_missing_or_malformed_insights_are_ignored(raw):
    assert parse_price_insights({"price_insights": raw}) == PriceInsights()


def test_insights_survive_a_reply_that_is_not_a_dict():
    assert parse_price_insights(["unexpected"]) == PriceInsights()


# Verdicts


@pytest.mark.parametrize(
    ("price", "label"), [(99, "Low"), (100, "Typical"), (200, "Typical"), (201, "High")]
)
def test_google_range_decides_first(price, label):
    verdict = judge(price, 100, 200, [1] * 50)
    assert (verdict.label, verdict.basis) == (label, "google_range")


@pytest.mark.parametrize(("price", "label"), [(100, "Low"), (105, "Typical"), (120, "High")])
def test_own_history_decides_when_google_is_silent(price, label):
    verdict = judge(price, None, None, list(range(101, 111)))
    assert (verdict.label, verdict.basis, verdict.sample_size) == (label, "own_history", 10)


def test_nine_points_are_not_enough():
    verdict = judge(1, None, None, [100] * 9)
    assert (verdict.label, verdict.sample_size) == ("Not enough data", 9)
    assert "only 9 earlier checks" in verdict.reason


def test_flat_fare_is_typical():
    assert judge(100, None, None, [100] * 20).label == "Typical"


# Storage


def test_different_dates_and_filters_are_different_series(history):
    first = history.series_id(*TRIP)
    assert history.series_id(*TRIP) == first
    others = {
        history.series_id("BOM", "DXB", "2030-02-01", "2030-02-08", "INR", "nonstop"),
        history.series_id("BOM", "DXB", "2030-01-01", "2030-01-09", "INR", "nonstop"),
        history.series_id("BOM", "DXB", "2030-01-01", "2030-01-08", "USD", "nonstop"),
        history.series_id("BOM", "DXB", "2030-01-01", "2030-01-08", "INR", "any"),
    }
    assert len(others) == 4 and first not in others

    history.add_observation(first, 100, 0, at=1)
    history.add_observation(min(others), 900, 0, at=2)
    assert [seen.price for seen in history.observations(first)] == [100]
    assert len(history.route_series("BOM", "DXB")) == 2


def test_google_points_stay_apart_and_are_not_duplicated(history):
    series = history.series_id(*TRIP)
    insights = PriceInsights(90, 110, ((10, 95.0), (20, 96.0)))
    history.add_observation(series, 100, 0, insights, at=30)
    history.add_observation(series, 101, 0, insights, at=40)
    assert history.google_points(series) == [(10, 95.0), (20, 96.0)]
    assert [seen.at for seen in history.observations(series)] == [30, 40]


def test_database_refuses_an_impossible_price(history):
    with pytest.raises(sqlite3.IntegrityError):
        history.add_observation(history.series_id(*TRIP), -5, 0)


def test_values_are_parameters_not_sql(history):
    name = "X'); DROP TABLE series;--"
    series = history.series_id(name, "DXB", "2030-01-01", "2030-01-08", "INR", "any")
    assert history.get_series(series).origin == name


def test_file_survives_reopening_and_can_be_read_only(tmp_path):
    path = tmp_path / "folder with space" / "fares.sqlite"
    writer = FareHistory(path)
    series = writer.series_id(*TRIP)
    writer.add_observation(series, 100, 0)
    writer.close()

    reader = FareHistory(path, read_only=True)
    assert reader.observations(series)[0].price == 100
    with pytest.raises(sqlite3.OperationalError):
        reader.add_observation(series, 90, 0)


def test_unknown_or_broken_files_are_refused(tmp_path):
    newer = tmp_path / "newer.sqlite"
    db = sqlite3.connect(newer)
    db.execute("PRAGMA user_version = 99")
    db.close()
    (tmp_path / "broken.sqlite").write_text("this is not a database, just some text " * 40)
    for name in ("newer.sqlite", "broken.sqlite"):
        with pytest.raises(HistoryError):
            FareHistory(tmp_path / name)


# In the price-check cycle


def test_each_check_is_remembered_with_the_searched_dates(history):
    app = app_with(
        history,
        sheet_with(100),
        {"DXB": 150},
        price_insights={"typical_price_range": [160, 200], "price_history": [[1691013600, 170]]},
        search_parameters={"currency": "INR"},
    )
    result = app.run_once().routes[0]
    trip = history.route_series("BOM", "DXB")[0]
    assert (trip.depart_date, trip.return_date) == (app.from_date, app.return_date)
    assert (trip.currency, trip.stop_filter) == ("INR", "nonstop")
    assert result.verdict.label == "Low"
    assert len(history.google_points(trip.id)) == 1


def test_no_repeat_alert_when_the_sheet_update_fails_after_sending(history):
    sheet, notifier = sheet_with(300), FakeNotifier()
    app = app_with(history, sheet, {"DXB": 250}, notifier)

    sheet.fail_updates = True
    assert app.run_once().routes[0].status == "failed"
    assert app.run_once().routes[0].status == "no_change"
    assert len(notifier.sent) == 1
    assert sheet.rows[0]["lowestPrice"] == 300

    sheet.fail_updates = False
    app.run_once()
    assert sheet.rows[0]["lowestPrice"] == 250
    assert len(notifier.sent) == 1


def test_an_even_lower_fare_still_alerts_after_a_failed_update(history):
    sheet, notifier = sheet_with(300), FakeNotifier()
    app = app_with(history, sheet, {"DXB": 250}, notifier)
    sheet.fail_updates = True
    app.run_once()
    app.flight_search.prices["DXB"] = 200
    app.run_once()
    app.run_once()
    assert [flight.price for _, flight, _ in notifier.sent] == [250, 200]


def test_owner_can_raise_the_price_again(history):
    sheet, notifier = sheet_with(300), FakeNotifier()
    app = app_with(history, sheet, {"DXB": 250}, notifier)
    app.run_once()
    sheet.rows[0]["lowestPrice"] = 300
    app.run_once()
    assert len(notifier.sent) == 2


def test_broken_history_never_stops_an_alert(history):
    history.close()
    sheet, notifier = sheet_with(300), FakeNotifier()
    assert app_with(history, sheet, {"DXB": 250}, notifier).run_once().routes[0].status == "alerted"
    assert sheet.rows[0]["lowestPrice"] == 250


def test_cached_reply_is_not_a_new_data_point(history):
    app = app_with(history, sheet_with(100), {"DXB": 150})
    app.run_once()
    plain = app.flight_search.check_flights

    def cached(*args, **kwargs):
        reply = plain(*args, **kwargs)
        reply["search_metadata"]["from_cache"] = True
        return reply

    app.flight_search.check_flights = cached
    app.run_once()
    trip = history.route_series("BOM", "DXB")[0]
    assert len(history.observations(trip.id)) == 1


def test_real_search_marks_cached_replies():
    class Reply:
        from_cache = True

        def raise_for_status(self): ...

        def json(self):
            return {"best_flights": [{}]}

    class Session:
        def get(self, *args, **kwargs):
            return Reply()

    data = FlightSearch("test-key", Session()).check_flights(*TRIP[:4])
    assert data["search_metadata"]["from_cache"] is True
