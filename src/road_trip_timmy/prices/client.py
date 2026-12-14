"""Client for the MITECO fuel price REST API (every station in Spain, no key needed)."""

from datetime import date
from typing import Any

from road_trip_timmy.config import MITECO_BASE_URL, REQUEST_TIMEOUT_S
from road_trip_timmy.http import JSONAPIClient, ServerError


class MitecoClient(JSONAPIClient):
    """MITECO price service client."""

    service_name = "fuel price service (MITECO)"

    def __init__(self, base_url: str = MITECO_BASE_URL, timeout: float = REQUEST_TIMEOUT_S, **kwargs: Any) -> None:
        super().__init__(base_url, timeout=timeout, headers={"Accept": "application/json"}, **kwargs)

    def fetch_land_stations(self) -> dict[str, Any]:
        """Current prices at every land station. Returns the raw payload."""
        return self._station_list("EstacionesTerrestres/", what="station list")

    def fetch_land_stations_on(self, day: date) -> dict[str, Any]:
        """Prices at every land station on a past day. Returns the raw payload."""
        return self._station_list(f"EstacionesTerrestresHist/{day:%d-%m-%Y}", what=f"price list for {day}")

    def _station_list(self, endpoint: str, what: str) -> dict[str, Any]:
        payload = self._get(endpoint, what=what)
        if not isinstance(payload, dict) or "ListaEESSPrecio" not in payload:
            raise ServerError("The fuel price service answered without a station list.")
        if str(payload.get("ResultadoConsulta", "OK")).upper() != "OK":
            raise ServerError(f"The fuel price service reported: {payload.get('ResultadoConsulta')}")
        return payload
