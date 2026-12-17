import pytest
import requests

from road_trip_timmy.http import (
    APIError,
    InvalidAPIKeyError,
    JSONAPIClient,
    NetworkError,
    NotFoundError,
    RateLimiter,
    RateLimitError,
    ServerError,
)
from tests.conftest import FakeResponse, FakeSession


def client(*responses, **kwargs):
    return JSONAPIClient("https://example.test/api/", session=FakeSession(*responses), **kwargs)


def test_returns_json_and_builds_url():
    c = client(FakeResponse(payload={"ok": True}))
    assert c._get("/thing", params={"a": 1}) == {"ok": True}
    assert c._session.calls == [("https://example.test/api/thing", {"a": 1})]


def test_credentials_are_sent_but_never_shown():
    c = client(FakeResponse(payload={}), auth_params={"key": "secret"})
    c._get("x")
    assert c._session.calls[0][1]["key"] == "secret"
    assert "secret" not in repr(c)


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, InvalidAPIKeyError), (404, NotFoundError), (429, RateLimitError), (503, ServerError), (418, APIError)],
)
def test_status_codes_map_to_errors(status, error):
    with pytest.raises(error):
        client(FakeResponse(status=status))._get("x")


@pytest.mark.parametrize("exc", [requests.Timeout(), requests.ConnectionError(), requests.RequestException()])
def test_network_failures_become_network_error(exc):
    with pytest.raises(NetworkError):
        client(exc)._get("x")


def test_unreadable_json_is_a_server_error():
    with pytest.raises(ServerError):
        client(FakeResponse(bad_json=True))._get("x")


def test_rate_limiter_waits_when_the_window_is_full():
    now = [0.0]
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(2, period=60, clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        limiter.acquire()
    assert slept == [60.0]


def test_rate_limiter_rejects_zero_calls():
    with pytest.raises(ValueError):
        RateLimiter(0)
