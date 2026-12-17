"""Weather along the trip."""

from road_trip_timmy.weather.client import OpenWeatherClient
from road_trip_timmy.weather.forecast import weather_at_stops

__all__ = ["OpenWeatherClient", "weather_at_stops"]
