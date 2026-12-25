"""Parquet archive of station prices: one file per capture, partitioned by date (hive style).

    data/prices/prices/snapshot_date=2026-12-14/part-20261214T120522Z.parquet
    data/prices/stations/snapshot_date=2026-12-14/part-20261214T120522Z.parquet

The file name is the publication time of the capture (UTC) and the folder its Spanish calendar day.
Writing the same capture again replaces its files, so reruns are idempotent. Archives written before
captures were timestamped hold one ``part.parquet`` per day, which is still read.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from road_trip_timmy.config import PRICE_ARCHIVE_DIR, SOURCE_TIMEZONE

NAME_FORMAT = "part-%Y%m%dT%H%M%SZ.parquet"


@dataclass(frozen=True, order=True)
class Capture:
    """One archived snapshot. Sorts by time."""

    ts: datetime
    day: date
    prices: Path
    stations: Path


def capture_time(frame: pl.DataFrame) -> datetime:
    """When the snapshot in ``frame`` was published, in UTC."""
    moment: datetime = frame.select(pl.col("snapshot_ts").max()).item()
    return moment.astimezone(UTC)


def snapshot_date(frame: pl.DataFrame) -> date:
    """The Spanish calendar day a snapshot belongs to."""
    day: date = frame.select(pl.col("snapshot_ts").dt.convert_time_zone(SOURCE_TIMEZONE).dt.date().max()).item()
    return day


def _day_dir(root: Path, table: str, day: date) -> Path:
    return root / table / f"snapshot_date={day.isoformat()}"


def _write_file(frame: pl.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    frame.write_parquet(tmp)
    tmp.replace(path)  # atomic: readers never see a half-written file
    return path


def write_snapshot(stations: pl.DataFrame, prices: pl.DataFrame, root: Path = PRICE_ARCHIVE_DIR) -> dict[str, Path]:
    """Store one capture. Returns the files written."""
    frame = prices if prices.height else stations
    if frame.is_empty():
        raise ValueError("Cannot archive a snapshot with no stations and no prices.")
    day, name = snapshot_date(frame), capture_time(frame).strftime(NAME_FORMAT)
    # Prices last: a capture is listed once its prices file exists, so its stations are already there.
    return {
        "stations": _write_file(stations, _day_dir(root, "stations", day) / name),
        "prices": _write_file(prices, _day_dir(root, "prices", day) / name),
    }


def _capture(prices: Path, root: Path) -> Capture:
    day = date.fromisoformat(prices.parent.name.removeprefix("snapshot_date="))
    if prices.name == "part.parquet":  # written before file names carried the time
        ts = capture_time(pl.read_parquet(prices, columns=["snapshot_ts"], hive_partitioning=False))
    else:
        ts = datetime.strptime(prices.name, NAME_FORMAT).replace(tzinfo=UTC)
    return Capture(ts, day, prices, _day_dir(root, "stations", day) / prices.name)


def list_captures(root: Path = PRICE_ARCHIVE_DIR) -> list[Capture]:
    """Every capture in the archive, oldest first."""
    return sorted(_capture(path, root) for path in (root / "prices").glob("snapshot_date=*/*.parquet"))


def has_day(root: Path, day: date) -> bool:
    """Whether the archive already holds any capture for this Spanish calendar day."""
    return any(_day_dir(root, "prices", day).glob("*.parquet"))


def scan_prices(root: Path = PRICE_ARCHIVE_DIR) -> pl.LazyFrame:
    """Lazy view of every archived price; filters on snapshot_date and fuel are pushed down."""
    return pl.scan_parquet(root / "prices" / "**" / "*.parquet", hive_partitioning=True)


def scan_stations(root: Path = PRICE_ARCHIVE_DIR) -> pl.LazyFrame:
    """Lazy view of every archived station row, one per station and capture."""
    return pl.scan_parquet(root / "stations" / "**" / "*.parquet", hive_partitioning=True)


def latest_prices(fuel: str, root: Path = PRICE_ARCHIVE_DIR) -> pl.DataFrame:
    """Price per station for one fuel in the newest capture, joined to station location.

    Raises:
        FileNotFoundError: The archive is empty.
    """
    days = sorted((root / "prices").glob("snapshot_date=*"), reverse=True)
    # Newest day that holds a finished capture: a day's folder exists before its first file is written.
    files = next((found for day in days if (found := list(day.glob("*.parquet")))), [])
    if not files:
        raise FileNotFoundError(f"No price captures in {root}")
    newest = max(_capture(path, root) for path in files)
    stations = pl.read_parquet(newest.stations, hive_partitioning=False).select("station_id", "brand", "lat", "lon")
    return (
        pl.read_parquet(newest.prices, hive_partitioning=False)
        .filter(pl.col("fuel") == fuel)
        .with_columns(pl.lit(newest.day).alias("snapshot_date"))
        .join(stations, on="station_id", how="left")
    )
