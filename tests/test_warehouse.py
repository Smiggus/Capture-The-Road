from datetime import UTC, date, datetime
from unittest.mock import MagicMock

import psycopg
import pytest

from road_trip_timmy.prices.archive import list_captures, write_snapshot
from road_trip_timmy.prices.transform import parse_snapshot
from road_trip_timmy.warehouse import (
    ArchiveMismatchError,
    OutOfOrderError,
    ensure_schema,
    load_capture,
    load_pending,
    rebuild,
)
from road_trip_timmy.warehouse.__main__ import build_parser, main

FIRST = datetime(2026, 12, 14, 12, 5, 22, tzinfo=UTC)
SECOND = datetime(2026, 12, 14, 12, 35, 22, tzinfo=UTC)
THIRD = datetime(2026, 12, 14, 13, 5, 22, tzinfo=UTC)

integration = pytest.mark.integration


def count(conn, table):
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608 (fixed table names in tests)


def capture(payload, root, when, edit=None):
    """Archive the fixture payload as published at ``when`` (Madrid time), optionally edited first."""
    payload["Fecha"] = when
    if edit:
        edit(payload["ListaEESSPrecio"])
    write_snapshot(*parse_snapshot(payload), root)


def set_diesel(value):
    def edit(rows):
        rows[0]["Precio Gasoleo A"] = value

    return edit


def history(conn):
    rows = conn.execute(
        "SELECT price_eur_l, valid_from, valid_to FROM price_periods "
        "WHERE station_id = '1001' AND fuel = 'Gasoleo A' ORDER BY valid_from"
    )
    return [(float(price), start, end) for price, start, end in rows]


# No database needed


def test_cli_parser_loads_new_captures_unless_asked_to_rebuild():
    assert build_parser().parse_args([]).rebuild is False
    assert build_parser().parse_args(["--rebuild"]).rebuild is True


def test_rebuild_of_an_empty_archive_deletes_nothing(tmp_path):
    conn = MagicMock()
    with pytest.raises(FileNotFoundError):
        rebuild(conn, tmp_path)
    conn.execute.assert_not_called()


def test_capture_without_prices_is_refused(miteco_payload, tmp_path):
    stations, prices = parse_snapshot(miteco_payload)
    write_snapshot(stations, prices.clear(), tmp_path)
    with pytest.raises(ValueError, match="no prices"):
        load_capture(MagicMock(), list_captures(tmp_path)[0])


# Real PostgreSQL


@integration
def test_schema_is_idempotent(pg_conn):
    ensure_schema(pg_conn)
    ensure_schema(pg_conn)
    assert count(pg_conn, "price_periods") == 0


@integration
def test_first_capture_records_every_price(pg_conn, archive):
    counts = load_capture(pg_conn, list_captures(archive)[0])
    assert (counts.stations, counts.prices, counts.changes) == (3, 6, 6)
    assert count(pg_conn, "stations") == 3
    assert count(pg_conn, "current_prices") == 6
    assert [(start, end) for _, start, end in history(pg_conn)] == [(FIRST, None)]


@integration
def test_station_columns_and_nulls(pg_conn, miteco_payload, tmp_path):
    miteco_payload["ListaEESSPrecio"][0]["Horario"] = ""
    del miteco_payload["ListaEESSPrecio"][1]["Horario"]
    write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    load_pending(pg_conn, tmp_path)
    brand, lat, seen = pg_conn.execute(
        "SELECT brand, lat, last_seen_date FROM stations WHERE station_id = '1001'"
    ).fetchone()
    assert (brand, seen) == ("REPSOL", date(2026, 12, 14))
    assert lat == pytest.approx(40.421944)
    hours = dict(pg_conn.execute("SELECT station_id, opening_hours FROM stations").fetchall())
    assert (hours["1001"], hours["2002"]) == ("", None)


@integration
def test_loading_twice_changes_nothing(pg_conn, archive):
    load_pending(pg_conn, archive)
    assert load_capture(pg_conn, list_captures(archive)[0]) is None
    assert load_pending(pg_conn, archive).loaded == []
    assert count(pg_conn, "price_changes") == 6


@integration
def test_only_changes_are_stored(pg_conn, archive, miteco_payload):
    load_pending(pg_conn, archive)
    capture(miteco_payload, archive, "14/12/2026 13:35:22")  # same prices
    capture(miteco_payload, archive, "14/12/2026 14:05:22", set_diesel("1,500"))
    report = load_pending(pg_conn, archive)
    assert [counts.changes for _, counts in report.loaded] == [0, 1]
    assert count(pg_conn, "price_changes") == 7
    old, new = history(pg_conn)
    assert old[1:] == (FIRST, THIRD)
    assert new == (1.5, THIRD, None)


@integration
def test_a_fuel_that_disappears_and_returns_leaves_a_gap(pg_conn, archive, miteco_payload):
    original = miteco_payload["ListaEESSPrecio"][0]["Precio Gasoleo A"]
    load_pending(pg_conn, archive)
    capture(miteco_payload, archive, "14/12/2026 13:35:22", set_diesel(""))
    load_pending(pg_conn, archive)
    assert count(pg_conn, "current_prices") == 5
    capture(miteco_payload, archive, "14/12/2026 14:05:22", set_diesel(original))
    load_pending(pg_conn, archive)
    first, second = history(pg_conn)
    assert (first[2], second[1]) == (SECOND, THIRD)
    assert count(pg_conn, "current_prices") == 6


@integration
def test_older_captures_need_a_rebuild(pg_conn, archive, miteco_payload):
    def rebrand(rows):
        rows[0]["Rótulo"] = "SHELL"
        rows[0]["Precio Gasoleo A"] = "1,200"

    load_pending(pg_conn, archive)
    capture(miteco_payload, archive, "13/12/2026 0:00:00", rebrand)
    with pytest.raises(OutOfOrderError):
        load_capture(pg_conn, list_captures(archive)[0])
    report = load_pending(pg_conn, archive)
    assert (report.loaded, report.needs_rebuild) == ([], 1)

    report = rebuild(pg_conn, archive)
    assert (len(report.loaded), report.needs_rebuild) == (2, 0)
    price, start, end = history(pg_conn)[0]
    assert price == pytest.approx(1.2)
    assert (start, end) == (datetime(2026, 12, 12, 23, 0, tzinfo=UTC), FIRST)
    # The newest capture has the last word on the station.
    assert pg_conn.execute("SELECT brand FROM stations WHERE station_id = '1001'").fetchone()[0] == "REPSOL"


@integration
def test_a_failed_capture_rolls_back_everything(pg_conn, archive, miteco_payload):
    load_pending(pg_conn, archive)
    miteco_payload["Fecha"] = "14/12/2026 13:35:22"
    stations, prices = parse_snapshot(miteco_payload)
    # The transform never emits a price of zero, so write one by hand to trip the CHECK constraint.
    write_snapshot(stations.with_columns(brand=stations["station_id"]), prices.with_columns(price_eur_l=0.0), archive)
    with pytest.raises(psycopg.errors.CheckViolation):
        load_pending(pg_conn, archive)
    assert count(pg_conn, "captures") == 1
    assert count(pg_conn, "price_changes") == 6
    assert pg_conn.execute("SELECT count(*) FROM stations WHERE brand = station_id").fetchone()[0] == 0


@integration
def test_cli_loads_and_rebuilds(database_url, archive, capsys):
    assert main(["--root", str(archive)]) == 0
    assert main(["--root", str(archive), "--rebuild"]) == 0
    assert capsys.readouterr().out.count("Loaded 1 capture(s), 6 price change(s).") == 2
    with psycopg.connect(database_url) as conn:
        assert count(conn, "price_changes") == 6


@integration
def test_rebuild_gives_the_same_history_as_loading_one_by_one(pg_conn, archive, miteco_payload):
    original = miteco_payload["ListaEESSPrecio"][0]["Precio Gasoleo A"]
    capture(miteco_payload, archive, "14/12/2026 13:35:22", set_diesel(""))
    capture(miteco_payload, archive, "14/12/2026 14:05:22", set_diesel("1,500"))
    capture(miteco_payload, archive, "14/12/2026 14:35:22")
    capture(miteco_payload, archive, "14/12/2026 15:05:22", set_diesel(original))

    def state():
        return [
            pg_conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3").fetchall()  # noqa: S608 (fixed names)
            for table in ("price_changes", "current_prices", "captures", "stations")
        ]

    loaded = load_pending(pg_conn, archive).loaded
    one_by_one = state()
    assert [n.changes for _, n in rebuild(pg_conn, archive).loaded] == [n.changes for _, n in loaded]
    assert state() == one_by_one


@integration
def test_rebuild_refuses_to_lose_captures_missing_from_the_archive(pg_conn, archive, miteco_payload, tmp_path):
    load_pending(pg_conn, archive)
    other = tmp_path / "other"
    capture(miteco_payload, other, "13/12/2026 0:00:00")
    with pytest.raises(ArchiveMismatchError):
        rebuild(pg_conn, other)
    assert count(pg_conn, "price_changes") == 6
