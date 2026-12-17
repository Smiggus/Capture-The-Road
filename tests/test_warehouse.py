from datetime import UTC, date, datetime
from unittest.mock import MagicMock

import polars as pl
import psycopg
import pytest

from road_trip_timmy.prices.archive import write_snapshot
from road_trip_timmy.prices.transform import parse_snapshot
from road_trip_timmy.warehouse import LoadCounts, ensure_schema, load_archive, load_day
from road_trip_timmy.warehouse.__main__ import build_parser, main
from road_trip_timmy.warehouse.loader import available_days

DAY = date(2026, 12, 14)
NEXT_DAY = date(2026, 12, 15)

integration = pytest.mark.integration


def count(conn, table):
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608 (fixed table names in tests)


def write_next_day(miteco_payload, root, edit=None):
    """Archive the fixture again as the next day, optionally editing the payload first."""
    miteco_payload["Fecha"] = "15/12/2026 13:05:22"
    if edit:
        edit(miteco_payload)
    write_snapshot(*parse_snapshot(miteco_payload), root)


# No database needed


def test_available_days_lists_partitions_oldest_first(archive, miteco_payload):
    write_next_day(miteco_payload, archive)
    assert available_days(archive) == [DAY, NEXT_DAY]


def test_available_days_of_an_empty_archive(tmp_path):
    assert available_days(tmp_path) == []


def test_missing_partition_is_reported_before_touching_the_database(tmp_path):
    conn = MagicMock()
    with pytest.raises(FileNotFoundError, match="2026-12-14"):
        load_day(conn, DAY, tmp_path)
    conn.transaction.assert_not_called()


def test_cli_parser_takes_an_optional_day():
    assert build_parser().parse_args([]).day is None
    assert build_parser().parse_args(["--day", "2026-12-14"]).day == DAY


# Real PostgreSQL


@integration
def test_schema_is_idempotent(pg_conn):
    ensure_schema(pg_conn)
    ensure_schema(pg_conn)
    index = pg_conn.execute("SELECT indexdef FROM pg_indexes WHERE tablename = 'fuel_prices'").fetchall()
    assert any("station_id, fuel, snapshot_date DESC" in row[0] for row in index)


@integration
def test_load_day_fills_both_tables(pg_conn, archive):
    assert load_day(pg_conn, DAY, archive) == LoadCounts(stations=3, prices=6)
    assert count(pg_conn, "stations") == 3
    assert count(pg_conn, "fuel_prices") == 6
    row = pg_conn.execute(
        "SELECT price_eur_l, snapshot_ts, snapshot_date FROM fuel_prices "
        "WHERE station_id = '2002' AND fuel = 'Gasoleo A'"
    ).fetchone()
    assert float(row[0]) == pytest.approx(1.399)
    assert row[1] == datetime(2026, 12, 14, 12, 5, 22, tzinfo=UTC)
    assert row[2] == DAY


@integration
def test_station_columns_and_nulls(pg_conn, archive):
    load_day(pg_conn, DAY, archive)
    brand, lat, lon, seen = pg_conn.execute(
        "SELECT brand, lat, lon, last_seen_date FROM stations WHERE station_id = '1001'"
    ).fetchone()
    assert (brand, seen) == ("REPSOL", DAY)
    assert lat == pytest.approx(40.421944)
    assert lon == pytest.approx(-3.688611)


@integration
def test_empty_string_and_null_stay_different(pg_conn, archive, miteco_payload):
    miteco_payload["ListaEESSPrecio"][0]["Horario"] = ""
    del miteco_payload["ListaEESSPrecio"][1]["Horario"]
    write_snapshot(*parse_snapshot(miteco_payload), archive)
    load_day(pg_conn, DAY, archive)
    hours = dict(pg_conn.execute("SELECT station_id, opening_hours FROM stations").fetchall())
    assert hours["1001"] == ""
    assert hours["2002"] is None


@integration
def test_rerun_is_idempotent(pg_conn, archive):
    first = load_day(pg_conn, DAY, archive)
    assert load_day(pg_conn, DAY, archive) == first
    assert count(pg_conn, "stations") == 3
    assert count(pg_conn, "fuel_prices") == 6


@integration
def test_rerun_replaces_the_day_instead_of_adding_to_it(pg_conn, archive, miteco_payload):
    load_day(pg_conn, DAY, archive)
    # A later snapshot of the same day: one fuel is gone and one price changed.
    miteco_payload["ListaEESSPrecio"][0]["Precio Gasolina 98 E5"] = ""
    miteco_payload["ListaEESSPrecio"][0]["Precio Gasoleo A"] = "1,500"
    write_snapshot(*parse_snapshot(miteco_payload), archive)
    assert load_day(pg_conn, DAY, archive).prices == 5
    assert count(pg_conn, "fuel_prices") == 5
    price = pg_conn.execute("SELECT price_eur_l FROM fuel_prices WHERE station_id = '1001' AND fuel = 'Gasoleo A'")
    assert float(price.fetchone()[0]) == pytest.approx(1.5)


@integration
def test_load_archive_loads_every_day_and_keeps_other_days(pg_conn, archive, miteco_payload):
    write_next_day(miteco_payload, archive)
    loaded = load_archive(pg_conn, archive)
    assert list(loaded) == [DAY, NEXT_DAY]
    assert count(pg_conn, "fuel_prices") == 12
    assert count(pg_conn, "stations") == 3
    # Reloading one day leaves the other alone.
    load_archive(pg_conn, archive, days=[DAY])
    assert count(pg_conn, "fuel_prices") == 12
    assert pg_conn.execute("SELECT max(last_seen_date) FROM stations").fetchone()[0] == NEXT_DAY


@integration
def test_backfilling_an_older_day_does_not_overwrite_newer_station_data(pg_conn, archive, miteco_payload):
    def rebrand(payload):
        payload["ListaEESSPrecio"][0]["Rótulo"] = "SHELL"

    write_next_day(miteco_payload, archive, edit=rebrand)
    load_day(pg_conn, NEXT_DAY, archive)
    load_day(pg_conn, DAY, archive)
    brand, seen = pg_conn.execute("SELECT brand, last_seen_date FROM stations WHERE station_id = '1001'").fetchone()
    assert (brand, seen) == ("SHELL", NEXT_DAY)


@integration
def test_a_failed_day_rolls_back_everything(pg_conn, archive):
    load_day(pg_conn, DAY, archive)
    stations, prices = parse_snapshot_frames(archive)
    # The transform never emits a price of zero, so write one by hand to trip the CHECK constraint.
    bad_prices = prices.with_columns(
        price_eur_l=pl.when(pl.col("station_id") == "2002").then(0.0).otherwise(pl.col("price_eur_l"))
    )
    bad_stations = stations.with_columns(brand=pl.lit("CHANGED"))
    write_snapshot(bad_stations, bad_prices, archive)
    with pytest.raises(psycopg.errors.CheckViolation):
        load_day(pg_conn, DAY, archive)
    assert count(pg_conn, "fuel_prices") == 6
    assert pg_conn.execute("SELECT DISTINCT brand FROM stations ORDER BY 1").fetchall() == [
        ("CEPSA",),
        ("PLENOIL",),
        ("REPSOL",),
    ]


def parse_snapshot_frames(root):
    return (
        pl.read_parquet(root / "stations" / f"snapshot_date={DAY}" / "part.parquet"),
        pl.read_parquet(root / "prices" / f"snapshot_date={DAY}" / "part.parquet"),
    )


@integration
def test_cli_loads_one_day(database_url, archive, capsys):
    assert main(["--root", str(archive), "--day", "2026-12-14"]) == 0
    assert "2026-12-14: 3 stations, 6 prices" in capsys.readouterr().out
    with psycopg.connect(database_url) as conn:
        assert count(conn, "fuel_prices") == 6
