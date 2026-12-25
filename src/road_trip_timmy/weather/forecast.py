"""Weather at the time you reach each stop."""

from datetime import datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

import polars as pl

from road_trip_timmy.config import SOURCE_TIMEZONE

# A forecast step covers three hours, so a reading further than this from the arrival is not about that moment.
MAX_GAP = pl.duration(hours=2)

WEATHER_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "temp_c": pl.Float64,
    "wind_kmh": pl.Float64,
    "rain_chance": pl.Float64,
    "sky": pl.String,
}


class ForecastSource(Protocol):
    """Anything that can forecast a point; ``OpenWeatherClient`` is the real one."""

    def forecast(self, lat: float, lon: float) -> list[dict]:
        """Forecast entries in OpenWeatherMap's shape."""
        ...


def forecast_frame(entries: list[dict]) -> pl.DataFrame:
    """OpenWeatherMap entries as a frame with UTC ``at`` plus the columns of ``WEATHER_SCHEMA``."""
    rows = [
        {
            "at": datetime.fromtimestamp(e["dt"], ZoneInfo("UTC")),
            "temp_c": e["main"]["temp"],
            "wind_kmh": e["wind"]["speed"] * 3.6,  # metres per second
            "rain_chance": 100 * e.get("pop", 0.0),
            "sky": (e.get("weather") or [{}])[0].get("description", ""),
        }
        for e in entries
    ]
    return pl.DataFrame(rows, schema={"at": pl.Datetime("us", "UTC"), **WEATHER_SCHEMA})


def arrival_utc(departure: datetime, minutes: float) -> datetime:
    """Local (Madrid) departure plus minutes of driving, as a UTC time."""
    local = departure.replace(tzinfo=ZoneInfo(SOURCE_TIMEZONE)) if departure.tzinfo is None else departure
    return local.astimezone(ZoneInfo("UTC")) + timedelta(minutes=minutes)


def weather_at_stops(stops: pl.DataFrame, departure: datetime, source: ForecastSource) -> pl.DataFrame:
    """Add the forecast for each stop at its arrival time.

    The weather columns are null when the arrival is outside the forecast (more than about five
    days ahead, or in the past).

    Raises:
        APIError: The weather service failed.
    """
    rows = []
    for stop in stops.iter_rows(named=True):
        frame = forecast_frame(source.forecast(stop["lat"], stop["lon"]))
        arrival = arrival_utc(departure, stop["min_along"])
        nearest = (
            frame.with_columns((pl.col("at") - pl.lit(arrival)).abs().alias("gap"))
            .sort("gap")
            .head(1)
            .filter(pl.col("gap") <= MAX_GAP)
        )
        rows.append(
            nearest.select(*WEATHER_SCHEMA).row(0, named=True) if nearest.height else dict.fromkeys(WEATHER_SCHEMA)
        )
    return pl.concat([stops, pl.DataFrame(rows, schema=WEATHER_SCHEMA)], how="horizontal")
