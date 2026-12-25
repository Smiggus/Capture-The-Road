import itertools
import random

import polars as pl
import pytest

from road_trip_timmy.optimizer import (
    InfeasibleTripError,
    Trip,
    compare,
    plan_cheapest,
    plan_cheapest_in_range,
    plan_fill_at_quarter,
)
from road_trip_timmy.vehicles import Car

# 40 L tank, 10 L/100 km: 0.1 L per km, 400 km on a full tank.
CAR = Car("test car", "Gasoleo A", tank_l=40, l_per_100km=10)


def stations(*rows):
    """Stations from (km_along, price) or (km_along, price, detour_km) tuples, named s0, s1, ..."""
    rows = [(*row, 0.0)[:3] for row in rows]
    return pl.DataFrame(
        {
            "station_id": [f"s{i}" for i in range(len(rows))],
            "km_along": [float(km) for km, _, _ in rows],
            "min_along": [km * 0.8 for km, _, _ in rows],
            "detour_km": [float(detour) for _, _, detour in rows],
            "price_eur_l": [float(price) for _, price, _ in rows],
        }
    )


# Four stations on a 500 km trip, starting with 10 L (100 km): the first one must be used.
SPREAD = stations((50, 1.50), (200, 1.20), (350, 1.60), (400, 1.40))
SPREAD_TRIP = Trip(CAR, distance_km=500, start_fuel_l=10, reserve_l=0)


def check_plan(plan, trip):
    """Replay a plan: fuel never below the reserve or above the tank, and the reported numbers add up."""
    fuel, km, detour = trip.start_fuel_l, 0.0, 0.0
    for stop in plan.stops.iter_rows(named=True):
        fuel -= trip.l_per_km * (stop["km_along"] - km + (detour + stop["detour_km"]) / 2)
        assert fuel >= trip.reserve_l - 1e-6
        assert stop["tank_arrival_l"] == pytest.approx(fuel, abs=1e-6)
        fuel += stop["litres"]
        assert fuel <= trip.car.tank_l + 1e-6
        assert stop["cost_eur"] == pytest.approx(stop["litres"] * stop["price_eur_l"])
        km, detour = stop["km_along"], stop["detour_km"]
    fuel -= trip.l_per_km * (trip.distance_km - km + detour / 2)
    assert fuel >= trip.reserve_l - 1e-6
    assert plan.fuel_left_l == pytest.approx(fuel, abs=1e-6)


def test_cheapest_buys_just_enough_before_a_cheaper_station_and_the_rest_there():
    plan = plan_cheapest(SPREAD_TRIP, SPREAD)
    assert plan.stops["station_id"].to_list() == ["s0", "s1"]
    assert plan.stops["litres"].to_list() == pytest.approx([10, 30])
    assert plan.spent_eur == pytest.approx(10 * 1.50 + 30 * 1.20)
    assert plan.fuel_left_l == pytest.approx(0)
    check_plan(plan, SPREAD_TRIP)


def test_cheapest_in_range_fills_up_each_time():
    plan = plan_cheapest_in_range(SPREAD_TRIP, SPREAD)
    assert plan.stops["station_id"].to_list() == ["s0", "s1"]
    assert plan.stops["litres"].to_list() == pytest.approx([35, 15])
    assert plan.fuel_left_l == pytest.approx(10)
    check_plan(plan, SPREAD_TRIP)


def test_fill_at_quarter_stops_when_the_gauge_reads_a_quarter():
    plan = plan_fill_at_quarter(SPREAD_TRIP, SPREAD)
    # 5 L left at km 50, then exactly a quarter (10 L) at km 350.
    assert plan.stops["station_id"].to_list() == ["s0", "s2"]
    assert plan.stops["litres"].to_list() == pytest.approx([35, 30])
    assert plan.fuel_left_l == pytest.approx(25)
    check_plan(plan, SPREAD_TRIP)


def test_fill_at_quarter_stops_early_when_the_next_station_is_out_of_reach():
    trip = Trip(CAR, distance_km=600, start_fuel_l=40, reserve_l=0)
    plan = plan_fill_at_quarter(trip, stations((100, 1.5), (450, 1.5)))
    # 30 L at km 100 is above a quarter, but km 450 needs 45 L: last chance to stop.
    assert plan.stops["station_id"].to_list() == ["s0", "s1"]
    check_plan(plan, trip)


def test_compare_credits_fuel_left_at_the_cheapest_price():
    summary = compare(SPREAD_TRIP, SPREAD).summary
    assert summary["strategy"].to_list() == ["cheapest", "cheapest_in_range", "fill_at_quarter"]
    assert summary["spent_eur"].to_list() == pytest.approx([51.0, 70.5, 100.5])
    # Fuel left is worth 1.20 a litre, the cheapest price on the route.
    assert summary["trip_cost_eur"].to_list() == pytest.approx([51.0, 58.5, 70.5])
    assert summary["saving_eur"].to_list() == pytest.approx([0.0, 7.5, 19.5])


def test_no_stop_when_the_tank_already_reaches_the_destination():
    trip = Trip(CAR, distance_km=80, start_fuel_l=20, reserve_l=5)
    comparison = compare(trip, stations((40, 1.1)))
    assert comparison.cheapest.stops.height == 0
    assert comparison.cheapest.fuel_left_l == pytest.approx(12)
    assert comparison.summary["saving_eur"][0] == 0


def test_a_long_detour_is_not_worth_a_cent_less():
    # Same km; the second is 0.01 cheaper but 10 km there and back, which costs 1 L.
    trip = Trip(CAR, distance_km=300, start_fuel_l=10, reserve_l=0)
    plan = plan_cheapest(trip, stations((50, 1.30), (50, 1.29, 10)))
    assert plan.stops["station_id"].to_list() == ["s0"]
    assert plan.spent_eur == pytest.approx(20 * 1.30)


def test_the_reserve_is_kept_at_every_stop_and_at_the_end():
    trip = Trip(CAR, distance_km=500, start_fuel_l=15, reserve_l=5)
    plan = plan_cheapest(trip, SPREAD)
    assert plan.fuel_left_l == pytest.approx(5)
    assert plan.stops["tank_arrival_l"].min() >= 5 - 1e-9
    check_plan(plan, trip)


def test_a_gap_longer_than_a_tank_is_infeasible_for_every_strategy():
    trip = Trip(CAR, distance_km=900, start_fuel_l=40, reserve_l=0)
    gap = stations((100, 1.4), (600, 1.4))
    for strategy in (plan_cheapest, plan_cheapest_in_range, plan_fill_at_quarter):
        with pytest.raises(InfeasibleTripError):
            strategy(trip, gap)
    with pytest.raises(InfeasibleTripError):
        compare(trip, gap)


def test_a_baseline_that_cannot_finish_is_left_empty_in_the_summary():
    # The quarter-tank driver passes km 290 (11 L left) and stops at km 305, 30 km off the road.
    # From there a full tank no longer reaches the destination; from km 290 it does.
    trip = Trip(CAR, distance_km=685, start_fuel_l=40, reserve_l=0)
    comparison = compare(trip, stations((290, 1.5), (305, 1.4, 60)))
    assert comparison.cheapest.stops["station_id"].to_list() == ["s0"]
    assert comparison.plans["fill_at_quarter"] is None
    row = comparison.summary.filter(pl.col("strategy") == "fill_at_quarter")
    assert row["spent_eur"].is_null().all()


def test_stations_without_a_price_or_past_the_end_are_ignored():
    trip = Trip(CAR, distance_km=300, start_fuel_l=10, reserve_l=0)
    frame = stations((50, 1.3), (60, 1.0), (350, 0.5)).with_columns(
        pl.when(pl.col("station_id") == "s1").then(None).otherwise(pl.col("price_eur_l")).alias("price_eur_l")
    )
    assert plan_cheapest(trip, frame).stops["station_id"].to_list() == ["s0"]


def test_missing_columns_are_named():
    with pytest.raises(ValueError, match="price_eur_l"):
        plan_cheapest(SPREAD_TRIP, SPREAD.drop("price_eur_l"))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"distance_km": 0, "start_fuel_l": 10, "reserve_l": 0},
        {"distance_km": 100, "start_fuel_l": 10, "reserve_l": 40},
        {"distance_km": 100, "start_fuel_l": 3, "reserve_l": 5},
        {"distance_km": 100, "start_fuel_l": 50, "reserve_l": 5},
    ],
)
def test_trip_rejects_impossible_inputs(kwargs):
    with pytest.raises(ValueError):
        Trip(CAR, **kwargs)


def fixed_stops_cost(trip, stops):
    """Cheapest cost when every one of ``stops`` (km, detour, price) is visited, or None if it cannot finish.

    Independent greedy: at each stop, buy just enough to reach the next cheaper stop if it is within a tank,
    else enough to finish if that is within a tank, else fill up.
    """
    full, nodes = trip.usable_l, [(0.0, 0.0, None), *stops, (trip.distance_km, 0.0, None)]
    legs = [trip.l_per_km * (b[0] - a[0] + (a[1] + b[1]) / 2) for a, b in itertools.pairwise(nodes)]
    fuel, cost = trip.start_usable_l, 0.0
    for i in range(1, len(nodes) - 1):
        fuel -= legs[i - 1]
        if fuel < -1e-9:
            return None
        ahead = [j for j in range(i + 1, len(nodes) - 1) if nodes[j][2] < nodes[i][2]] + [len(nodes) - 1]
        need = sum(legs[i : ahead[0]])
        if need > full:
            need = sum(legs[i:]) if sum(legs[i:]) <= full else full
        buy = max(need - fuel, 0.0)
        fuel, cost = fuel + buy, cost + buy * nodes[i][2]
    return cost if fuel - legs[-1] >= -1e-9 else None


@pytest.mark.parametrize("seed", range(60))
def test_cheapest_matches_brute_force_and_beats_the_baselines(seed):
    rng = random.Random(seed)  # noqa: S311 - test data, not security
    trip = Trip(
        CAR, distance_km=rng.uniform(150, 900), start_fuel_l=rng.uniform(5, 40), reserve_l=rng.choice([0, 3, 5])
    )
    rows = sorted(
        (rng.uniform(0, trip.distance_km), round(rng.uniform(1.3, 1.7), 3), rng.choice([0, 0, 1, 4]))
        for _ in range(rng.randint(0, 6))
    )
    frame = stations(*rows)
    options = [(km, detour, price) for km, price, detour in rows]
    costs = [
        cost
        for size in range(len(options) + 1)
        for chosen in itertools.combinations(options, size)
        if (cost := fixed_stops_cost(trip, list(chosen))) is not None
    ]
    if not costs:
        with pytest.raises(InfeasibleTripError):
            plan_cheapest(trip, frame)
        return
    comparison = compare(trip, frame)
    assert comparison.cheapest.spent_eur == pytest.approx(min(costs))
    for plan in comparison.plans.values():
        if plan is not None:
            check_plan(plan, trip)
    assert comparison.summary["saving_eur"].drop_nulls().min() >= -1e-6
