import json
from pathlib import Path

import polars as pl
import pytest

from road_trip_timmy.http import APIError, NotFoundError, ServerError
from road_trip_timmy.routing import OSRMClient, get_route, stations_along
from road_trip_timmy.routing.route import resample
from tests.conftest import FakeResponse, FakeSession

SAMPLE_DIR = Path(__file__).parents[1] / "data" / "sample" / "routes"
MADRID = (40.4168, -3.7038)
VALENCIA = (39.4699, -0.3763)
# A straight run east along latitude 40: one vertex at each end and one in the middle.
ORIGIN, DESTINATION = (40.0, -3.0), (40.0, -2.0)


def osrm_route():
    return {
        "distance": 90000.0,
        "duration": 3600.0,
        "geometry": {"type": "LineString", "coordinates": [[-3.0, 40.0], [-2.5, 40.0], [-2.0, 40.0]]},
        "legs": [{"annotation": {"duration": [1200.0, 2400.0]}}],
    }


def client(*responses):
    return OSRMClient("https://osrm.test", session=FakeSession(*responses), limiter=None)


def ok(route=None):
    return FakeResponse(payload={"code": "Ok", "routes": [route or osrm_route()]})


def test_client_sends_longitude_first():
    c = client(ok())
    c.route(ORIGIN, DESTINATION)
    url, params = c._session.calls[0]
    assert url == "https://osrm.test/route/v1/driving/-3.00000,40.00000;-2.00000,40.00000"
    assert params == {"overview": "full", "geometries": "geojson", "annotations": "duration"}
    assert c._session.last_headers == {"User-Agent": "road-trip-timmy"}


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (FakeResponse(400, {"code": "NoRoute"}), NotFoundError),
        (FakeResponse(400, {"code": "NoSegment"}), NotFoundError),
        (FakeResponse(400, {"code": "InvalidQuery"}), APIError),
        (FakeResponse(400, bad_json=True), APIError),
        (FakeResponse(200, {"code": "Ok", "routes": []}), ServerError),
    ],
)
def test_client_errors(response, error):
    with pytest.raises(error):
        client(response).route(ORIGIN, DESTINATION)


def test_route_points_are_evenly_spaced_and_end_at_the_destination(tmp_path):
    route = get_route(ORIGIN, DESTINATION, client(ok()), tmp_path, spacing_km=20)
    assert (route.distance_km, route.duration_min) == (90, 60)
    assert route.points["km_from_start"].to_list() == pytest.approx([0, 20, 40, 60, 80, 90])
    assert route.points["lon"][0] == -3.0
    assert route.points["lon"][-1] == -2.0
    # 45 km (halfway) takes 20 minutes; the second half is slower.
    assert route.points["min_from_start"][1] == pytest.approx(20 * 20 / 45)
    assert route.points["min_from_start"][-1] == pytest.approx(60)


def test_route_is_fetched_once(tmp_path):
    c = client(ok())
    get_route(ORIGIN, DESTINATION, c, tmp_path)
    get_route(ORIGIN, DESTINATION, c, tmp_path)
    assert len(c._session.calls) == 1


@pytest.mark.parametrize("point", [(28.1, -15.4), (-3.7, 40.4), (float("nan"), 0.0)])
def test_points_outside_mainland_spain_are_rejected(point, tmp_path):
    with pytest.raises(ValueError, match="mainland Spain"):
        get_route(point, DESTINATION, client(ok()), tmp_path)


@pytest.mark.parametrize(
    "broken",
    [
        {"distance": 1},
        {k: v for k, v in osrm_route().items() if k != "duration"},
        {**osrm_route(), "legs": [{"annotation": {"duration": [1.0]}}]},
    ],
)
def test_unreadable_route_is_a_server_error(broken, tmp_path):
    with pytest.raises(ServerError):
        get_route(ORIGIN, DESTINATION, client(ok(broken)), tmp_path)
    assert not list(tmp_path.iterdir())  # nothing bad is cached


def test_corrupt_cache_file_is_fetched_again(tmp_path):
    get_route(ORIGIN, DESTINATION, client(ok()), tmp_path)
    next(tmp_path.glob("*.json")).write_text("", encoding="utf-8")
    c = client(ok())
    assert get_route(ORIGIN, DESTINATION, c, tmp_path).distance_km == 90
    assert len(c._session.calls) == 1


def test_minutes_end_on_the_total_duration_including_turn_delays(tmp_path):
    route = get_route(ORIGIN, DESTINATION, client(ok({**osrm_route(), "duration": 3960.0})), tmp_path)
    assert route.points["min_from_start"][-1] == pytest.approx(route.duration_min)


def test_spacing_must_be_positive():
    with pytest.raises(ValueError, match="spacing_km"):
        resample(pl.DataFrame(), 0)


def test_corridor_keeps_near_stations_in_driving_order(tmp_path):
    route = get_route(ORIGIN, DESTINATION, client(ok()), tmp_path)
    stations = pl.DataFrame(
        {
            "station_id": ["late", "far", "early", "behind_start", "no_coords"],
            "lat": [40.02, 40.2, 39.99, 40.0, None],
            "lon": [-2.2, -2.5, -2.8, -3.2, None],
            "price_eur_l": [1.5, 1.0, 1.6, 1.4, 1.3],
        }
    )
    out = stations_along(route.points, stations, max_off_km=5)
    assert out["station_id"].to_list() == ["early", "late"]
    assert out["price_eur_l"].to_list() == [1.6, 1.5]
    assert out["off_route_km"].to_list() == pytest.approx([1.11, 2.22], abs=0.05)
    assert out["detour_km"].to_list() == pytest.approx((2 * 1.3 * out["off_route_km"]).to_list())
    assert out["km_along"][0] == pytest.approx(18, abs=1)
    assert out["min_along"].is_sorted()


def test_corridor_with_no_station_nearby_is_empty_but_typed(tmp_path):
    route = get_route(ORIGIN, DESTINATION, client(ok()), tmp_path)
    stations = pl.DataFrame({"station_id": ["x"], "lat": [43.0], "lon": [-8.0]})
    out = stations_along(route.points, stations)
    assert out.is_empty()
    assert {"km_along", "min_along", "off_route_km", "detour_km"} <= set(out.columns)


def test_sample_route_loads_without_the_network():
    cached = json.loads(next(SAMPLE_DIR.glob("*.json")).read_text(encoding="utf-8"))
    route = get_route(MADRID, VALENCIA, client(FakeResponse(503)), SAMPLE_DIR)
    assert route.distance_km == pytest.approx(cached["distance"] / 1000)
    assert 300 < route.distance_km < 420
    assert route.points["km_from_start"].is_sorted()
    assert route.points["min_from_start"].is_sorted()
