"""Place search with OpenStreetMap Nominatim (public server: one request a second, identify the app)."""

from typing import Any

from road_trip_timmy.http import JSONAPIClient, RateLimiter, ServerError
from road_trip_timmy.places.cities import Place

NOMINATIM_URL = "https://nominatim.openstreetmap.org"
_LIMITER = RateLimiter(max_calls=1, period=1.0)


class NominatimClient(JSONAPIClient):
    """Finds places in Spain by name."""

    service_name = "place search (OpenStreetMap Nominatim)"

    def __init__(self, base_url: str = NOMINATIM_URL, **kwargs: Any) -> None:
        kwargs.setdefault("limiter", _LIMITER)
        super().__init__(base_url, headers={"User-Agent": "road-trip-timmy"}, **kwargs)

    def search(self, query: str, limit: int = 5) -> list[Place]:
        """Places in Spain matching ``query``, best match first. An empty query finds nothing."""
        query = query.strip()
        if not query:
            return []
        payload = self._get(
            "search", params={"q": query, "format": "jsonv2", "countrycodes": "es", "limit": limit}, what="place"
        )
        if not isinstance(payload, list):
            raise ServerError(f"The {self.service_name} sent an answer we could not read.")
        try:
            return [Place(item["display_name"], float(item["lat"]), float(item["lon"])) for item in payload]
        except (KeyError, TypeError, ValueError):
            raise ServerError(f"The {self.service_name} sent an answer we could not read.") from None
