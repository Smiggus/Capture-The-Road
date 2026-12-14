"""Dagster code location: the daily fuel price snapshot and its load into Postgres.

Run locally with ``uv run dagster dev -m road_trip_timmy.orchestration.definitions``
or with Docker Compose (``docker compose up``), then open http://localhost:3000.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import dagster as dg
import psycopg

from road_trip_timmy.config import DATABASE_URL, MITECO_BASE_URL, PRICE_ARCHIVE_DIR
from road_trip_timmy.prices.archive import write_snapshot
from road_trip_timmy.prices.client import MitecoClient
from road_trip_timmy.prices.transform import parse_snapshot
from road_trip_timmy.warehouse.loader import available_days, connect, ensure_schema, load_day


class MitecoApi(dg.ConfigurableResource):
    """The MITECO price service. Tests swap ``fetch`` for a fixture."""

    base_url: str = MITECO_BASE_URL

    def fetch(self) -> dict[str, Any]:
        """Download the current payload."""
        return MitecoClient(self.base_url).fetch_land_stations()


class PriceArchive(dg.ConfigurableResource):
    """Where the Parquet archive lives (a Docker volume in Compose)."""

    root: str = str(PRICE_ARCHIVE_DIR)

    @property
    def path(self) -> Path:
        """The archive root as a Path."""
        return Path(self.root)


class Postgres(dg.ConfigurableResource):
    """The PostgreSQL warehouse (a Compose service). Tests point it at a real database or fake the loader."""

    database_url: str = DATABASE_URL

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Any]]:
        """An autocommit connection with the schema in place, closed afterwards."""
        with connect(self.database_url) as conn:
            ensure_schema(conn)
            yield conn


@dg.asset(
    group_name="prices",
    description="Today's price for every fuel at every land station in Spain (MITECO), stored as Parquet.",
    retry_policy=dg.RetryPolicy(max_retries=3, delay=300, backoff=dg.Backoff.EXPONENTIAL),
)
def fuel_price_snapshot(
    context: dg.AssetExecutionContext,
    miteco: MitecoApi,
    archive: PriceArchive,
) -> dg.MaterializeResult:
    """Fetch, clean and archive today's prices."""
    stations, prices = parse_snapshot(miteco.fetch())
    if stations.is_empty() or prices.is_empty():
        # A data problem, not a network blip: retrying will not help.
        raise dg.Failure("The MITECO snapshot had no stations or no prices.", allow_retries=False)
    written = write_snapshot(stations, prices, archive.path)
    context.log.info(f"Wrote {prices.height} prices for {stations.height} stations")
    return dg.MaterializeResult(
        metadata={
            "stations": stations.height,
            "prices": prices.height,
            "fuels": prices["fuel"].n_unique(),
            "snapshot_ts": str(prices["snapshot_ts"].max()),
            "prices_file": dg.MetadataValue.path(str(written["prices"])),
        }
    )


@dg.asset(
    group_name="prices",
    deps=[fuel_price_snapshot],
    description="The newest archived day, loaded into PostgreSQL (stations upserted, that day's prices replaced).",
    retry_policy=dg.RetryPolicy(max_retries=3, delay=60, backoff=dg.Backoff.EXPONENTIAL),
)
def fuel_prices_postgres(
    context: dg.AssetExecutionContext, archive: PriceArchive, postgres: Postgres
) -> dg.MaterializeResult:
    """Load the day that fuel_price_snapshot just wrote."""
    days = available_days(archive.path)
    if not days:
        # Nothing to load is a pipeline problem, not a database blip.
        raise dg.Failure("The price archive has no days to load.", allow_retries=False)
    day = days[-1]
    with postgres.connection() as conn:
        counts = load_day(conn, day, archive.path)
    context.log.info(f"Loaded {counts.prices} prices for {counts.stations} stations ({day})")
    return dg.MaterializeResult(
        metadata={
            "snapshot_date": day.isoformat(),
            "stations_loaded": counts.stations,
            "prices_loaded": counts.prices,
        }
    )


daily_prices_job = dg.define_asset_job("daily_prices_job", selection=[fuel_price_snapshot, fuel_prices_postgres])

# Once a day in Spanish time; the source refreshes about every 30 minutes.
daily_prices_schedule = dg.ScheduleDefinition(
    job=daily_prices_job,
    cron_schedule="17 7 * * *",
    execution_timezone="Europe/Madrid",
    default_status=dg.DefaultScheduleStatus.RUNNING,
)

defs = dg.Definitions(
    assets=[fuel_price_snapshot, fuel_prices_postgres],
    jobs=[daily_prices_job],
    schedules=[daily_prices_schedule],
    resources={"miteco": MitecoApi(), "archive": PriceArchive(), "postgres": Postgres()},
)
