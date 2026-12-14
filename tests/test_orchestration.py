from contextlib import contextmanager

import dagster as dg
import psycopg
import pytest

from road_trip_timmy.orchestration import definitions
from road_trip_timmy.orchestration.definitions import (
    Postgres,
    PriceArchive,
    defs,
    fuel_price_snapshot,
    fuel_prices_postgres,
)
from road_trip_timmy.prices.archive import scan_prices
from road_trip_timmy.warehouse import LoadCounts, LoadReport


class FixtureMiteco(dg.ConfigurableResource):
    payload: dict

    def fetch(self) -> dict:
        return self.payload


class FakePostgres(dg.ConfigurableResource):
    """Hands the asset a placeholder connection, so no database is needed."""

    @contextmanager
    def connection(self):
        yield "fake-connection"


def test_definitions_load():
    repo = defs.get_repository_def()
    job = repo.get_job("price_capture_job")
    assert {key.to_user_string() for key in job.asset_layer.executable_asset_keys} == {
        "fuel_price_snapshot",
        "fuel_prices_postgres",
    }
    schedule = repo.get_schedule_def("price_capture_job_schedule")
    assert (schedule.cron_schedule, schedule.execution_timezone) == ("7,37 * * * *", "Europe/Madrid")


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


def test_postgres_asset_loads_pending_captures(monkeypatch, miteco_payload, tmp_path):
    calls = []

    def fake_load_pending(conn, root):
        calls.append((conn, root))
        return LoadReport(loaded=[(None, LoadCounts(stations=3, prices=6, changes=2))], needs_rebuild=1)

    monkeypatch.setattr(definitions, "load_pending", fake_load_pending)
    result = dg.materialize(
        [fuel_price_snapshot, fuel_prices_postgres],
        resources={
            "miteco": FixtureMiteco(payload=miteco_payload),
            "archive": PriceArchive(root=str(tmp_path)),
            "postgres": FakePostgres(),
        },
    )
    assert result.success
    assert calls == [("fake-connection", tmp_path)]
    meta = result.asset_materializations_for_node("fuel_prices_postgres")[0].metadata
    assert meta["captures_loaded"].value == 1
    assert meta["price_changes"].value == 2
    assert meta["needs_rebuild"].value == 1


def test_postgres_asset_fails_without_retry_when_the_archive_is_empty(tmp_path):
    with pytest.raises(dg.Failure, match="no captures"):
        dg.materialize(
            [fuel_prices_postgres],
            resources={"archive": PriceArchive(root=str(tmp_path)), "postgres": FakePostgres()},
        )


def test_postgres_asset_has_a_retry_policy_and_depends_on_the_snapshot():
    spec = fuel_prices_postgres.specs_by_key[dg.AssetKey("fuel_prices_postgres")]
    assert fuel_prices_postgres.op.retry_policy.max_retries == 3
    assert [dep.asset_key for dep in spec.deps] == [dg.AssetKey("fuel_price_snapshot")]


@pytest.mark.integration
def test_both_assets_end_to_end_against_postgres(database_url, miteco_payload, tmp_path):
    resources = {
        "miteco": FixtureMiteco(payload=miteco_payload),
        "archive": PriceArchive(root=str(tmp_path)),
        "postgres": Postgres(database_url=database_url),
    }
    for _ in range(2):  # the second run must give the same rows
        assert dg.materialize([fuel_price_snapshot, fuel_prices_postgres], resources=resources).success
    with psycopg.connect(database_url) as conn:
        assert conn.execute("SELECT count(*) FROM price_changes").fetchone()[0] == 6
        assert conn.execute("SELECT count(*) FROM stations").fetchone()[0] == 3
