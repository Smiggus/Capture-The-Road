"""A driving route as a Polars frame of evenly spaced points, cached on disk."""

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

from road_trip_timmy.config import ROUTE_CACHE_DIR
from road_trip_timmy.geo import with_distance_along
from road_trip_timmy.http import ServerError
from road_trip_timmy.routing.client import Coordinate, OSRMClient

# Rough box around mainland Spain, to catch swapped or far-off coordinates. It is not a border check:
# Portugal, Mallorca, southern France and the north African coast also fall inside.
LAT_RANGE = (35.9, 43.9)
LON_RANGE = (-9.4, 3.4)


@dataclass(frozen=True)
class Route:
    """One driving route.

    ``points`` has ``lat``, ``lon``, ``km_from_start`` and ``min_from_start``, ordered from origin to destination.
    """

    points: pl.DataFrame
    distance_km: float
    duration_min: float


def _check_in_area(name: str, point: Coordinate) -> None:
    lat, lon = point
    # Written as "not inside" so that NaN is rejected too.
    if not (LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LON_RANGE[0] <= lon <= LON_RANGE[1]):
        raise ValueError(
            f"The {name} {point} is outside the area around mainland Spain. Give it as (latitude, longitude)."
        )


def _vertex_frame(raw: dict[str, Any]) -> pl.DataFrame:
    """Every vertex of the route, with minutes and km from the start."""
    try:
        lon_lat = raw["geometry"]["coordinates"]
        seconds = [s for leg in raw["legs"] for s in leg["annotation"]["duration"]]
        total_km = raw["distance"] / 1000
        total_min = raw["duration"] / 60
    except (KeyError, TypeError):
        raise ServerError("The route service sent a route we could not read.") from None
    if len(lon_lat) < 2 or len(seconds) != len(lon_lat) - 1:
        raise ServerError("The route service sent a route we could not read.")
    vertices = pl.DataFrame(
        {
            "lat": [pair[1] for pair in lon_lat],
            "lon": [pair[0] for pair in lon_lat],
            "seconds": [0.0, *seconds],
        },
        schema={"lat": pl.Float64, "lon": pl.Float64, "seconds": pl.Float64},
    ).with_columns(min_from_start=pl.col("seconds").cum_sum() / 60)
    measured = with_distance_along(vertices)
    # Stretch both columns so they end on OSRM's totals: straight segments measure slightly shorter
    # than the road, and the per-segment times leave out turn delays.
    length, minutes = measured["km_from_start"][-1], measured["min_from_start"][-1]
    return measured.select(
        "lat",
        "lon",
        pl.col("km_from_start") * (total_km / length if length else 1.0),
        pl.col("min_from_start") * (total_min / minutes if minutes else 1.0),
    )


def resample(vertices: pl.DataFrame, spacing_km: float) -> pl.DataFrame:
    """Points every ``spacing_km`` along the route (plus the destination), linearly interpolated.

    Long straight roads have few vertices and bends have many; even spacing fixes both.
    """
    if spacing_km <= 0:
        raise ValueError("spacing_km must be positive")
    total = vertices["km_from_start"][-1]
    marks = [i * spacing_km for i in range(math.ceil(total / spacing_km))] + [total]
    grid = pl.DataFrame(
        {"km_from_start": marks, "on_grid": True}, schema={"km_from_start": pl.Float64, "on_grid": pl.Boolean}
    )
    return (
        pl.concat([vertices, grid], how="diagonal")
        .sort("km_from_start", maintain_order=True)
        # The destination mark sorts last, where there is nothing to interpolate towards: fill it forward.
        .with_columns(pl.col("lat", "lon", "min_from_start").interpolate_by("km_from_start").forward_fill())
        .filter(pl.col("on_grid"))
        .select("lat", "lon", "km_from_start", "min_from_start")
    )


def _cache_path(cache_dir: Path, origin: Coordinate, destination: Coordinate) -> Path:
    name = "__".join(f"{lat:.5f}_{lon:.5f}" for lat, lon in (origin, destination))
    return cache_dir / f"{name}.json"


def _read_cache(path: Path) -> dict[str, Any] | None:
    """The cached route, or None when there is no readable one."""
    try:
        cached: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return cached


def _write_cache(path: Path, raw: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(raw), encoding="utf-8")
    tmp.replace(path)  # atomic: readers never see a half-written file


def is_cached(origin: Coordinate, destination: Coordinate, cache_dir: Path = ROUTE_CACHE_DIR) -> bool:
    """Whether this route is already in ``cache_dir``."""
    return _cache_path(cache_dir, origin, destination).is_file()


def get_route(
    origin: Coordinate,
    destination: Coordinate,
    client: OSRMClient | None = None,
    cache_dir: Path = ROUTE_CACHE_DIR,
    spacing_km: float = 1.0,
) -> Route:
    """The driving route between two places, from the cache when we already asked for it.

    Args:
        origin: Start as (latitude, longitude).
        destination: End as (latitude, longitude).
        client: OSRM client; a default one is built when the route is not cached.
        cache_dir: Folder holding one JSON file per origin and destination.
        spacing_km: Distance between consecutive points of the returned route.

    Raises:
        ValueError: A point is outside mainland Spain, or the spacing is not positive.
        APIError: The route service failed or found no route.
    """
    _check_in_area("origin", origin)
    _check_in_area("destination", destination)
    path = _cache_path(cache_dir, origin, destination)
    cached = _read_cache(path)
    raw = cached or (client or OSRMClient()).route(origin, destination)
    vertices = _vertex_frame(raw)  # before caching, so a bad answer is never stored
    if cached is None:
        _write_cache(path, raw)
    points = resample(vertices, spacing_km)
    return Route(points, distance_km=raw["distance"] / 1000, duration_min=raw["duration"] / 60)
