"""Two simple ways drivers refuel, to measure the cheapest plan against."""

import polars as pl

from road_trip_timmy.optimizer.trip import (
    EPS,
    START,
    Candidates,
    InfeasibleTripError,
    Plan,
    Trip,
    Visit,
    candidates,
    make_plan,
)

# The gauge reading at which the "fill at a quarter tank" driver starts looking for a station.
QUARTER = 0.25


def plan_cheapest_in_range(trip: Trip, stations: pl.DataFrame) -> Plan:
    """Baseline: while the destination is out of reach, fill up at the cheapest station within reach.

    Raises:
        InfeasibleTripError: At some point no station and not the destination is within reach.
    """
    cands = candidates(stations, trip)
    node, fuel = START, trip.start_usable_l
    visits: list[Visit] = []
    while cands.litres(node, cands.end) > fuel + EPS:
        ahead = [v for v in range(node + 1, cands.end) if cands.litres(node, v) <= fuel + EPS]
        if not ahead:
            raise InfeasibleTripError("Filling at the cheapest station in range does not reach the destination.")
        # On equal prices, the one furthest along.
        node, fuel = _fill_up(cands, visits, node, fuel, min(ahead, key=lambda v: (cands.price[v], -cands.km[v])))
    return make_plan("cheapest_in_range", cands, visits, fuel - cands.litres(node, cands.end))


def plan_fill_at_quarter(trip: Trip, stations: pl.DataFrame) -> Plan:
    """Baseline: fill up at the first station once the gauge reads a quarter tank or less.

    The driver also stops earlier when the next station would be out of reach. Stops happen even when the
    destination is close, as a driver following the rule would.

    Raises:
        InfeasibleTripError: The car runs below the reserve before a station or the destination.
    """
    cands = candidates(stations, trip)
    trigger = max(QUARTER * trip.car.tank_l - trip.reserve_l, 0.0)
    node, fuel = START, trip.start_usable_l
    visits: list[Visit] = []
    while (stop := _next_quarter_stop(cands, node, fuel, trigger)) is not None:
        node, fuel = _fill_up(cands, visits, node, fuel, stop)
    left = fuel - cands.litres(node, cands.end)
    if left < -EPS:
        raise InfeasibleTripError("Filling at a quarter tank does not reach the destination.")
    return make_plan("fill_at_quarter", cands, visits, left)


def _fill_up(cands: Candidates, visits: list[Visit], node: int, fuel: float, stop: int) -> tuple[int, float]:
    """Drive from ``node`` to ``stop`` and fill the tank there. Returns the new node and usable fuel."""
    arrival = max(fuel - cands.litres(node, stop), 0.0)
    visits.append(Visit(stop, arrival, cands.trip.usable_l - arrival))
    return stop, cands.trip.usable_l


def _next_quarter_stop(cands: Candidates, node: int, fuel: float, trigger: float) -> int | None:
    """Where the quarter-tank driver stops next, or None when they drive on to the destination."""
    for v in range(node + 1, cands.end):
        if cands.litres(node, v) > fuel + EPS:
            continue  # out of reach, if only because of its detour
        on_road = fuel - cands.trip.l_per_km * (cands.km[v] - cands.km_at(node))
        on_road -= 0.0 if node == START else cands.trip.l_per_km * cands.detour[node] / 2
        if on_road <= trigger + EPS or _last_chance(cands, node, v, fuel):
            return v
    return None


def _last_chance(cands: Candidates, node: int, v: int, fuel: float) -> bool:
    """Whether nothing after station ``v`` can be reached from ``node`` without stopping."""
    return all(cands.litres(node, w) > fuel + EPS for w in range(v + 1, cands.end + 1))
