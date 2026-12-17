"""Two ways a driver refuels without a plan, to show what the plan saves.

Both drive until they need fuel to reach the end, pick a station by a simple rule, and buy there
either enough to finish or as much as the tank takes (never fuel left over at the end).
"""

from collections.abc import Callable

import polars as pl

from road_trip_timmy.optimizer.plan import (
    EPS,
    Plan,
    candidate_columns,
    check_inputs,
    to_plan,
)

LOW_TANK_SHARE = 0.25

# (km of the car, fuel level, km still drivable above the reserve, km and price of every station ahead)
# -> index into those lists, or None when nothing can be reached
Chooser = Callable[[float, float, float, list[float], list[float]], int | None]


def _cheapest_in_reach(position: float, level: float, reach: float, km: list[float], price: list[float]) -> int | None:
    """The cheapest station the car can still get to; the farthest one on a tie."""
    del level  # the rule only needs how far the car can still go
    reachable = [i for i in range(len(km)) if km[i] <= position + reach + EPS]
    return min(reachable, key=lambda i: (price[i], -km[i]), default=None)


def _drive(
    stations: pl.DataFrame,
    distance_km: float,
    tank_l: float,
    l_per_100km: float,
    start_l: float,
    reserve_l: float,
    choose: Chooser,
) -> list[tuple[int, float]] | None:
    per_km = l_per_100km / 100
    all_km, all_price = stations["km_along"].to_list(), stations["price_eur_l"].to_list()
    position, level, picks = 0.0, start_l, []
    while level - per_km * (distance_km - position) < reserve_l - EPS:
        ahead = [i for i, x in enumerate(all_km) if x > position + EPS]
        reach = (level - reserve_l) / per_km
        chosen = choose(position, level, reach, [all_km[i] for i in ahead], [all_price[i] for i in ahead])
        if chosen is None:
            return None
        index = ahead[chosen]
        level -= per_km * (all_km[index] - position)
        position = all_km[index]
        needed = reserve_l + per_km * (distance_km - position) - level
        litres = min(needed, tank_l - level)
        picks.append((index, litres))
        level += litres
    return picks


def cheapest_in_reach(
    candidates: pl.DataFrame, distance_km: float, tank_l: float, l_per_100km: float, start_l: float, reserve_l: float
) -> Plan | None:
    """Refuel at the cheapest station the car can still reach, every time it has to. None if stuck."""
    check_inputs(distance_km, tank_l, l_per_100km, start_l, reserve_l)
    stations = candidate_columns(candidates, distance_km)
    picks = _drive(stations, distance_km, tank_l, l_per_100km, start_l, reserve_l, _cheapest_in_reach)
    return None if picks is None else to_plan(stations, picks, distance_km, l_per_100km, start_l)


def fill_at_quarter(
    candidates: pl.DataFrame, distance_km: float, tank_l: float, l_per_100km: float, start_l: float, reserve_l: float
) -> Plan | None:
    """Refuel at the first station once the tank is down to 25%. None if the car would get stuck."""
    check_inputs(distance_km, tank_l, l_per_100km, start_l, reserve_l)
    stations = candidate_columns(candidates, distance_km)
    per_km = l_per_100km / 100

    def choose(position: float, level: float, reach: float, km: list[float], price: list[float]) -> int | None:
        target = position + max(0.0, (level - LOW_TANK_SHARE * tank_l) / per_km)
        within = [i for i, x in enumerate(km) if x <= position + reach + EPS]
        from_target = [i for i in within if km[i] >= target - EPS]
        before_target = [i for i in within if km[i] < target - EPS]
        if from_target:
            return from_target[0]
        return before_target[-1] if before_target else None

    picks = _drive(stations, distance_km, tank_l, l_per_100km, start_l, reserve_l, choose)
    return None if picks is None else to_plan(stations, picks, distance_km, l_per_100km, start_l)
