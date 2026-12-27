from datetime import datetime
from pathlib import Path

import polars as pl
import pytest
from streamlit.testing.v1 import AppTest

from road_trip_timmy.app import trip
from road_trip_timmy.app.main import hours_minutes, money, stop_table, weather_conditions
from road_trip_timmy.app.map import build_deck, station_records, stop_records
from road_trip_timmy.app.trip import load_prices, plan_trip
from road_trip_timmy.places import city
from road_trip_timmy.prices.archive import write_snapshot
from road_trip_timmy.prices.transform import parse_snapshot
from road_trip_timmy.vehicles import preset

ROOT = Path(__file__).parents[1]
CAR = preset("Compact diesel (Golf TDI class)")


@pytest.fixture(autouse=True)
def committed_sample_data(monkeypatch, tmp_path):
    """Use the sample route and prices kept in the repo, and never the live archive or route cache."""
    monkeypatch.setattr(trip, "SAMPLE_DIR", ROOT / "data" / "sample")
    monkeypatch.setattr(trip, "PRICE_ARCHIVE_DIR", tmp_path / "no-archive")
    monkeypatch.setattr(trip, "ROUTE_CACHE_DIR", tmp_path / "no-routes")


def madrid_to_valencia(start_fraction=0.3):
    prices, _ = load_prices(CAR.fuel)
    return plan_trip(city("Madrid"), city("Valencia"), CAR, prices, start_fraction, 5.0, 5.0)


def test_prices_come_from_the_sample_when_there_is_no_archive():
    prices, source = load_prices("Gasoleo A")
    assert source.startswith("Sample snapshot of ")
    assert prices.height > 10_000
    assert prices["price_eur_l"].min() > 0.5


def test_prices_prefer_the_live_archive(miteco_payload, tmp_path):
    write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    prices, source = load_prices("Gasoleo A", archive=tmp_path)
    assert source.startswith("Live capture of 14 Dec 2026 12:05")
    assert prices.height == 2


def test_no_prices_anywhere(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_prices("Gasoleo A", archive=tmp_path, sample=tmp_path)


def test_madrid_to_valencia_plan_is_valid_and_not_dearer_than_the_baselines():
    result = madrid_to_valencia()
    plans = result.plans
    assert 340 < result.route.distance_km < 380
    assert result.candidates.height > 100
    assert plans.cheapest.stops.height >= 1
    assert plans.cheapest.fuel_left_l >= 5.0 - 1e-6
    assert plans.cheapest.stops["tank_arrival_l"].min() >= 5.0 - 1e-6
    assert plans.summary["saving_eur"].drop_nulls().min() >= -1e-6


def test_a_full_tank_needs_no_stop():
    result = madrid_to_valencia(start_fraction=1.0)
    assert result.plans.cheapest.stops.is_empty()


def test_no_plan_when_no_station_is_near_enough():
    prices, _ = load_prices(CAR.fuel)
    result = plan_trip(city("Madrid"), city("Valencia"), CAR, prices, 0.3, 5.0, 0.001)
    assert result.plans is None


def test_a_trip_that_cannot_start_is_rejected():
    prices, _ = load_prices(CAR.fuel)
    with pytest.raises(ValueError, match="starting fuel"):
        plan_trip(city("Madrid"), city("Valencia"), CAR, prices, 0.05, 5.0, 5.0)


def test_the_map_has_the_route_the_stations_and_the_stops():
    result = madrid_to_valencia()
    plan = result.plans.cheapest
    deck = build_deck(result.route.points, result.candidates, plan, city("Madrid"), city("Valencia"))
    assert [layer.type for layer in deck.layers] == [
        "PathLayer",
        "ScatterplotLayer",
        "ScatterplotLayer",
        "TextLayer",
        "ScatterplotLayer",
        "TextLayer",
    ]
    assert "Madrid" in deck.to_json()
    dots = station_records(result.candidates)
    assert len(dots) == result.candidates.height
    cheapest = min(dots, key=lambda d: d["price_eur_l"])["color"]
    dearest = max(dots, key=lambda d: d["price_eur_l"])["color"]
    assert cheapest[0] < dearest[0]  # greener is cheaper
    assert [s["label"] for s in stop_records(plan)] == [str(n) for n in plan.stops["stop_no"]]


def test_the_map_copes_with_no_stops_and_no_stations():
    plan = madrid_to_valencia(1.0).plans.cheapest
    assert stop_records(plan) == [] == stop_records(None)
    empty = madrid_to_valencia().candidates.clear()
    assert station_records(empty) == []


def test_formatting_helpers():
    assert hours_minutes(90) == "1 h 30 min"
    assert hours_minutes(61.6) == "1 h 02 min"
    assert money(12.0) == "12.00 €"
    table = stop_table(madrid_to_valencia().plans.cheapest, datetime(2026, 12, 17, 8, 0))
    assert table.columns == ["Stop", "Station", "Km", "Arrive", "€/L", "Litres", "Cost €", "Detour km"]
    assert table["Arrive"][0].startswith("Thu ")
    assert table["Km"].dtype == pl.Int64


def run_app():
    app = AppTest.from_file(str(ROOT / "src" / "road_trip_timmy" / "app" / "main.py"), default_timeout=90)
    return app.run()


def test_the_page_plans_madrid_to_valencia_by_default():
    app = run_app()
    assert not app.exception
    assert [m.label for m in app.metric] == [
        "Distance",
        "Driving time",
        "Stations within reach of the route",
        "Cost of the cheapest plan",
        "Saving vs filling at 25% tank",
        "Saving vs cheapest station in reach",
        "Likely cost",
        "Chance of going below the reserve",
    ]
    assert [h.value for h in app.subheader] == ["Where to stop", "How sure is this plan?"]
    assert app.metric[-1].value.endswith("%")
    assert app.metric[0].value == "357 km"


def test_the_page_follows_the_inputs():
    app = run_app()
    app.slider[0].set_value(100).run()  # a full tank
    assert not app.exception
    assert app.success[0].value.startswith("No stop needed")


def test_searching_for_another_place_waits_for_a_query():
    app = run_app()
    app.sidebar.selectbox(key="destination").select("Another place (search)...").run()
    assert not app.exception
    assert app.info[0].value == "Choose where the trip starts and ends."


def test_the_page_shows_weather_when_there_is_a_key(monkeypatch):
    from road_trip_timmy import config
    from road_trip_timmy.weather import OpenWeatherClient

    soon = int(datetime.now().timestamp())
    entries = [
        {"dt": soon + h * 3600, "main": {"temp": 11.0}, "wind": {"speed": 3.0}, "weather": [{"description": "mist"}]}
        for h in range(-24, 24 * 6, 3)
    ]
    monkeypatch.setattr(config, "OPENWEATHER_API_KEY", "test-key")
    monkeypatch.setattr(OpenWeatherClient, "forecast", lambda self, lat, lon: entries)
    app = run_app()
    assert not app.exception
    assert "Temp °C" in app.dataframe[0].value.columns


def test_weather_at_the_stops_becomes_conditions_for_the_simulation():
    weather = pl.DataFrame(
        {"km_along": [80.0, 250.0], "temp_c": [3.0, None], "wind_kmh": [20.0, None], "brand": ["A", "B"]}
    )
    assert weather_conditions(weather).to_dicts() == [{"km": 80.0, "temp_c": 3.0, "wind_kmh": 20.0}]
    assert weather_conditions(weather.filter(pl.col("brand") == "B")) is None
    assert weather_conditions(None) is None
