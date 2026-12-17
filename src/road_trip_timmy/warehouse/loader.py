"""Load the Parquet price archive into PostgreSQL, one day at a time.

The archive keeps one file per day and overwrites it on a rerun, so the loader does the same:
for each day it upserts the stations and replaces that day's prices, all in one transaction.
Loading a day twice gives the same rows, and a failed day leaves the database as it was.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

import polars as pl
import psycopg
from psycopg import sql

from road_trip_timmy.config import PRICE_ARCHIVE_DIR
from road_trip_timmy.prices.transform import STATION_FIELDS

STATION_COLUMNS = (*STATION_FIELDS.values(), "last_seen_date")
PRICE_COLUMNS = ("snapshot_date", "snapshot_ts", "station_id", "fuel", "price_eur_l")

CHUNK_ROWS = 50_000
NULL_MARK = "\\N"  # unquoted \N is NULL in the COPY stream; an empty string stays an empty string
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S%.6f+00"  # snapshot_ts is always UTC


@dataclass(frozen=True)
class LoadCounts:
    """Rows written for one day."""

    stations: int
    prices: int


def connect(database_url: str) -> psycopg.Connection[Any]:
    """Open an autocommit connection, so each ``conn.transaction()`` block is a real transaction."""
    return psycopg.connect(database_url, autocommit=True)


def ensure_schema(conn: psycopg.Connection[Any]) -> None:
    """Create the tables and index if they are missing."""
    schema = resources.files("road_trip_timmy.warehouse").joinpath("schema.sql").read_text(encoding="utf-8")
    with conn.transaction():
        conn.execute(sql.SQL(schema))


def available_days(root: Path = PRICE_ARCHIVE_DIR) -> list[date]:
    """Days that have a prices partition in the archive, oldest first."""
    days = [
        date.fromisoformat(p.name.removeprefix("snapshot_date=")) for p in (root / "prices").glob("snapshot_date=*")
    ]
    return sorted(days)


def _partition(root: Path, table: str, day: date) -> Path:
    path = root / table / f"snapshot_date={day.isoformat()}" / "part.parquet"
    if not path.is_file():
        raise FileNotFoundError(f"No {table} partition for {day} in {root}")
    return path


def _station_frame(root: Path, day: date) -> pl.DataFrame:
    return (
        pl.read_parquet(_partition(root, "stations", day))
        .with_columns(pl.lit(day).alias("last_seen_date"))
        .select(STATION_COLUMNS)
        .unique("station_id", keep="last", maintain_order=True)
    )


def _price_frame(root: Path, day: date) -> pl.DataFrame:
    return (
        pl.read_parquet(_partition(root, "prices", day))
        .with_columns(pl.lit(day).alias("snapshot_date"))
        .select(PRICE_COLUMNS)
        .unique(["station_id", "fuel"], keep="last", maintain_order=True)
    )


def _copy_frame(conn: psycopg.Connection[Any], table: str, columns: Sequence[str], frame: pl.DataFrame) -> None:
    """Stream a frame into ``table`` with COPY, a slice at a time."""
    statement = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv, NULL {})").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)), sql.Literal(NULL_MARK)
    )
    with conn.cursor() as cur, cur.copy(statement) as copy:
        for piece in frame.iter_slices(CHUNK_ROWS):
            copy.write(piece.write_csv(include_header=False, null_value=NULL_MARK, datetime_format=TIMESTAMP_FORMAT))


def _upsert_stations(conn: psycopg.Connection[Any], stations: pl.DataFrame) -> None:
    """Merge a day of stations through a temporary table. Older days never overwrite newer data."""
    stage = "stations_stage"
    columns = sql.SQL(", ").join(map(sql.Identifier, STATION_COLUMNS))
    updates = sql.SQL(", ").join(
        sql.SQL("{col} = EXCLUDED.{col}").format(col=sql.Identifier(c)) for c in STATION_COLUMNS if c != "station_id"
    )
    conn.execute(
        sql.SQL("CREATE TEMP TABLE {} (LIKE stations INCLUDING DEFAULTS) ON COMMIT DROP").format(sql.Identifier(stage))
    )
    _copy_frame(conn, stage, STATION_COLUMNS, stations)
    conn.execute(
        sql.SQL(
            "INSERT INTO stations ({columns}) SELECT {columns} FROM {stage} "
            "ON CONFLICT (station_id) DO UPDATE SET {updates} "
            "WHERE EXCLUDED.last_seen_date >= stations.last_seen_date"
        ).format(columns=columns, stage=sql.Identifier(stage), updates=updates)
    )


def load_day(conn: psycopg.Connection[Any], day: date, root: Path = PRICE_ARCHIVE_DIR) -> LoadCounts:
    """Load one archived day: upsert its stations and replace its prices, in one transaction.

    Args:
        conn: Connection from ``connect`` (autocommit), with the schema in place.
        day: The snapshot day to load.
        root: Folder of the Parquet archive.

    Returns:
        How many station and price rows were loaded.

    Raises:
        FileNotFoundError: The archive has no partition for ``day``.
    """
    stations = _station_frame(root, day)
    prices = _price_frame(root, day)
    with conn.transaction():
        _upsert_stations(conn, stations)
        conn.execute(sql.SQL("DELETE FROM fuel_prices WHERE snapshot_date = %s"), [day])
        _copy_frame(conn, "fuel_prices", PRICE_COLUMNS, prices)
    return LoadCounts(stations=stations.height, prices=prices.height)


def load_archive(
    conn: psycopg.Connection[Any], root: Path = PRICE_ARCHIVE_DIR, days: Iterable[date] | None = None
) -> dict[date, LoadCounts]:
    """Load several days, oldest first, each in its own transaction.

    Args:
        conn: Connection from ``connect`` (autocommit), with the schema in place.
        root: Folder of the Parquet archive.
        days: Days to load. Default is every day found in the archive.

    Returns:
        Row counts per day.
    """
    chosen = sorted(set(days)) if days is not None else available_days(root)
    return {day: load_day(conn, day, root) for day in chosen}
