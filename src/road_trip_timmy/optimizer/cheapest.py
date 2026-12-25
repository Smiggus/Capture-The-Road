"""The cheapest plan: dynamic programming over the stations along the route.

Two exchange arguments keep the search small (Khuller, Malekian and Mestre, "To fill or not to fill", 2011).
If the next stop is no cheaper than this one, fill the tank here: anything bought there could have been bought
here for less. If the next stop is cheaper, buy just enough to reach it. So a car only ever arrives with an
empty usable tank, a full tank less the last leg, or what it started with, and only those states are tracked.
Detours are part of each leg, so stopping somewhere off the motorway costs the fuel to get there and back.
"""

from bisect import bisect_right
from dataclasses import dataclass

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


@dataclass(frozen=True)
class _State:
    """Cheapest way found to arrive at a node with a given amount of fuel."""

    cost: float
    prev: int | None  # node the car came from; None for the origin
    prev_fuel: float  # usable litres it arrived there with: a key of that node's states
    litres: float  # bought there


States = dict[float, _State]


def plan_cheapest(trip: Trip, stations: pl.DataFrame) -> Plan:
    """The plan that spends least on fuel, ending at the destination with the reserve.

    Args:
        trip: Car, distance, starting fuel and reserve.
        stations: Stations along the route with prices; see ``trip.candidates``.

    Raises:
        InfeasibleTripError: No plan reaches the destination without going below the reserve.
    """
    cands = candidates(stations, trip)
    states = _search(cands)
    arrivals = states[cands.end]
    if not arrivals:
        raise InfeasibleTripError("No refuelling plan reaches the destination without going below the reserve.")
    fuel_left = min(arrivals, key=lambda fuel: arrivals[fuel].cost)
    return make_plan("cheapest", cands, _walk_back(states, cands.end, fuel_left), fuel_left)


def _offer(states: States, fuel: float, state: _State) -> None:
    key = round(max(fuel, 0.0), 9)
    if key not in states or state.cost < states[key].cost:
        states[key] = state


def _search(cands: Candidates) -> list[States]:
    """Cheapest arrival states at every node, the destination last."""
    states: list[States] = [{} for _ in range(cands.end + 1)]
    start = cands.trip.start_usable_l
    for node in range(cands.end + 1):
        leg = cands.litres(START, node)
        if leg <= start + EPS:
            _offer(states[node], start - leg, _State(0.0, None, 0.0, 0.0))
    for node in range(cands.end):
        if states[node]:
            _expand(cands, states, node)
    return states


def _best_below(fuels: list[float], here: States, price: float) -> list[float]:
    """For each prefix of the sorted arrival fuels, the one that makes "buy up to a level" cheapest."""
    best: list[float] = []
    for fuel in fuels:
        if not best or here[fuel].cost - fuel * price < here[best[-1]].cost - best[-1] * price:
            best.append(fuel)
        else:
            best.append(best[-1])
    return best


def _expand(cands: Candidates, states: list[States], u: int) -> None:
    """Offer every node after station ``u`` the cheapest way to get there from ``u``."""
    here, price, full = states[u], cands.price[u], cands.trip.usable_l
    fuels = sorted(here)
    fill_from = min(fuels, key=lambda fuel: here[fuel].cost + (full - fuel) * price)
    fill = _State(here[fill_from].cost + (full - fill_from) * price, u, fill_from, full - fill_from)
    best_below = _best_below(fuels, here, price)
    for v in range(u + 1, cands.end + 1):
        if cands.trip.l_per_km * (cands.km_at(v) - cands.km[u]) > full + EPS:
            break  # out of range, and so is everything further on
        leg = cands.litres(u, v)
        if leg > full + EPS:
            continue  # this one's detour puts it out of range
        if v < cands.end and price <= cands.price[v]:
            _offer(states[v], full - leg, fill)
            continue
        k = bisect_right(fuels, leg + EPS)
        if k:  # some arrival leaves something to buy; otherwise stopping at u is pointless
            fuel = best_below[k - 1]
            litres = max(leg - fuel, 0.0)
            _offer(states[v], 0.0, _State(here[fuel].cost + litres * price, u, fuel, litres))


def _walk_back(states: list[States], node: int, fuel: float) -> list[Visit]:
    """The stops of the plan that ends in ``states[node][fuel]``, in driving order."""
    visits: list[Visit] = []
    state = states[node][fuel]
    while state.prev is not None:
        visits.append(Visit(state.prev, state.prev_fuel, state.litres))
        state = states[state.prev][state.prev_fuel]
    return visits[::-1]
