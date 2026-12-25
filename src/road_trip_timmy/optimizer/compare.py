"""Run the cheapest plan and the baselines on one trip and price them on equal terms."""

from collections.abc import Callable
from dataclasses import dataclass

import polars as pl

from road_trip_timmy.optimizer.baselines import plan_cheapest_in_range, plan_fill_at_quarter
from road_trip_timmy.optimizer.cheapest import plan_cheapest
from road_trip_timmy.optimizer.trip import InfeasibleTripError, Plan, Trip, candidates

BASELINES: dict[str, Callable[[Trip, pl.DataFrame], Plan]] = {
    "cheapest_in_range": plan_cheapest_in_range,
    "fill_at_quarter": plan_fill_at_quarter,
}

SUMMARY_SCHEMA = {
    "strategy": pl.String,
    "stops": pl.Int64,
    "litres": pl.Float64,
    "spent_eur": pl.Float64,
    "fuel_left_l": pl.Float64,
}


@dataclass(frozen=True)
class Comparison:
    """Every strategy's plan (None when it cannot finish the trip) and a summary with one row per strategy."""

    plans: dict[str, Plan | None]
    summary: pl.DataFrame

    @property
    def cheapest(self) -> Plan:
        """The cheapest plan, which always exists in a comparison."""
        plan = self.plans["cheapest"]
        if plan is None:  # compare() raises before building a comparison without it
            raise RuntimeError("This comparison has no cheapest plan.")
        return plan


def compare(trip: Trip, stations: pl.DataFrame) -> Comparison:
    """The cheapest plan and the baselines, with what the cheapest plan saves against each.

    Plans end with different amounts in the tank, so fuel left above the reserve is credited at the
    cheapest price on the route: ``trip_cost_eur = spent_eur - (fuel_left_l - reserve) * cheapest price``.
    Buying more than needed never pays under that rule. ``saving_eur`` is a strategy's ``trip_cost_eur``
    less the cheapest plan's.

    Raises:
        InfeasibleTripError: Not even the cheapest plan reaches the destination.
    """
    plans: dict[str, Plan | None] = {"cheapest": plan_cheapest(trip, stations)}
    for name, strategy in BASELINES.items():
        try:
            plans[name] = strategy(trip, stations)
        except InfeasibleTripError:
            plans[name] = None
    floor = candidates(stations, trip).frame["price_eur_l"].min()
    rows = [
        {"strategy": name}
        | (
            {}
            if plan is None
            else {
                "stops": plan.stops.height,
                "litres": plan.litres,
                "spent_eur": plan.spent_eur,
                "fuel_left_l": plan.fuel_left_l,
            }
        )
        for name, plan in plans.items()
    ]
    summary = (
        pl.DataFrame(rows, schema=SUMMARY_SCHEMA)
        .with_columns(
            trip_cost_eur=pl.col("spent_eur")
            - (pl.col("fuel_left_l") - trip.reserve_l) * pl.lit(floor or 0.0, pl.Float64)
        )
        .with_columns(saving_eur=pl.col("trip_cost_eur") - pl.col("trip_cost_eur").first())
    )
    return Comparison(plans, summary)
