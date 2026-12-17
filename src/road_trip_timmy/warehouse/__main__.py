"""Command line: ``python -m road_trip_timmy.warehouse [--rebuild]`` loads the archive into Postgres."""

import argparse
from collections.abc import Sequence
from pathlib import Path

from road_trip_timmy.config import DATABASE_URL, PRICE_ARCHIVE_DIR
from road_trip_timmy.warehouse.loader import connect, ensure_schema, load_pending, rebuild


def build_parser() -> argparse.ArgumentParser:
    """Arguments of the loader command."""
    parser = argparse.ArgumentParser(prog="python -m road_trip_timmy.warehouse", description=__doc__)
    parser.add_argument("--rebuild", action="store_true", help="replay the whole archive (needed after a backfill)")
    parser.add_argument("--root", type=Path, default=PRICE_ARCHIVE_DIR, help="Parquet archive folder")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Load new captures (or replay all of them) and print what changed."""
    args = build_parser().parse_args(argv)
    with connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        report = (rebuild if args.rebuild else load_pending)(conn, args.root)
    changes = sum(counts.changes for _, counts in report.loaded)
    print(f"Loaded {len(report.loaded)} capture(s), {changes} price change(s).")
    if report.needs_rebuild:
        print(f"{report.needs_rebuild} older capture(s) are not loaded: run again with --rebuild.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
