import polars as pl
import pytest

from road_trip_timmy.geo import haversine_km, with_distance_along


def test_haversine_madrid_to_valencia():
    df = pl.DataFrame({"lat1": [40.4168], "lon1": [-3.7038], "lat2": [39.4699], "lon2": [-0.3763]})
    km = df.select(haversine_km(pl.col("lat1"), pl.col("lon1"), pl.col("lat2"), pl.col("lon2"))).item()
    assert km == pytest.approx(302, abs=3)


def test_haversine_same_point_is_zero():
    df = pl.DataFrame({"lat": [41.0], "lon": [2.0]})
    assert df.select(haversine_km(pl.col("lat"), pl.col("lon"), pl.col("lat"), pl.col("lon"))).item() == 0.0


def test_distance_along_route_is_cumulative():
    route = pl.DataFrame({"lat": [40.0, 40.0, 40.0], "lon": [0.0, 1.0, 2.0]})
    out = with_distance_along(route)
    assert out["seg_km"][0] == 0.0
    assert out["km_from_start"].is_sorted()
    assert out["km_from_start"][2] == pytest.approx(2 * out["seg_km"][1])
