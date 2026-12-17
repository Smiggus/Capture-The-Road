"""Which stations are close enough to a route to be worth a stop."""

import math

import polars as pl

from road_trip_timmy.geo import haversine_km

KM_PER_DEGREE_LAT = 111.0


def _near_bounding_box(stations: pl.DataFrame, points: pl.DataFrame, margin_km: float) -> pl.DataFrame:
    """Cheap first cut: stations inside the route's bounding box, widened by the margin."""
    lat_min, lat_max, lon_min, lon_max = points.select(
        lat_min=pl.min("lat"), lat_max=pl.max("lat"), lon_min=pl.min("lon"), lon_max=pl.max("lon")
    ).row(0)
    lat_pad = margin_km / KM_PER_DEGREE_LAT
    # A degree of longitude is shortest at the northern edge, so this pad is never too small.
    lon_pad = lat_pad / math.cos(math.radians(lat_max + lat_pad))
    return stations.filter(
        pl.col("lat").is_between(lat_min - lat_pad, lat_max + lat_pad),
        pl.col("lon").is_between(lon_min - lon_pad, lon_max + lon_pad),
    )


def stations_along(
    points: pl.DataFrame,
    stations: pl.DataFrame,
    max_off_km: float = 5.0,
    detour_factor: float = 1.3,
) -> pl.DataFrame:
    """Stations within ``max_off_km`` of the route, in driving order.

    Distances are straight lines to the nearest route point, so with points every 1 km they can
    read up to 0.5 km long.

    Args:
        points: Route points with ``lat``, ``lon``, ``km_from_start`` and ``min_from_start``.
        stations: One row per station with ``station_id``, ``lat`` and ``lon``; other columns are kept.
        max_off_km: Corridor half-width. Stations without coordinates are dropped.
        detour_factor: Road distance divided by straight-line distance, for the detour estimate.

    Returns:
        The matching stations plus ``km_along`` and ``min_along`` (where to leave the route),
        ``off_route_km`` and ``detour_km`` (estimated extra driving, there and back).
    """
    candidates = _near_bounding_box(stations, points, max_off_km)
    route = points.lazy().select(route_lat="lat", route_lon="lon", km_along="km_from_start", min_along="min_from_start")
    nearest = (
        candidates.lazy()
        .select("station_id", "lat", "lon")
        .join(route, how="cross")
        .with_columns(off_route_km=haversine_km(pl.col("lat"), pl.col("lon"), pl.col("route_lat"), pl.col("route_lon")))
        .filter(pl.col("off_route_km") <= max_off_km)
        # Nearest route point per station; on a tie, the earliest one.
        .sort("station_id", "off_route_km", "km_along")
        .unique("station_id", keep="first", maintain_order=True)
        .select("station_id", "km_along", "min_along", "off_route_km")
    )
    return (
        candidates.lazy()
        .join(nearest, on="station_id", how="inner")
        .with_columns(detour_km=2 * detour_factor * pl.col("off_route_km"))
        .sort("km_along", "station_id")
        .collect()
    )
