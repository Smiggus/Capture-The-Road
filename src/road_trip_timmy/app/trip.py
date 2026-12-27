"""Plan one trip end to end: the route, the stations along it and the plans. No Streamlit in here."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import polars as pl

from road_trip_timmy.config import PRICE_ARCHIVE_DIR, ROUTE_CACHE_DIR, SAMPLE_DIR
from road_trip_timmy.optimizer import Comparison, InfeasibleTripError, Trip, compare
from road_trip_timmy.places import Place
from road_trip_timmy.prices.archive import latest_prices, list_captures
from road_trip_timmy.routing import OSRMClient, Route, get_route, is_cached, stations_along
from road_trip_timmy.vehicles import Car


@dataclass(frozen=True)
class TripResult:
    """Everything the page shows for one trip."""

    route: Route
    candidates: pl.DataFrame
    plans: Comparison | None  # None when no plan reaches the destination above the reserve
    trip: Trip


def load_prices(fuel: str, archive: Path | None = None, sample: Path | None = None) -> tuple[pl.DataFrame, str]:
    """Latest price per station for a fuel, from the live archive or else the sample snapshot kept in the repo.

    Returns:
        The prices (see ``latest_prices``) and a short description of where they came from.

    Raises:
        FileNotFoundError: There are no prices anywhere.
    """
    sources = (
        ("Live capture", archive if archive is not None else PRICE_ARCHIVE_DIR),
        ("Sample snapshot", sample if sample is not None else SAMPLE_DIR / "prices"),
    )
    for label, root in sources:
        if list_captures(root):
            prices = latest_prices(fuel, root)
            if prices.is_empty():
                continue
            moment: datetime = prices.select(pl.col("snapshot_ts").max()).item()
            return prices, f"{label} of {moment:%d %b %Y %H:%M} UTC"
    raise FileNotFoundError("No fuel prices found: the price archive is empty and there is no sample snapshot.")


def route_for(origin: Place, destination: Place, client: OSRMClient | None = None) -> Route:
    """The route, from a cache (ours or the sample routes in the repo) when we have it."""
    for cache in (ROUTE_CACHE_DIR, SAMPLE_DIR / "routes"):
        if is_cached(origin.point, destination.point, cache):
            return get_route(origin.point, destination.point, client, cache)
    return get_route(origin.point, destination.point, client)


def plan_trip(
    origin: Place,
    destination: Place,
    car: Car,
    prices: pl.DataFrame,
    start_fraction: float,
    reserve_l: float,
    max_off_km: float,
    client: OSRMClient | None = None,
) -> TripResult:
    """Route the trip, find the stations near it and plan the stops.

    Args:
        origin: Where the trip starts.
        destination: Where it ends.
        car: Tank size, consumption and fuel.
        prices: Prices for the car's fuel, as returned by ``load_prices``.
        start_fraction: How full the tank is at the start, 0 to 1.
        reserve_l: Fuel that must never run out.
        max_off_km: How far from the route a station may be.
        client: Route client, for tests.

    Raises:
        ValueError: The inputs cannot describe a trip (same place, start below the reserve...).
        APIError: The route service failed.
    """
    route = route_for(origin, destination, client)
    candidates = stations_along(route.points, prices, max_off_km)
    trip = Trip(car, route.distance_km, start_fuel_l=start_fraction * car.tank_l, reserve_l=reserve_l)
    try:
        plans: Comparison | None = compare(trip, candidates)
    except InfeasibleTripError:
        plans = None
    return TripResult(route, candidates, plans, trip)
