"""Fill the archive with past days: ``python -m road_trip_timmy.prices.backfill``.

One capture per day, stamped 00:00 Spanish time as the ministry publishes it. Days that already have
any capture are skipped, so the command can be stopped and run again, and live data is never touched.
Afterwards run ``python -m road_trip_timmy.warehouse --rebuild`` to put the history into PostgreSQL.
"""

import argparse
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

from road_trip_timmy.config import PRICE_ARCHIVE_DIR, SOURCE_TIMEZONE
from road_trip_timmy.http import APIError, RateLimiter
from road_trip_timmy.prices.archive import has_day, snapshot_date, write_snapshot
from road_trip_timmy.prices.client import MitecoClient
from road_trip_timmy.prices.transform import parse_snapshot

DEFAULT_DAYS = 365
PAUSE_S = 2.0  # at most one request per pause
ATTEMPTS = 4
RETRY_WAIT_S = 30.0
MAX_FAILURES_IN_A_ROW = 3
# What an unusable answer for one day can raise (ValueError covers a day with no data).
BAD_DATA_ERRORS = (ValueError, KeyError, pl.exceptions.PolarsError)


@dataclass
class BackfillResult:
    """What happened to each requested day."""

    written: list[date] = field(default_factory=list)
    skipped: list[date] = field(default_factory=list)
    failed: list[date] = field(default_factory=list)


def _fetch_day(client: MitecoClient, root: Path, day: date, sleep: Callable[[float], None]) -> None:
    """Download one day and archive it, retrying with a growing wait.

    Raises:
        APIError: Every attempt to reach the service failed.
        ValueError: The answer has no prices for that day.
    """
    for attempt in range(1, ATTEMPTS + 1):
        try:
            payload = client.fetch_land_stations_on(day)
            break
        except APIError:
            if attempt == ATTEMPTS:
                raise
            sleep(RETRY_WAIT_S * attempt)
    if not payload["ListaEESSPrecio"]:
        raise ValueError(f"The fuel price service has no stations for {day}.")
    stations, prices = parse_snapshot(payload)
    if prices.is_empty() or snapshot_date(prices) != day:
        raise ValueError(f"The fuel price service did not send prices for {day}.")
    write_snapshot(stations, prices, root)


def backfill(
    client: MitecoClient,
    start: date,
    end: date,
    root: Path = PRICE_ARCHIVE_DIR,
    sleep: Callable[[float], None] = time.sleep,
) -> BackfillResult:
    """Archive every day from ``start`` to ``end`` that is not archived yet, oldest first.

    Stops early when the service fails several days in a row, which means it is down. A day whose
    answer is unusable is only recorded as failed, so a gap in the source cannot block later days.
    """
    result = BackfillResult()
    failures_in_a_row = 0
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        if has_day(root, day):
            result.skipped.append(day)
            continue
        try:
            _fetch_day(client, root, day, sleep)
        except (APIError, *BAD_DATA_ERRORS) as error:
            print(f"{day}: failed - {error}", flush=True)
            result.failed.append(day)
            failures_in_a_row = failures_in_a_row + 1 if isinstance(error, APIError) else 0
            if failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                print("Stopping: the service keeps failing. Run the command again later.", flush=True)
                break
            continue
        failures_in_a_row = 0
        result.written.append(day)
        print(f"{day}: archived", flush=True)
    return result


def build_parser() -> argparse.ArgumentParser:
    """Arguments of the backfill command."""
    parser = argparse.ArgumentParser(prog="python -m road_trip_timmy.prices.backfill", description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, help="first day (YYYY-MM-DD); default is a year before end")
    parser.add_argument("--end", type=date.fromisoformat, help="last day (YYYY-MM-DD); default is yesterday")
    parser.add_argument("--root", type=Path, default=PRICE_ARCHIVE_DIR, help="Parquet archive folder")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Backfill the requested range. Exit code 1 if any day failed."""
    args = build_parser().parse_args(argv)
    end = args.end or datetime.now(ZoneInfo(SOURCE_TIMEZONE)).date() - timedelta(days=1)
    start = args.start or end - timedelta(days=DEFAULT_DAYS - 1)
    client = MitecoClient(limiter=RateLimiter(max_calls=1, period=PAUSE_S))
    result = backfill(client, start, end, args.root)
    print(f"{len(result.written)} day(s) archived, {len(result.skipped)} already there, {len(result.failed)} failed.")
    return 1 if result.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
