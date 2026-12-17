"""Shared fakes: no test touches the network. FakeSession is ported from Weather Boy."""

import json
import os
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from road_trip_timmy.prices.archive import write_snapshot
from road_trip_timmy.prices.transform import parse_snapshot
from road_trip_timmy.warehouse import connect, ensure_schema

FIXTURES = Path(__file__).parent / "fixtures"


class FakeResponse:
    def __init__(self, status=200, payload=None, bad_json=False):
        self.status_code = status
        self._payload = payload
        self._bad_json = bad_json

    def json(self):
        if self._bad_json:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    """Returns queued responses (or raises queued exceptions) and records requests."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.last_headers = None

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append((url, dict(params or {})))
        self.last_headers = headers
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def miteco_payload():
    return json.loads((FIXTURES / "miteco_sample.json").read_text(encoding="utf-8"))


@pytest.fixture
def database_url():
    """Real PostgreSQL for integration tests; they skip unless TIMMY_DATABASE_URL is set."""
    url = os.environ.get("TIMMY_DATABASE_URL")
    if not url:
        pytest.skip("TIMMY_DATABASE_URL is not set")
    # The next lines drop tables, so only ever touch a database on this machine.
    if conninfo_to_dict(url).get("host") not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("Integration tests drop tables: point TIMMY_DATABASE_URL at a throwaway database on localhost.")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP VIEW IF EXISTS price_periods")
        conn.execute("DROP TABLE IF EXISTS price_changes, current_prices, captures, stations")
    return url


@pytest.fixture
def pg_conn(database_url):
    """Autocommit connection to an empty warehouse schema."""
    with connect(database_url) as conn:
        ensure_schema(conn)
        yield conn


@pytest.fixture
def archive(miteco_payload, tmp_path):
    """A one-day Parquet archive (2026-12-14) built from the fixture payload."""
    write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    return tmp_path
