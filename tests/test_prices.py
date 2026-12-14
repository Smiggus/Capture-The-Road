from datetime import UTC, date, datetime

import polars as pl
import pytest

from road_trip_timmy.http import ServerError
from road_trip_timmy.prices.archive import latest_prices, scan_prices, write_snapshot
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


def test_archive_roundtrip_and_rerun_replaces_the_day(miteco_payload, tmp_path):
    stations, prices = parse_snapshot(miteco_payload)
    write_snapshot(stations, prices, tmp_path)
    write_snapshot(stations, prices, tmp_path)  # same day again: replaced, not duplicated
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
