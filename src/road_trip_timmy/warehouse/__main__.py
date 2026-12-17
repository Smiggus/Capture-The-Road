"""Command line: ``python -m road_trip_timmy.warehouse [--day YYYY-MM-DD]`` loads the archive into Postgres."""

import argparse
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from road_trip_timmy.config import DATABASE_URL, PRICE_ARCHIVE_DIR
from road_trip_timmy.warehouse.loader import connect, ensure_schema, load_archive


def build_parser() -> argparse.ArgumentParser:
    """Arguments of the loader command."""
    parser = argparse.ArgumentParser(prog="python -m road_trip_timmy.warehouse", description=__doc__)
    parser.add_argument("--day", type=date.fromisoformat, help="load only this day (YYYY-MM-DD); default is every day")
    parser.add_argument("--root", type=Path, default=PRICE_ARCHIVE_DIR, help="Parquet archive folder")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Load the archive (or one day of it) and print the row counts."""
    args = build_parser().parse_args(argv)
    with connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        loaded = load_archive(conn, args.root, days=[args.day] if args.day else None)
    for day, counts in loaded.items():
        print(f"{day}: {counts.stations} stations, {counts.prices} prices")
    print(f"Loaded {len(loaded)} day(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
