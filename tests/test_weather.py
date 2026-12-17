from datetime import UTC, datetime

import polars as pl
import pytest

from road_trip_timmy.app.main import stop_table
from road_trip_timmy.http import InvalidAPIKeyError, ServerError
from road_trip_timmy.optimizer import Plan
from road_trip_timmy.weather import OpenWeatherClient, weather_at_stops
from road_trip_timmy.weather.forecast import arrival_utc, forecast_frame
from tests.conftest import FakeResponse, FakeSession

# 17 Dec 2026 07:00 UTC, which is 08:00 in Madrid.
T0 = int(datetime(2026, 12, 17, 7, 0, tzinfo=UTC).timestamp())


def entry(offset_h: int, temp: float = 10.0, wind_ms: float = 5.0, pop: float = 0.2, sky: str = "light rain"):
    return {
        "dt": T0 + offset_h * 3600,
        "main": {"temp": temp},
        "wind": {"speed": wind_ms},
        "pop": pop,
        "weather": [{"description": sky}],
    }


class FakeForecast:
    def __init__(self, entries):
        self.entries = entries
        self.points = []

    def forecast(self, lat, lon):
        self.points.append((lat, lon))
        return self.entries


def stops(minutes):
    return pl.DataFrame({"lat": [40.0] * len(minutes), "lon": [-3.0] * len(minutes), "min_along": minutes})


def test_frame_converts_units():
    frame = forecast_frame([entry(0, temp=12.5, wind_ms=10.0, pop=0.25)])
    row = frame.row(0, named=True)
    assert row["temp_c"] == 12.5
    assert row["wind_kmh"] == pytest.approx(36.0)
    assert row["rain_chance"] == 25.0
    assert row["sky"] == "light rain"


def test_departure_is_read_as_madrid_time():
    naive = datetime(2026, 12, 17, 8, 0)
    assert arrival_utc(naive, 90) == datetime(2026, 12, 17, 8, 30, tzinfo=UTC)


def test_each_stop_gets_the_forecast_nearest_its_arrival():
    source = FakeForecast([entry(0, temp=5.0), entry(3, temp=9.0), entry(6, temp=14.0)])
    result = weather_at_stops(stops([10, 200]), datetime(2026, 12, 17, 8, 0), source)
    assert result["temp_c"].to_list() == [5.0, 9.0]  # 08:10 -> 07:00 step, 11:20 local = 10:20 UTC -> 10:00 step
    assert len(source.points) == 2


def test_no_weather_outside_the_forecast():
    source = FakeForecast([entry(0), entry(3)])
    result = weather_at_stops(stops([0]), datetime(2026, 12, 25, 8, 0), source)
    assert result["temp_c"].to_list() == [None]
    assert result["sky"].to_list() == [None]


def test_no_stops_no_calls():
    source = FakeForecast([entry(0)])
    assert weather_at_stops(stops([]), datetime(2026, 12, 17, 8, 0), source).is_empty()
    assert source.points == []


def client(*responses):
    return OpenWeatherClient("secret-key", "https://weather.test", session=FakeSession(*responses), limiter=None)


def test_client_sends_the_key_and_returns_entries():
    c = client(FakeResponse(payload={"list": [entry(0)]}))
    assert c.forecast(40.0, -3.0) == [entry(0)]
    url, params = c._session.calls[0]
    assert url == "https://weather.test/forecast"
    assert params["appid"] == "secret-key" and params["units"] == "metric"
    assert "secret-key" not in repr(c)


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (FakeResponse(401), InvalidAPIKeyError),
        (FakeResponse(200, {"cod": "200"}), ServerError),
    ],
)
def test_client_errors(response, error):
    with pytest.raises(error):
        client(response).forecast(40.0, -3.0)


def test_the_stop_table_shows_weather_when_given():
    plan_stops = pl.DataFrame(
        {
            "stop_no": [1],
            "brand": ["X"],
            "km_along": [100.0],
            "min_along": [60.0],
            "price_eur_l": [1.5],
            "litres": [20.0],
            "cost_eur": [30.0],
            "detour_cost_eur": [0.1],
            "detour_km": [0.5],
            "lat": [40.0],
            "lon": [-3.0],
        }
    )
    plan = Plan(plan_stops, 30.1, 20.0, 5.0)
    departure = datetime(2026, 12, 17, 8, 0)
    withw = weather_at_stops(plan_stops, departure, FakeForecast([entry(0, temp=7.4, sky="clear sky")]))
    table = stop_table(plan, departure, withw)
    assert table.row(0, named=True)["Temp °C"] == 7.0
    assert table.row(0, named=True)["Sky"] == "Clear Sky"
    assert "Temp °C" not in stop_table(plan, departure).columns
