import dagster as dg
import pytest

from road_trip_timmy.orchestration.definitions import PriceArchive, defs, fuel_price_snapshot
from road_trip_timmy.prices.archive import scan_prices


class FixtureMiteco(dg.ConfigurableResource):
    payload: dict

    def fetch(self) -> dict:
        return self.payload


def test_definitions_load():
    repo = defs.get_repository_def()
    assert repo.get_job("daily_prices_job")
    assert repo.get_schedule_def("daily_prices_job_schedule").execution_timezone == "Europe/Madrid"


def test_snapshot_asset_writes_the_archive(miteco_payload, tmp_path):
    result = dg.materialize(
        [fuel_price_snapshot],
        resources={"miteco": FixtureMiteco(payload=miteco_payload), "archive": PriceArchive(root=str(tmp_path))},
    )
    assert result.success
    meta = result.asset_materializations_for_node("fuel_price_snapshot")[0].metadata
    assert meta["stations"].value == 3
    assert scan_prices(tmp_path).collect().height == 6


def test_empty_snapshot_fails(miteco_payload, tmp_path):
    miteco_payload["ListaEESSPrecio"] = []
    with pytest.raises(dg.Failure):
        dg.materialize(
            [fuel_price_snapshot],
            resources={"miteco": FixtureMiteco(payload=miteco_payload), "archive": PriceArchive(root=str(tmp_path))},
        )
