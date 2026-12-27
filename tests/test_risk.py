import polars as pl
import pytest

from road_trip_timmy.optimizer import Trip, plan_cheapest
from road_trip_timmy.risk import Uncertainty, simulate
from road_trip_timmy.vehicles import Car

CAR = Car("test car", "Gasoleo A", tank_l=40, l_per_100km=10)
STATIONS = pl.DataFrame(
    {
        "station_id": ["a", "b", "c"],
        "brand": ["A", "B", "C"],
        "km_along": [50.0, 200.0, 350.0],
        "min_along": [40.0, 160.0, 280.0],
        "detour_km": [0.0, 2.0, 0.0],
        "price_eur_l": [1.50, 1.20, 1.60],
    }
)
TRIP = Trip(CAR, distance_km=500, start_fuel_l=10, reserve_l=3)
PLAN = plan_cheapest(TRIP, STATIONS)
CERTAIN = Uncertainty(driving_sd=0, segment_sd=0, temp_sd_c=0, price_sd_eur_l=0)


def test_without_uncertainty_every_simulation_is_the_plan():
    risk = simulate(TRIP, PLAN.stops, sims=50, uncertainty=CERTAIN)
    assert risk.cost_p5_eur == pytest.approx(PLAN.spent_eur)
    assert risk.cost_p95_eur == pytest.approx(PLAN.spent_eur)
    assert risk.planned_cost_eur == pytest.approx(PLAN.spent_eur)
    arrivals = risk.stops["arrival_p50"].to_list()
    assert arrivals == pytest.approx([*PLAN.stops["tank_arrival_l"].to_list(), PLAN.fuel_left_l])
    assert risk.stops["place"].to_list() == ["A", "B", "Destination"]
    # Floats land a hair either side of the reserve, so allow either outcome but nothing in between.
    assert risk.breach_probability in (0.0, 1.0)


def test_a_plan_that_arrives_on_the_reserve_breaches_it_about_half_the_time():
    risk = simulate(TRIP, PLAN.stops, sims=4_000)
    assert 0.4 < risk.breach_probability < 0.65
    assert risk.cost_p5_eur < PLAN.spent_eur < risk.cost_p95_eur


def test_a_bigger_reserve_in_the_plan_lowers_the_risk():
    careful = Trip(CAR, distance_km=500, start_fuel_l=12, reserve_l=3)
    plan = plan_cheapest(Trip(CAR, distance_km=500, start_fuel_l=12, reserve_l=6), STATIONS)
    risk = simulate(careful, plan.stops, sims=4_000)
    # 3 L of buffer on a 30 L leg with 6% driving spread is about 1.6 standard deviations: roughly 5%.
    assert 0.02 < risk.breach_probability < 0.1


def test_cold_and_wind_use_more_fuel():
    still = simulate(TRIP, PLAN.stops, sims=2_000)
    weather = pl.DataFrame({"km": [0.0, 500.0], "temp_c": [-5.0, -5.0], "wind_kmh": [40.0, 40.0]})
    cold = simulate(TRIP, PLAN.stops, conditions=weather, sims=2_000)
    assert cold.stops["arrival_p50"][-1] < still.stops["arrival_p50"][-1] - 1
    assert cold.breach_probability > still.breach_probability


def test_price_drift_alone_spreads_the_cost_by_the_station_volatility():
    only_prices = Uncertainty(driving_sd=0, segment_sd=0, temp_sd_c=0, price_sd_eur_l=0)
    sd = pl.DataFrame({"station_id": ["a", "b"], "price_sd_eur_l": [0.02, 0.05]})
    risk = simulate(TRIP, PLAN.stops, price_sd=sd, sims=20_000, uncertainty=only_prices)
    litres = PLAN.stops["litres"].to_list()
    expected_sd = ((litres[0] * 0.02) ** 2 + (litres[1] * 0.05) ** 2) ** 0.5
    assert risk.cost_p50_eur == pytest.approx(PLAN.spent_eur, abs=0.05)
    assert (risk.cost_p95_eur - risk.cost_p5_eur) == pytest.approx(2 * 1.645 * expected_sd, rel=0.05)


def test_the_same_seed_gives_the_same_result():
    first, again = simulate(TRIP, PLAN.stops, sims=500, seed=3), simulate(TRIP, PLAN.stops, sims=500, seed=3)
    other = simulate(TRIP, PLAN.stops, sims=500, seed=4)
    assert first.cost_p50_eur == again.cost_p50_eur
    assert first.cost_p50_eur != other.cost_p50_eur


def test_fuel_band_runs_along_the_route_and_jumps_at_stops():
    band = simulate(TRIP, PLAN.stops, sims=500).fuel_band
    assert band["km"].min() > 0
    assert band["km"].max() == pytest.approx(500)
    assert (band["fuel_p5"] <= band["fuel_p50"]).all()
    assert (band["fuel_p50"] <= band["fuel_p95"]).all()
    after_first_stop = band.filter(pl.col("leg") == 1)["fuel_p50"][0]
    assert after_first_stop > band.filter(pl.col("leg") == 0)["fuel_p50"][-1]


def test_a_plan_without_stops_costs_nothing():
    trip = Trip(CAR, distance_km=80, start_fuel_l=20, reserve_l=5)
    plan = plan_cheapest(trip, STATIONS)
    risk = simulate(trip, plan.stops, sims=200)
    assert plan.stops.is_empty()
    assert risk.cost_p95_eur == 0
    assert risk.stops["place"].to_list() == ["Destination"]
    assert risk.breach_probability == 0


@pytest.mark.parametrize("kwargs", [{"sims": 0}, {"segment_km": 0}])
def test_bad_sizes_are_rejected(kwargs):
    with pytest.raises(ValueError):
        simulate(TRIP, PLAN.stops, **kwargs)


def test_missing_plan_columns_are_named():
    with pytest.raises(ValueError, match="tank_after_l"):
        simulate(TRIP, PLAN.stops.drop("tank_after_l"))
