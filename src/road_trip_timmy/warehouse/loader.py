"""Load the Parquet price archive into PostgreSQL as a history of price changes.

Captures are loaded in time order. A price gets a row in ``price_changes`` only when it differs from
the one before, so frequent captures cost almost nothing. Each capture is one transaction and is
recorded in ``captures``; loading it again does nothing. Captures older than the newest loaded one
(a backfill) cannot be slotted in afterwards: ``rebuild`` recomputes the history from the whole archive.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import polars as pl
import psycopg
from psycopg import sql

from road_trip_timmy.config import PRICE_ARCHIVE_DIR
from road_trip_timmy.prices.archive import Capture, list_captures
from road_trip_timmy.prices.transform import STATION_FIELDS

STATION_COLUMNS = (*STATION_FIELDS.values(), "last_seen_date")
PRICE_COLUMNS = ("station_id", "fuel", "price_eur_l")
CAPTURE_COLUMNS = ("snapshot_ts", "snapshot_date", "stations", "prices")
UTC_TIMESTAMP = pl.Datetime("us", "UTC")

CHUNK_ROWS = 50_000
NULL_MARK = "\\N"  # unquoted \\N is NULL in the COPY stream; an empty string stays an empty string
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S%.6f+00"  # snapshot_ts is always UTC
# Held for each loading transaction, so two runs never compare against the same "current" prices.
LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext('road_trip_timmy.loader'))"


@dataclass(frozen=True)
class LoadCounts:
    """What one capture contained and how many prices it changed."""

    stations: int
    prices: int
    changes: int


@dataclass(frozen=True)
class LoadReport:
    """Result of loading the pending captures."""

    loaded: list[tuple[Capture, LoadCounts]]
    needs_rebuild: int  # archived captures older than the newest loaded one that are not loaded


class OutOfOrderError(ValueError):
    """The capture is older than one already loaded."""


class ArchiveMismatchError(ValueError):
    """The database holds captures that the archive given to ``rebuild`` does not."""


def connect(database_url: str) -> psycopg.Connection[Any]:
    """Open an autocommit connection, so each ``conn.transaction()`` block is a real transaction."""
    return psycopg.connect(database_url, autocommit=True)


def ensure_schema(conn: psycopg.Connection[Any]) -> None:
    """Create the tables and index if they are missing."""
    schema = resources.files("road_trip_timmy.warehouse").joinpath("schema.sql").read_text(encoding="utf-8")
    with conn.transaction():
        conn.execute(sql.SQL(schema))


def _station_frame(capture: Capture) -> pl.DataFrame:
    return (
        pl.read_parquet(capture.stations, hive_partitioning=False)
        .with_columns(pl.lit(capture.day).alias("last_seen_date"))
        .select(STATION_COLUMNS)
        .unique("station_id", keep="last", maintain_order=True)
    )


def _price_frame(capture: Capture) -> pl.DataFrame:
    return (
        pl.read_parquet(capture.prices, hive_partitioning=False)
        .select(PRICE_COLUMNS)
        .unique(["station_id", "fuel"], keep="last", maintain_order=True)
    )


def _frames(capture: Capture) -> tuple[pl.DataFrame, pl.DataFrame]:
    """(stations, prices) of one capture.

    Raises:
        ValueError: The capture has no prices.
    """
    stations, prices = _station_frame(capture), _price_frame(capture)
    if prices.is_empty():
        # Using it would mark every fuel at every station as no longer sold.
        raise ValueError(f"The capture of {capture.ts:%Y-%m-%d %H:%M} UTC has no prices.")
    return stations, prices


def _copy_frame(conn: psycopg.Connection[Any], table: str, columns: Sequence[str], frame: pl.DataFrame) -> None:
    """Stream a frame into ``table`` with COPY, a slice at a time."""
    statement = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv, NULL {})").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)), sql.Literal(NULL_MARK)
    )
    with conn.cursor() as cur, cur.copy(statement) as copy:
        for piece in frame.iter_slices(CHUNK_ROWS):
            copy.write(piece.write_csv(include_header=False, null_value=NULL_MARK, datetime_format=TIMESTAMP_FORMAT))


def _upsert_stations(conn: psycopg.Connection[Any], stations: pl.DataFrame) -> None:
    """Merge one capture of stations through a temporary table. Older captures never overwrite newer data."""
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
            "WHERE EXCLUDED.last_seen_date >= stations.last_seen_date AND stations.* IS DISTINCT FROM EXCLUDED.*"
        ).format(columns=columns, stage=sql.Identifier(stage), updates=updates)
    )


def _apply_prices(conn: psycopg.Connection[Any], capture: Capture, prices: pl.DataFrame) -> int:
    """Record what differs from ``current_prices`` and move it forward. Returns the number of changes."""
    conn.execute(
        "CREATE TEMP TABLE incoming (station_id TEXT, fuel TEXT, price_eur_l NUMERIC(6, 3) NOT NULL "
        "CHECK (price_eur_l > 0), PRIMARY KEY (station_id, fuel)) ON COMMIT DROP"
    )
    _copy_frame(conn, "incoming", PRICE_COLUMNS, prices)
    conn.execute("ANALYZE incoming")
    changes = conn.execute(
        "INSERT INTO price_changes (station_id, fuel, changed_at, price_eur_l) "
        "SELECT station_id, fuel, %s, i.price_eur_l "
        "FROM incoming i FULL JOIN current_prices c USING (station_id, fuel) "
        "WHERE i.price_eur_l IS DISTINCT FROM c.price_eur_l",
        [capture.ts],
    ).rowcount
    conn.execute(
        "DELETE FROM current_prices c WHERE NOT EXISTS "
        "(SELECT 1 FROM incoming i WHERE i.station_id = c.station_id AND i.fuel = c.fuel)"
    )
    conn.execute(
        "INSERT INTO current_prices (station_id, fuel, price_eur_l, changed_at) "
        "SELECT station_id, fuel, price_eur_l, %s FROM incoming "
        "ON CONFLICT (station_id, fuel) DO UPDATE SET price_eur_l = EXCLUDED.price_eur_l, "
        "changed_at = EXCLUDED.changed_at WHERE current_prices.price_eur_l <> EXCLUDED.price_eur_l",
        [capture.ts],
    )
    return changes


def load_capture(conn: psycopg.Connection[Any], capture: Capture) -> LoadCounts | None:
    """Load one capture in one transaction.

    Args:
        conn: Connection from ``connect`` (autocommit), with the schema in place.
        capture: The archived capture to load.

    Returns:
        What was loaded, or None if this capture was loaded before.

    Raises:
        OutOfOrderError: A newer capture is already loaded.
        ValueError: The capture has no prices.
    """
    stations, prices = _frames(capture)
    with conn.transaction():
        conn.execute(LOCK_SQL)
        if conn.execute("SELECT 1 FROM captures WHERE snapshot_ts = %s", [capture.ts]).fetchone():
            return None
        if conn.execute("SELECT 1 FROM captures WHERE snapshot_ts > %s LIMIT 1", [capture.ts]).fetchone():
            raise OutOfOrderError(f"A capture newer than {capture.ts} is loaded. Run the loader with --rebuild.")
        _upsert_stations(conn, stations)
        changes = _apply_prices(conn, capture, prices)
        conn.execute(
            "INSERT INTO captures (snapshot_ts, snapshot_date, stations, prices) VALUES (%s, %s, %s, %s)",
            [capture.ts, capture.day, stations.height, prices.height],
        )
    return LoadCounts(stations=stations.height, prices=prices.height, changes=changes)


def load_pending(conn: psycopg.Connection[Any], root: Path = PRICE_ARCHIVE_DIR) -> LoadReport:
    """Load every capture newer than the newest one in the database, oldest first.

    After a database outage this catches up by itself.
    """
    done = {row[0] for row in conn.execute("SELECT snapshot_ts FROM captures")}
    newest = max(done, default=None)
    loaded: list[tuple[Capture, LoadCounts]] = []
    older = 0
    for capture in list_captures(root):
        if capture.ts in done:
            continue
        if newest is not None and capture.ts < newest:
            older += 1
            continue
        try:
            counts = load_capture(conn, capture)
        except OutOfOrderError:  # another run loaded a newer one in the meantime
            older += 1
            continue
        if counts is not None:
            loaded.append((capture, counts))
    return LoadReport(loaded, needs_rebuild=older)


@dataclass
class _History:
    """The whole price history, computed in memory."""

    changes: pl.DataFrame
    current: pl.DataFrame
    stations: pl.DataFrame
    captures: pl.DataFrame
    loaded: list[tuple[Capture, LoadCounts]]


def _replay(captures: Sequence[Capture]) -> _History:
    """Walk the captures in time order, keeping what differs from one to the next."""
    key = ["station_id", "fuel"]
    current = pl.DataFrame(
        schema={"station_id": pl.String, "fuel": pl.String, "price_eur_l": pl.Float64, "changed_at": UTC_TIMESTAMP}
    )
    changes, loaded, stations = [], [], pl.DataFrame()
    for capture in captures:
        seen, prices = _frames(capture)
        joined = prices.join(current, on=key, how="full", coalesce=True, suffix="_before")
        differs = pl.col("price_eur_l").ne_missing(pl.col("price_eur_l_before"))
        now = pl.lit(capture.ts, UTC_TIMESTAMP)
        changed = joined.filter(differs).select(*key, now.alias("changed_at"), "price_eur_l")
        changes.append(changed)
        current = joined.with_columns(changed_at=pl.when(differs).then(now).otherwise("changed_at")).filter(
            pl.col("price_eur_l").is_not_null()
        )
        current = current.select(*key, "price_eur_l", "changed_at")
        stations = pl.concat([stations, seen], how="diagonal")
        stations = stations.unique("station_id", keep="last", maintain_order=True)
        loaded.append((capture, LoadCounts(stations=seen.height, prices=prices.height, changes=changed.height)))
    log = pl.DataFrame(
        [(c.ts, c.day, n.stations, n.prices) for c, n in loaded], schema=list(CAPTURE_COLUMNS), orient="row"
    )
    return _History(pl.concat(changes), current, stations, log, loaded)


def rebuild(conn: psycopg.Connection[Any], root: Path = PRICE_ARCHIVE_DIR) -> LoadReport:
    """Replace the price history with one recomputed from the whole archive.

    The replay happens in Polars; the database is only written at the end, in one short transaction,
    so readers and live loads are not held up. Captures that arrive meanwhile are loaded by the next run.

    Raises:
        FileNotFoundError: The archive is empty; nothing is deleted.
        ArchiveMismatchError: The database has captures this archive lacks; nothing is deleted.
    """
    captures = list_captures(root)
    if not captures:
        raise FileNotFoundError(f"No price captures in {root}; the database is left as it is.")
    history = _replay(captures)
    with conn.transaction():
        conn.execute(LOCK_SQL)
        known = {row[0] for row in conn.execute("SELECT snapshot_ts FROM captures")}
        missing = known - {capture.ts for capture in list_captures(root)}
        if missing:
            raise ArchiveMismatchError(
                f"{len(missing)} loaded capture(s) are not in {root}. Rebuilding would lose them: "
                "run it where the live archive is."
            )
        # DELETE, not TRUNCATE: TRUNCATE would block readers until the commit.
        conn.execute("DELETE FROM price_changes")
        conn.execute("DELETE FROM current_prices")
        conn.execute("DELETE FROM captures")
        _upsert_stations(conn, history.stations)
        _copy_frame(conn, "price_changes", ("station_id", "fuel", "changed_at", "price_eur_l"), history.changes)
        _copy_frame(conn, "current_prices", ("station_id", "fuel", "price_eur_l", "changed_at"), history.current)
        _copy_frame(conn, "captures", CAPTURE_COLUMNS, history.captures)
    return LoadReport(history.loaded, needs_rebuild=0)
