"""Dagster code location: the daily fuel price snapshot.

Run locally with ``uv run dagster dev -m road_trip_timmy.orchestration.definitions``
or with Docker Compose (``docker compose up``), then open http://localhost:3000.
"""

from pathlib import Path

import dagster as dg

from road_trip_timmy.config import MITECO_BASE_URL, PRICE_ARCHIVE_DIR
from road_trip_timmy.prices.archive import write_snapshot
from road_trip_timmy.prices.client import MitecoClient
from road_trip_timmy.prices.transform import parse_snapshot


class MitecoApi(dg.ConfigurableResource):
    """The MITECO price service. Tests swap ``fetch`` for a fixture."""

    base_url: str = MITECO_BASE_URL

    def fetch(self) -> dict:
        return MitecoClient(self.base_url).fetch_land_stations()


class PriceArchive(dg.ConfigurableResource):
    """Where the Parquet archive lives (a Docker volume in Compose)."""

    root: str = str(PRICE_ARCHIVE_DIR)

    @property
    def path(self) -> Path:
        return Path(self.root)


@dg.asset(
    group_name="prices",
    description="Today's price for every fuel at every land station in Spain (MITECO), stored as Parquet.",
    retry_policy=dg.RetryPolicy(max_retries=3, delay=300, backoff=dg.Backoff.EXPONENTIAL),
)
def fuel_price_snapshot(context: dg.AssetExecutionContext, miteco: MitecoApi, archive: PriceArchive):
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


daily_prices_job = dg.define_asset_job("daily_prices_job", selection=[fuel_price_snapshot])

# Once a day in Spanish time; the source refreshes about every 30 minutes.
daily_prices_schedule = dg.ScheduleDefinition(
    job=daily_prices_job,
    cron_schedule="17 7 * * *",
    execution_timezone="Europe/Madrid",
    default_status=dg.DefaultScheduleStatus.RUNNING,
)

defs = dg.Definitions(
    assets=[fuel_price_snapshot],
    jobs=[daily_prices_job],
    schedules=[daily_prices_schedule],
    resources={"miteco": MitecoApi(), "archive": PriceArchive()},
)
