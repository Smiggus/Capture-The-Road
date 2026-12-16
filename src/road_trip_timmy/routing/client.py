"""Client for the OSRM route service."""

from typing import Any

import requests

from road_trip_timmy.config import OSRM_BASE_URL
from road_trip_timmy.http import JSONAPIClient, NotFoundError, RateLimiter, ServerError

# (latitude, longitude) in degrees.
Coordinate = tuple[float, float]

# OSRM answers these with HTTP 400 when the request is fine but no road connects the points.
_NO_ROUTE_CODES = {"NoRoute", "NoSegment"}

# Shared by every client in the process: the demo server asks for light use.
_LIMITER = RateLimiter(max_calls=1, period=1.0)


class OSRMClient(JSONAPIClient):
    """Driving routes from an OSRM server."""

    service_name = "route service (OSRM)"

    def __init__(self, base_url: str = OSRM_BASE_URL, **kwargs: Any) -> None:
        kwargs.setdefault("limiter", _LIMITER)
        super().__init__(base_url, headers={"User-Agent": "road-trip-timmy"}, **kwargs)

    def route(self, origin: Coordinate, destination: Coordinate) -> dict[str, Any]:
        """Fastest driving route. Returns OSRM's route object with full GeoJSON geometry and durations."""
        # OSRM wants longitude first.
        path = ";".join(f"{lon:.5f},{lat:.5f}" for lat, lon in (origin, destination))
        payload = self._get(
            f"route/v1/driving/{path}",
            params={"overview": "full", "geometries": "geojson", "annotations": "duration"},
            what="route",
        )
        if not isinstance(payload, dict) or payload.get("code") != "Ok" or not payload.get("routes"):
            raise ServerError(f"The {self.service_name} answered without a route.")
        route: dict[str, Any] = payload["routes"][0]
        return route

    def _check_status(self, response: requests.Response, what: str) -> None:
        if response.status_code == 400 and _error_code(response) in _NO_ROUTE_CODES:
            raise NotFoundError("No driving route connects those two points.")
        super()._check_status(response, what)


def _error_code(response: requests.Response) -> str | None:
    try:
        code: str | None = response.json().get("code")
        return code
    except (ValueError, AttributeError):
        return None
