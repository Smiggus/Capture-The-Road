"""The cheapest set of fuel stops for a trip, by dynamic programming over the stations on the route.

The tank is followed through the total litres bought so far, in steps of a quarter litre. At each
station you either drive past or buy up to the tank's capacity; the cost of buying is the fuel
plus the fuel burned on the detour plus a small fixed penalty per stop. Because the state is
"total litres bought", the level at any station is exact, with no rounding that builds up.
Everything runs in plain Python over a few hundred stations.
"""

import math
from dataclasses import dataclass

import polars as pl

QUANTUM_L = 0.25
EPS = 1e-9
STOP_PENALTY_EUR = 0.5  # keeps the plan from splitting a purchase over stations for a cent

PLAN_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "stop_no": pl.Int64,
    "station_id": pl.String,
    "brand": pl.String,
    "lat": pl.Float64,
    "lon": pl.Float64,
    "km_along": pl.Float64,
    "min_along": pl.Float64,
    "price_eur_l": pl.Float64,
    "litres": pl.Float64,
    "cost_eur": pl.Float64,
    "detour_km": pl.Float64,
    "detour_cost_eur": pl.Float64,
    "tank_arrival_l": pl.Float64,
    "tank_after_l": pl.Float64,
}


@dataclass(frozen=True)
class Plan:
    """Stops for one trip. Costs are what the driver pays, detour fuel included."""

    stops: pl.DataFrame
    total_cost_eur: float
    litres: float
    arrival_l: float


def check_inputs(distance_km: float, tank_l: float, l_per_100km: float, start_l: float, reserve_l: float) -> None:
    """Reject numbers that cannot describe a trip.

    Raises:
        ValueError: Something is not positive, or the start level is outside the reserve and the tank.
    """
    if distance_km <= 0 or tank_l <= 0 or l_per_100km <= 0:
        raise ValueError("Distance, tank size and consumption must be positive.")
    if not reserve_l <= start_l <= tank_l:
        raise ValueError("The starting fuel must be between the reserve and the tank size.")


def candidate_columns(candidates: pl.DataFrame, distance_km: float) -> pl.DataFrame:
    """Stations with a price on the way, in driving order."""
    return (
        candidates.filter(pl.col("price_eur_l").is_not_null() & (pl.col("km_along") <= distance_km))
        .with_columns(pl.col("brand").fill_null(""))
        .sort("km_along", "station_id")
    )


def to_plan(
    candidates: pl.DataFrame, picks: list[tuple[int, float]], distance_km: float, l_per_100km: float, start_l: float
) -> Plan:
    """Turn (row index, litres) picks into a plan, following the tank from stop to stop."""
    per_km = l_per_100km / 100
    rows, level, x = [], start_l, 0.0
    for number, (index, litres) in enumerate(picks, start=1):
        row = candidates.row(index, named=True)
        level -= per_km * (row["km_along"] - x)
        x = row["km_along"]
        rows.append(
            {
                "stop_no": number,
                **{k: row[k] for k in ("station_id", "brand", "lat", "lon", "km_along", "min_along")},
                "price_eur_l": row["price_eur_l"],
                "litres": litres,
                "cost_eur": litres * row["price_eur_l"],
                "detour_km": row["detour_km"],
                "detour_cost_eur": row["detour_km"] * per_km * row["price_eur_l"],
                "tank_arrival_l": level,
                "tank_after_l": level + litres,
            }
        )
        level += litres
    stops = pl.DataFrame(rows, schema=PLAN_SCHEMA)
    total = stops.select((pl.col("cost_eur") + pl.col("detour_cost_eur")).sum()).item()
    return Plan(stops, float(total), float(stops["litres"].sum()), level - per_km * (distance_km - x))


def plan_stops(
    candidates: pl.DataFrame,
    distance_km: float,
    tank_l: float,
    l_per_100km: float,
    start_l: float,
    reserve_l: float,
    stop_penalty_eur: float = STOP_PENALTY_EUR,
) -> Plan | None:
    """The cheapest stops that get the car to the end without dipping under the reserve.

    Args:
        candidates: Stations along the route with ``station_id``, ``brand``, ``lat``, ``lon``,
            ``km_along``, ``min_along``, ``price_eur_l`` and ``detour_km`` (see ``routing.stations_along``).
        distance_km: Length of the trip.
        tank_l: Tank size in litres.
        l_per_100km: Consumption.
        start_l: Fuel in the tank at the start.
        reserve_l: Fuel that must still be in the tank at every station and at the end. Detour fuel is
            priced but not taken from the tank, so keep the reserve a couple of litres above empty.
        stop_penalty_eur: Fixed cost charged for each stop when comparing plans (not reported).

    Returns:
        The plan, or None when the stations are too far apart to reach the end.

    Raises:
        ValueError: The numbers cannot describe a trip.
    """
    check_inputs(distance_km, tank_l, l_per_100km, start_l, reserve_l)
    stations = candidate_columns(candidates, distance_km)
    per_km = l_per_100km / 100
    picks = _cheapest_picks(stations, distance_km, tank_l, per_km, start_l, reserve_l, stop_penalty_eur)
    if picks is None:
        return None
    if picks:
        # The steps overshoot by a fraction of a litre: take that off the last purchase, which cannot affect any stop.
        surplus = start_l + sum(litres for _, litres in picks) - per_km * distance_km - reserve_l
        index, litres = picks[-1]
        picks[-1] = (index, litres - min(max(surplus, 0.0), litres))
        picks = [pick for pick in picks if pick[1] > EPS]
    return to_plan(stations, picks, distance_km, l_per_100km, start_l)


def _cheapest_picks(
    stations: pl.DataFrame,
    distance_km: float,
    tank_l: float,
    per_km: float,
    start_l: float,
    reserve_l: float,
    stop_penalty_eur: float,
) -> list[tuple[int, float]] | None:
    km, price, detour = (stations[c].to_list() for c in ("km_along", "price_eur_l", "detour_km"))
    units = math.ceil((tank_l + per_km * distance_km - start_l) / QUANTUM_L) + 1
    cost = [math.inf] * (units + 1)  # cost[u]: cheapest way to have bought u * QUANTUM_L litres so far
    cost[0] = 0.0
    chosen: list[list[int]] = []
    for i, x in enumerate(km):
        arrival = start_l - per_km * x  # tank level at this station when nothing has been bought
        cost = [c if arrival + u * QUANTUM_L >= reserve_l - EPS else math.inf for u, c in enumerate(cost)]
        top = min(units, math.floor((tank_l - arrival) / QUANTUM_L + EPS))  # most units the tank can hold here
        step = price[i] * QUANTUM_L
        fixed = stop_penalty_eur + detour[i] * per_km * price[i]
        after, came_from = cost[:], [-1] * (units + 1)
        best, best_from = math.inf, -1  # cheapest cost[u] - step * u over the units below this one
        for u in range(units + 1):
            if u <= top and best < math.inf and fixed + step * u + best < after[u] - EPS:
                after[u], came_from[u] = fixed + step * u + best, best_from
            if cost[u] < math.inf and cost[u] - step * u < best:
                best, best_from = cost[u] - step * u, u
        cost = after
        chosen.append(came_from)
    ends = [
        u
        for u in range(units + 1)
        if cost[u] < math.inf and start_l + u * QUANTUM_L - per_km * distance_km >= reserve_l - EPS
    ]
    if not ends:
        return None
    u = min(ends, key=lambda unit: (cost[unit], unit))
    picks = []
    for i in range(len(km) - 1, -1, -1):
        before = chosen[i][u]
        if before >= 0:
            picks.append((i, (u - before) * QUANTUM_L))
            u = before
    return picks[::-1]
