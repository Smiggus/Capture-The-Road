import polars as pl
import pytest

from road_trip_timmy.optimizer import plan_all, plan_stops
from road_trip_timmy.optimizer.baselines import cheapest_in_reach, fill_at_quarter

# 400 km at 6 L/100 km burns 24 L. Tank 30 L, start with 10 L, never below 2 L.
TRIP = {"distance_km": 400.0, "tank_l": 30.0, "l_per_100km": 6.0, "start_l": 10.0, "reserve_l": 2.0}


def stations(*rows, detour_km=0.0):
    """Stations as (id, km, price)."""
    return pl.DataFrame(
        {
            "station_id": [r[0] for r in rows],
            "brand": [r[0].upper() for r in rows],
            "lat": [40.0] * len(rows),
            "lon": [-3.0 + r[1] / 100 for r in rows],
            "km_along": [float(r[1]) for r in rows],
            "min_along": [r[1] * 0.8 for r in rows],
            "price_eur_l": [float(r[2]) for r in rows],
            "detour_km": [detour_km] * len(rows),
        }
    )


THREE = stations(("a", 100, 1.5), ("b", 200, 1.2), ("c", 300, 1.8))


def test_no_stop_when_the_tank_is_enough():
    plan = plan_stops(THREE, **{**TRIP, "start_l": 30.0})
    assert plan.stops.is_empty()
    assert plan.total_cost_eur == 0
    assert plan.arrival_l == pytest.approx(6.0)


def test_buys_just_enough_early_and_the_rest_where_it_is_cheapest():
    plan = plan_stops(THREE, **TRIP)
    assert plan.stops["station_id"].to_list() == ["a", "b"]
    assert plan.stops["litres"].to_list() == pytest.approx([4.0, 12.0])
    assert plan.total_cost_eur == pytest.approx(4 * 1.5 + 12 * 1.2)
    assert plan.arrival_l == pytest.approx(2.0)  # the reserve, not a drop more fuel than needed
    assert plan.stops["tank_after_l"].max() <= 30.0


def test_the_plan_beats_both_baselines():
    plans = plan_all(THREE, **TRIP)
    cheapest = plans.cheapest.total_cost_eur
    assert plans.fill_at_quarter.total_cost_eur == pytest.approx(24.0)  # all 16 L at the first station it reaches
    assert plans.cheapest_in_reach.total_cost_eur == pytest.approx(24.0)
    assert cheapest < 21


def test_a_detour_makes_a_station_less_attractive():
    near = stations(("a", 100, 1.5), ("b", 200, 1.2), ("c", 300, 1.8))
    far = near.with_columns(detour_km=pl.when(pl.col("station_id") == "b").then(60.0).otherwise(0.0))
    assert plan_stops(near, **TRIP).stops["station_id"].to_list() == ["a", "b"]
    assert plan_stops(far, **TRIP).stops["station_id"].to_list() == ["a"]


def test_no_plan_when_stations_are_too_far_apart():
    gap = stations(("x", 350, 1.4))
    assert plan_stops(gap, **TRIP) is None
    assert cheapest_in_reach(gap, **TRIP) is None
    assert fill_at_quarter(gap, **TRIP) is None


def test_stations_without_a_price_or_past_the_end_are_ignored():
    odd = stations(("a", 100, 1.5), ("b", 200, 1.2)).vstack(
        pl.DataFrame(
            {
                "station_id": ["n", "z"],
                "brand": ["N", "Z"],
                "lat": [40.0, 40.0],
                "lon": [0.0, 0.0],
                "km_along": [150.0, 450.0],
                "min_along": [1.0, 2.0],
                "price_eur_l": [None, 0.5],
                "detour_km": [0.0, 0.0],
            }
        )
    )
    assert plan_stops(odd, **TRIP).stops["station_id"].to_list() == ["a", "b"]


@pytest.mark.parametrize(
    "change",
    [{"start_l": 1.0}, {"start_l": 31.0}, {"distance_km": 0.0}, {"tank_l": 0.0}, {"l_per_100km": -1.0}],
)
def test_impossible_trips_are_rejected(change):
    with pytest.raises(ValueError):
        plan_stops(THREE, **{**TRIP, **change})
    with pytest.raises(ValueError):
        fill_at_quarter(THREE, **{**TRIP, **change})


def test_fill_at_quarter_stops_earlier_when_the_quarter_mark_is_out_of_reach():
    # Quarter of 30 L is 7.5 L: reached at km 41. The only stations are at km 90 (reachable) and km 300.
    cand = stations(("near", 90, 1.7), ("late", 300, 1.1))
    plan = fill_at_quarter(cand, **TRIP)
    assert plan.stops["station_id"].to_list() == ["near"]
    assert plan.arrival_l == pytest.approx(2.0)


def test_the_plan_is_never_dearer_than_either_baseline_on_a_longer_trip():
    rows = [(f"s{km}", km, 1.30 + 0.25 * ((km * 7919) % 100) / 100) for km in range(20, 980, 20)]
    trip = {**TRIP, "distance_km": 1000.0, "start_l": 8.0}
    plans = plan_all(stations(*rows), **trip)
    for baseline in (plans.fill_at_quarter, plans.cheapest_in_reach):
        assert plans.cheapest.total_cost_eur <= baseline.total_cost_eur + 1e-6
    assert plans.cheapest.arrival_l >= trip["reserve_l"] - 1e-6
    assert (plans.cheapest.stops["tank_arrival_l"] >= trip["reserve_l"] - 1e-6).all()


def test_a_plan_is_never_dearer_than_a_baseline():
    stations = pl.DataFrame(
        {
            "station_id": ["a", "b"],
            "brand": ["A", "B"],
            "lat": [40.0, 40.1],
            "lon": [-3.0, -3.1],
            "km_along": [100.0, 200.0],
            "min_along": [60.0, 120.0],
            "price_eur_l": [1.50, 1.499],
            "detour_km": [0.0, 0.0],
        }
    )
    found = plan_all(stations, 300.0, 50.0, 6.0, 12.0, 5.0)
    for other in (found.cheapest_in_reach, found.fill_at_quarter):
        if other is not None and found.cheapest is not None:
            assert found.cheapest.total_cost_eur <= other.total_cost_eur + 1e-9
