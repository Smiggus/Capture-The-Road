"""The cheapest plan next to what a driver would do without one."""

from dataclasses import dataclass

import polars as pl

from road_trip_timmy.optimizer.baselines import cheapest_in_reach, fill_at_quarter
from road_trip_timmy.optimizer.plan import Plan, plan_stops


@dataclass(frozen=True)
class PlanSet:
    """The three plans for one trip. A plan is None when the stations are too far apart to finish."""

    cheapest: Plan | None
    cheapest_in_reach: Plan | None
    fill_at_quarter: Plan | None


def plan_all(
    candidates: pl.DataFrame, distance_km: float, tank_l: float, l_per_100km: float, start_l: float, reserve_l: float
) -> PlanSet:
    """Plan the trip and run both baselines on the same stations.

    Raises:
        ValueError: The numbers cannot describe a trip.
    """
    args = (candidates, distance_km, tank_l, l_per_100km, start_l, reserve_l)
    plan, in_reach, quarter = plan_stops(*args), cheapest_in_reach(*args), fill_at_quarter(*args)
    # The search charges a small penalty per stop, so on a near-tie a baseline can be a cent cheaper.
    options = [p for p in (plan, in_reach, quarter) if p is not None]
    best = min(options, key=lambda p: p.total_cost_eur) if options else None
    return PlanSet(best, in_reach, quarter)
