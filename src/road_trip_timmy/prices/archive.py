"""Daily Parquet archive of station prices, partitioned by date (hive style).

    data/prices/prices/snapshot_date=2026-12-14/part.parquet
    data/prices/stations/snapshot_date=2026-12-14/part.parquet

Writing the same day again replaces that day's partition, so reruns are idempotent.
"""

from datetime import date
from pathlib import Path

import polars as pl

from road_trip_timmy.config import PRICE_ARCHIVE_DIR, SOURCE_TIMEZONE


def snapshot_date(frame: pl.DataFrame) -> date:
    """The Spanish calendar day a snapshot belongs to."""
    day: date = frame.select(pl.col("snapshot_ts").dt.convert_time_zone(SOURCE_TIMEZONE).dt.date().max()).item()
    return day


def _write_partition(frame: pl.DataFrame, root: Path, table: str, day: date) -> Path:
    part_dir = root / table / f"snapshot_date={day.isoformat()}"
    part_dir.mkdir(parents=True, exist_ok=True)
    path = part_dir / "part.parquet"
    tmp = path.with_suffix(".tmp")
    frame.write_parquet(tmp)
    tmp.replace(path)  # atomic: readers never see a half-written file
    return path


def write_snapshot(stations: pl.DataFrame, prices: pl.DataFrame, root: Path = PRICE_ARCHIVE_DIR) -> dict[str, Path]:
    """Store one snapshot. Returns the files written."""
    day = snapshot_date(prices if prices.height else stations)
    return {
        "stations": _write_partition(stations, root, "stations", day),
        "prices": _write_partition(prices, root, "prices", day),
    }


def scan_prices(root: Path = PRICE_ARCHIVE_DIR) -> pl.LazyFrame:
    """Lazy view of every archived price; filters on snapshot_date and fuel are pushed down."""
    return pl.scan_parquet(root / "prices" / "**" / "*.parquet", hive_partitioning=True)


def scan_stations(root: Path = PRICE_ARCHIVE_DIR) -> pl.LazyFrame:
    """Lazy view of every archived station row, one per station and day."""
    return pl.scan_parquet(root / "stations" / "**" / "*.parquet", hive_partitioning=True)


def latest_prices(fuel: str, root: Path = PRICE_ARCHIVE_DIR) -> pl.DataFrame:
    """Most recent archived price per station for one fuel, joined to station location."""
    prices = scan_prices(root).filter(pl.col("fuel") == fuel)
    latest_day = prices.select(pl.col("snapshot_date").max())
    return (
        prices.join(latest_day, on="snapshot_date")
        .join(
            scan_stations(root).select("station_id", "snapshot_date", "brand", "lat", "lon"),
            on=["station_id", "snapshot_date"],
            how="left",
        )
        .collect()
    )
