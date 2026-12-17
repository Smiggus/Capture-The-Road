"""Client for the OpenWeatherMap 5-day forecast (3-hour steps), which works with a free key."""

from typing import Any

from road_trip_timmy.config import OPENWEATHER_BASE_URL
from road_trip_timmy.http import JSONAPIClient, ServerError


class OpenWeatherClient(JSONAPIClient):
    """Forecasts for a point, in metric units."""

    service_name = "weather service (OpenWeatherMap)"

    def __init__(self, api_key: str, base_url: str = OPENWEATHER_BASE_URL, **kwargs: Any) -> None:
        super().__init__(base_url, auth_params={"appid": api_key}, **kwargs)

    def forecast(self, lat: float, lon: float) -> list[dict[str, Any]]:
        """The next five days in 3-hour steps, as OpenWeatherMap's ``list`` entries."""
        payload = self._get("forecast", params={"lat": lat, "lon": lon, "units": "metric"}, what="forecast")
        entries = payload.get("list") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            raise ServerError(f"The {self.service_name} answered without a forecast.")
        return entries
