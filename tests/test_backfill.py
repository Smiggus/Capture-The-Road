import copy
from datetime import date

import pytest

from road_trip_timmy.prices import backfill as module
from road_trip_timmy.prices.archive import list_captures, write_snapshot
from road_trip_timmy.prices.backfill import backfill, main
from road_trip_timmy.prices.client import MitecoClient
from road_trip_timmy.prices.transform import parse_snapshot
from tests.conftest import FakeResponse, FakeSession

D1, D2, D3, D4 = (date(2026, 12, day) for day in (10, 11, 12, 13))


@pytest.fixture
def day_response(miteco_payload):
    def make(day):
        payload = copy.deepcopy(miteco_payload)
        payload["Fecha"] = f"{day:%d/%m/%Y} 0:00:00"
        return FakeResponse(payload=payload)

    return make


def run(root, start, end, *responses):
    session = FakeSession(*responses)
    waits = []
    result = backfill(MitecoClient(session=session), start, end, root, sleep=waits.append)
    return result, session, waits


def test_archives_each_day_oldest_first(tmp_path, day_response):
    result, _, _ = run(tmp_path, D1, D2, day_response(D1), day_response(D2))
    assert result.written == [D1, D2]
    assert [c.day for c in list_captures(tmp_path)] == [D1, D2]


def test_skips_archived_days_and_never_touches_them(tmp_path, miteco_payload, day_response):
    miteco_payload["Fecha"] = "11/12/2026 13:05:22"
    live = write_snapshot(*parse_snapshot(miteco_payload), tmp_path)["prices"]
    before = live.read_bytes()
    result, session, _ = run(tmp_path, D1, D2, day_response(D1))
    assert (result.written, result.skipped) == ([D1], [D2])
    assert len(session.calls) == 1
    assert live.read_bytes() == before
    assert len(list_captures(tmp_path)) == 2


def test_retries_with_a_growing_wait(tmp_path, day_response):
    result, _, waits = run(tmp_path, D1, D1, FakeResponse(503), FakeResponse(503), day_response(D1))
    assert result.written == [D1]
    assert waits == [30, 60]


def test_stops_after_several_failed_days(tmp_path):
    result, session, _ = run(tmp_path, D1, D4, FakeResponse(503))
    assert result.failed == [D1, D2, D3]
    assert len(session.calls) == 12
    assert list_captures(tmp_path) == []


def test_a_day_with_no_stations_is_not_archived(tmp_path):
    empty = FakeResponse(payload={"Fecha": "10/12/2026 0:00:00", "ListaEESSPrecio": []})
    result, _, _ = run(tmp_path, D1, D1, empty)
    assert result.failed == [D1]
    assert list_captures(tmp_path) == []


def test_an_answer_for_another_day_is_not_archived(tmp_path, day_response):
    result, _, _ = run(tmp_path, D1, D1, day_response(D2))
    assert result.failed == [D1]
    assert list_captures(tmp_path) == []


def test_days_without_data_do_not_stop_the_run(tmp_path, day_response):
    empty = FakeResponse(payload={"ListaEESSPrecio": []})
    broken = FakeResponse(payload={"ListaEESSPrecio": [{}]})  # no date: cannot be parsed
    result, _, _ = run(tmp_path, D1, D4, empty, broken, empty, day_response(D4))
    assert (result.failed, result.written) == ([D1, D2, D3], [D4])


def test_cli_defaults_to_the_year_up_to_yesterday(monkeypatch, tmp_path):
    seen = {}

    def fake_backfill(client, start, end, root):
        seen.update(start=start, end=end)
        return module.BackfillResult(failed=[start])

    monkeypatch.setattr(module, "backfill", fake_backfill)
    assert main(["--root", str(tmp_path)]) == 1
    assert (seen["end"] - seen["start"]).days == 364
    assert seen["end"] < date.today()
