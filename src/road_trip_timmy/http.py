"""Generic JSON API client, rate limiter and error classes.

Ported from Weather Boy (``weather_insights.extract``): the provider-independent part only.
Each provider (MITECO, OSRM, OpenWeatherMap) subclasses ``JSONAPIClient``.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import requests


class APIError(Exception):
    """Base class for every error raised by an API client."""


class InvalidAPIKeyError(APIError):
    """The provider rejected the credentials (HTTP 401/403)."""


class NotFoundError(APIError):
    """The provider does not know the requested resource (HTTP 404)."""


class RateLimitError(APIError):
    """Too many requests (HTTP 429)."""


class NetworkError(APIError):
    """Could not reach the provider (timeout, DNS, connection refused...)."""


class ServerError(APIError):
    """The provider failed (HTTP 5xx) or returned something we cannot understand."""


class RateLimiter:
    """Sliding-window limiter shared by every thread: at most ``max_calls`` per ``period`` seconds."""

    def __init__(
        self,
        max_calls: int,
        period: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_calls < 1:
            raise ValueError("max_calls must be at least 1")
        self.max_calls, self.period = max_calls, period
        self._clock, self._sleep = clock, sleep
        self._starts: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        """Block until a call is allowed, then record it."""
        while True:
            with self._lock:
                now = self._clock()
                while self._starts and now - self._starts[0] >= self.period:
                    self._starts.popleft()
                if len(self._starts) < self.max_calls:
                    self._starts.append(now)
                    return
                wait = self.period - (now - self._starts[0])
            self._sleep(max(wait, 0.01))  # sleep outside the lock so other threads are not blocked


class JSONAPIClient:
    """Reusable GET-JSON client with provider-independent error handling."""

    service_name = "service"  # how error messages refer to the provider; subclasses override

    def __init__(
        self,
        base_url: str,
        auth_params: dict[str, Any] | None = None,
        timeout: float = 30.0,
        session: requests.Session | None = None,
        limiter: RateLimiter | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._headers = dict(headers or {})
        self._limiter = limiter
        # Name-mangled on purpose: credentials are only attached inside _get().
        self.__auth_params = dict(auth_params or {})
        self._session = session or requests.Session()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self.base_url!r})"  # never includes credentials

    def _get(self, endpoint: str, params: dict[str, Any] | None = None, what: str = "resource") -> Any:
        """GET ``endpoint`` and return parsed JSON, translating every failure into an APIError."""
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        query = {**(params or {}), **self.__auth_params}
        if self._limiter is not None:
            self._limiter.acquire()
        try:
            response = self._session.get(url, params=query, timeout=self.timeout, headers=self._headers or None)
        except requests.Timeout:
            raise NetworkError(f"The {self.service_name} took too long to answer. Try again.") from None
        except requests.ConnectionError:
            raise NetworkError(f"Could not reach the {self.service_name}. Check your internet connection.") from None
        except requests.RequestException as exc:
            # `from None` and no str(exc): the exception text can contain the full URL with a key.
            raise NetworkError(
                f"Network problem while contacting the {self.service_name} ({type(exc).__name__})."
            ) from None
        self._check_status(response, what)
        try:
            return response.json()
        except ValueError:
            raise ServerError(f"The {self.service_name} sent a response we could not read.") from None

    def _rejected_message(self, status: int) -> str:
        return f"The {self.service_name} refused the request (HTTP {status})."

    def _check_status(self, response: requests.Response, what: str) -> None:
        status = response.status_code
        if status == 200:
            return
        if status in (401, 403):
            raise InvalidAPIKeyError(self._rejected_message(status))
        if status == 404:
            raise NotFoundError(f"The {self.service_name} could not find that {what}.")
        if status == 429:
            raise RateLimitError(f"Too many requests to the {self.service_name}. Wait a minute and retry.")
        if status >= 500:
            raise ServerError(f"The {self.service_name} is having problems (HTTP {status}). Try again later.")
        raise APIError(f"Unexpected answer from the {self.service_name} (HTTP {status}).")
