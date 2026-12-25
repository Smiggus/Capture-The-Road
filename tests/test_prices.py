from datetime import UTC, date, datetime

import polars as pl
import pytest

from road_trip_timmy.http import ServerError
from road_trip_timmy.prices.archive import (
    has_day,
    latest_prices,
    list_captures,
    scan_prices,
    write_snapshot,
)
from road_trip_timmy.prices.client import MitecoClient
from road_trip_timmy.prices.transform import parse_snapshot, snapshot_time, spanish_decimal
from tests.conftest import FakeResponse, FakeSession


def test_spanish_decimal():
    out = pl.DataFrame({"v": ["1,459", " 2,5 ", "", None]}).select(spanish_decimal("v"))["v"].to_list()
    assert out == [1.459, 2.5, None, None]


def test_snapshot_time_is_madrid_local_converted_to_utc(miteco_payload):
    assert snapshot_time(miteco_payload) == datetime(2026, 12, 14, 12, 5, 22, tzinfo=UTC)


def test_stations_are_parsed_with_float_coordinates(miteco_payload):
    stations, _ = parse_snapshot(miteco_payload)
    assert stations.height == 3
    assert stations.schema["lat"] == pl.Float64
    madrid = stations.filter(pl.col("station_id") == "1001").row(0, named=True)
    assert madrid["lat"] == pytest.approx(40.421944)
    assert madrid["lon"] == pytest.approx(-3.688611)
    assert madrid["brand"] == "REPSOL"


def test_prices_are_long_and_skip_empty_values(miteco_payload):
    _, prices = parse_snapshot(miteco_payload)
    assert set(prices.columns) == {"station_id", "fuel", "price_eur_l", "snapshot_ts"}
    # 4 prices at Madrid, 2 at Valencia, none at the station with empty prices
    assert prices.height == 6
    assert "3003" not in prices["station_id"].to_list()
    diesel = prices.filter((pl.col("station_id") == "2002") & (pl.col("fuel") == "Gasoleo A"))
    assert diesel["price_eur_l"].item() == pytest.approx(1.399)


def test_unknown_price_fields_are_kept(miteco_payload):
    miteco_payload["ListaEESSPrecio"][0]["Precio Hidrogeno"] = "12,50"
    _, prices = parse_snapshot(miteco_payload)
    assert "Hidrogeno" in prices["fuel"].to_list()


def test_archive_roundtrip_and_rerun_replaces_the_capture(miteco_payload, tmp_path):
    stations, prices = parse_snapshot(miteco_payload)
    write_snapshot(stations, prices, tmp_path)
    write_snapshot(stations, prices, tmp_path)  # same capture again: replaced, not duplicated
    archived = scan_prices(tmp_path).collect()
    assert archived.height == prices.height
    assert archived["snapshot_date"].cast(pl.Date).unique().to_list() == [date(2026, 12, 14)]


def test_latest_prices_joins_station_location(miteco_payload, tmp_path):
    write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    diesel = latest_prices("Gasoleo A", tmp_path)
    assert diesel.height == 2
    assert diesel["lat"].null_count() == 0


def test_client_returns_the_payload(miteco_payload):
    session = FakeSession(FakeResponse(payload=miteco_payload))
    assert MitecoClient(session=session).fetch_land_stations() is miteco_payload
    assert session.calls[0][0].endswith("/EstacionesTerrestres/")


@pytest.mark.parametrize("payload", [{"Fecha": "x"}, {"ListaEESSPrecio": [], "ResultadoConsulta": "ERROR"}])
def test_client_rejects_bad_payloads(payload):
    with pytest.raises(ServerError):
        MitecoClient(session=FakeSession(FakeResponse(payload=payload))).fetch_land_stations()


def test_each_capture_of_a_day_is_kept_and_latest_uses_the_newest(miteco_payload, tmp_path):
    write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    miteco_payload["Fecha"] = "14/12/2026 13:35:22"
    miteco_payload["ListaEESSPrecio"][0]["Precio Gasoleo A"] = "1,111"
    write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    assert [c.ts.minute for c in list_captures(tmp_path)] == [5, 35]
    assert scan_prices(tmp_path).collect().height == 12
    latest = latest_prices("Gasoleo A", tmp_path)
    assert latest.height == 2
    assert latest.filter(pl.col("station_id") == "1001")["price_eur_l"].item() == pytest.approx(1.111)


def test_archive_written_before_timestamped_names_is_still_read(miteco_payload, tmp_path):
    for path in write_snapshot(*parse_snapshot(miteco_payload), tmp_path).values():
        path.rename(path.with_name("part.parquet"))
    (only,) = list_captures(tmp_path)
    assert only.ts == datetime(2026, 12, 14, 12, 5, 22, tzinfo=UTC)
    assert has_day(tmp_path, date(2026, 12, 14))
    assert latest_prices("Gasoleo A", tmp_path).height == 2


def test_latest_prices_skips_a_day_without_a_finished_capture(miteco_payload, tmp_path):
    write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    started = tmp_path / "prices" / "snapshot_date=2026-12-15"
    started.mkdir()
    (started / "part-20261215T000722Z.tmp").touch()  # first capture of the next day, still being written
    assert latest_prices("Gasoleo A", tmp_path).height == 2


def test_latest_prices_of_an_empty_archive(tmp_path):
    with pytest.raises(FileNotFoundError):
        latest_prices("Gasoleo A", tmp_path)


def test_client_asks_history_by_spanish_date(miteco_payload):
    session = FakeSession(FakeResponse(payload=miteco_payload))
    MitecoClient(session=session).fetch_land_stations_on(date(2026, 1, 5))
    assert session.calls[0][0].endswith("/EstacionesTerrestresHist/05-01-2026")


@pytest.mark.parametrize("utc_hour", [0, 1])
def test_the_repeated_hour_in_october_takes_the_reading_nearest_to_now(utc_hour):
    now = datetime(2026, 10, 25, utc_hour, 8, tzinfo=UTC)
    assert snapshot_time({"Fecha": "25/10/2026 02:07:00"}, now) == datetime(2026, 10, 25, utc_hour, 7, tzinfo=UTC)
