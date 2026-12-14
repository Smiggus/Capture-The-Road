"""Geodesic helpers written as Polars expressions."""

import polars as pl

EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: pl.Expr, lon1: pl.Expr, lat2: pl.Expr, lon2: pl.Expr) -> pl.Expr:
    """Great-circle distance in km between two points given in degrees."""
    lat1, lon1, lat2, lon2 = (x.radians() for x in (lat1, lon1, lat2, lon2))
    a = ((lat2 - lat1) / 2).sin() ** 2 + lat1.cos() * lat2.cos() * ((lon2 - lon1) / 2).sin() ** 2
    return 2 * EARTH_RADIUS_KM * a.sqrt().arcsin()


def with_distance_along(route: pl.DataFrame) -> pl.DataFrame:
    """Add segment length and cumulative km from the start to an ordered frame of lat/lon points."""
    return route.with_columns(
        seg_km=haversine_km(pl.col("lat").shift(), pl.col("lon").shift(), pl.col("lat"), pl.col("lon")).fill_null(0.0)
    ).with_columns(km_from_start=pl.col("seg_km").cum_sum())
