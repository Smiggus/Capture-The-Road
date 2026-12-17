"""Streamlit page. Run with ``streamlit run src/road_trip_timmy/app/main.py``."""

from datetime import date, datetime, time

import polars as pl
import streamlit as st

from road_trip_timmy.app.map import build_deck
from road_trip_timmy.app.trip import TripResult, load_prices, plan_trip
from road_trip_timmy.config import OPENWEATHER_API_KEY
from road_trip_timmy.http import APIError
from road_trip_timmy.optimizer import Plan
from road_trip_timmy.places import CITIES, NominatimClient, Place, city
from road_trip_timmy.vehicles import PRESETS, Car
from road_trip_timmy.vehicles.presets import DIESEL, PETROL, preset
from road_trip_timmy.weather import OpenWeatherClient, weather_at_stops

OTHER_PLACE = "Another place (search)..."
FUELS = {DIESEL: "Diesel", PETROL: "Petrol 95"}


@st.cache_data(ttl=3600, show_spinner=False)
def search_places(query: str) -> list[Place]:
    """Place search, cached so that reruns of the page do not repeat the request."""
    return NominatimClient().search(query)


@st.cache_data(ttl=1800, show_spinner=False)
def forecast_for(lat: float, lon: float) -> list[dict]:
    """Forecast for a point rounded to about a kilometre, cached so that reruns do not spend API calls."""
    return OpenWeatherClient(OPENWEATHER_API_KEY).forecast(lat, lon)


class CachedForecasts:
    """The page's forecast source: OpenWeatherMap through the cache."""

    def forecast(self, lat: float, lon: float) -> list[dict]:
        """Forecast entries for a point."""
        return forecast_for(round(lat, 2), round(lon, 2))


@st.cache_data(ttl=300, show_spinner=False)
def prices_for(fuel: str) -> tuple[pl.DataFrame, str]:
    """Latest prices for a fuel, cached for five minutes."""
    return load_prices(fuel)


def place_picker(label: str, default: str, key: str) -> Place | None:
    """A city dropdown that also lets the user search for any other place in Spain."""
    names = [p.name for p in CITIES]
    choice = st.selectbox(label, [*names, OTHER_PLACE], index=names.index(default), key=key)
    if choice != OTHER_PLACE:
        return city(choice)
    query = st.text_input(f"Search for the {label.lower()}", key=f"{key}_query")
    if not query.strip():
        st.caption("Type a place name.")
        return None
    try:
        found = search_places(query)
    except APIError as error:
        st.error(str(error))
        return None
    if not found:
        st.warning("No place with that name in Spain.")
        return None
    index = st.selectbox("Matches", range(len(found)), format_func=lambda i: found[i].name, key=f"{key}_match")
    return found[index]


def car_picker() -> Car:
    """Car preset plus the numbers it sets, which the user can change."""
    car = preset(st.selectbox("Car", [c.name for c in PRESETS]))
    fuels = list(FUELS)
    fuel = st.selectbox(
        "Fuel", fuels, index=fuels.index(car.fuel), format_func=lambda f: FUELS[f], key=f"fuel_{car.name}"
    )
    tank = st.number_input("Tank (litres)", 10.0, 150.0, car.tank_l, 1.0, key=f"tank_{car.name}")
    use = st.number_input("Consumption (L/100 km)", 2.0, 30.0, car.l_per_100km, 0.1, key=f"use_{car.name}")
    return Car(car.name, fuel or car.fuel, tank, use)


def hours_minutes(minutes: float) -> str:
    """90 -> '1 h 30 min'."""
    whole = round(minutes)
    return f"{whole // 60} h {whole % 60:02d} min"


def money(value: float) -> str:
    """12.3 -> '12.30 €'."""
    return f"{value:.2f} €"


def stop_table(plan: Plan, departure: datetime, weather: pl.DataFrame | None = None) -> pl.DataFrame:
    """The plan as the table the user reads, with the weather at arrival when ``weather_at_stops`` gave it."""
    stops = plan.stops if weather is None else weather
    table = stops.select(
        pl.col("stop_no").alias("Stop"),
        pl.col("brand").alias("Station"),
        pl.col("km_along").round(0).cast(pl.Int64).alias("Km"),
        (pl.lit(departure) + pl.duration(minutes=pl.col("min_along").round(0).cast(pl.Int64)))
        .dt.strftime("%a %H:%M")
        .alias("Arrive"),
        pl.col("price_eur_l").round(3).alias("€/L"),
        pl.col("litres").round(1).alias("Litres"),
        (pl.col("cost_eur") + pl.col("detour_cost_eur")).round(2).alias("Cost €"),
        pl.col("detour_km").round(1).alias("Detour km"),
    )
    if weather is None:
        return table
    return table.with_columns(
        weather["temp_c"].round(0).alias("Temp °C"),
        weather["wind_kmh"].round(0).alias("Wind km/h"),
        weather["rain_chance"].round(0).alias("Rain %"),
        weather["sky"].str.to_titlecase().alias("Sky"),
    )


def show_savings(result: TripResult) -> None:
    """Cost of the plan and what it saves against the two ways of refuelling without one."""
    plans = result.plans
    cheapest = plans.cheapest
    if cheapest is None:
        return
    first, second, third = st.columns(3)
    first.metric("Cost of the cheapest plan", money(cheapest.total_cost_eur))
    for column, label, baseline in (
        (second, "Saving vs filling at 25% tank", plans.fill_at_quarter),
        (third, "Saving vs cheapest station in reach", plans.cheapest_in_reach),
    ):
        if baseline is None:
            column.metric(label, "n/a", help="That way of refuelling would run out of fuel on this route.")
        else:
            saving = baseline.total_cost_eur - cheapest.total_cost_eur
            # With a full tank nothing is bought at all, so there is nothing to take a percentage of.
            cost = baseline.total_cost_eur
            share = f"{100 * saving / cost:.0f}% of {money(cost)}" if cost > 0 else None
            column.metric(label, money(saving), share)


def stop_weather(plan: Plan, departure: datetime) -> pl.DataFrame | None:
    """Forecast at each stop, or None when there is no key or the weather service fails (the page still works)."""
    if not OPENWEATHER_API_KEY:
        st.caption("Set OPENWEATHER_API_KEY to see the weather at each stop.")
        return None
    try:
        return weather_at_stops(plan.stops, departure, CachedForecasts())
    except APIError as error:
        st.caption(f"Weather is not available right now: {error}")
        return None


def show_trip(result: TripResult, origin: Place, destination: Place, departure: datetime, source: str) -> None:
    """Numbers, the map and the stop table."""
    plan = result.plans.cheapest
    route = result.route
    first, second, third = st.columns(3)
    first.metric("Distance", f"{route.distance_km:.0f} km")
    second.metric("Driving time", hours_minutes(route.duration_min))
    third.metric("Stations within reach of the route", f"{result.candidates.height}")
    if plan is None:
        st.error(
            "No plan: some gaps between stations are too long for this tank and reserve. "
            "Try a larger tank, a smaller reserve or a wider search around the route."
        )
    else:
        show_savings(result)
        st.pydeck_chart(build_deck(route.points, result.candidates, plan, origin, destination), height=560)
        if plan.stops.is_empty():
            st.success("No stop needed: you reach the destination above the reserve.")
        else:
            st.subheader("Where to stop")
            weather = stop_weather(plan, departure)
            st.dataframe(stop_table(plan, departure, weather), hide_index=True, width="stretch")
            st.caption("Cost includes the fuel burned on the detour. Weather is the forecast for when you arrive.")
    st.caption(
        f"Prices: {source}. Dots are stations near the route, green cheap to red dear. "
        "Routing by OSRM. Map data © OpenStreetMap contributors."
    )


def main() -> None:
    """Draw the page."""
    st.set_page_config(page_title="Road Trip Timmy", page_icon="⛽", layout="wide")
    st.title("Road Trip Timmy")
    st.write("The cheapest places to refuel on a road trip in Spain, for your car.")
    with st.sidebar:
        origin = place_picker("Origin", "Madrid", "origin")
        destination = place_picker("Destination", "Valencia", "destination")
        car = car_picker()
        start_pct = st.slider("Fuel in the tank at the start", 5, 100, 30, format="%d%%")
        reserve = st.number_input("Never go below (litres)", 2.0, 30.0, 5.0, 0.5)
        corridor = st.slider("Look for stations within (km of the route)", 1, 15, 5)
        day = st.date_input("Leave on", date.today())
        at = st.time_input("Leave at", time(8, 0))
    if origin is None or destination is None:
        st.info("Choose where the trip starts and ends.")
        return
    try:
        prices, source = prices_for(car.fuel)
        with st.spinner("Planning..."):
            result = plan_trip(origin, destination, car, prices, start_pct / 100, reserve, float(corridor))
    except (ValueError, APIError, FileNotFoundError) as error:
        st.error(str(error))
        return
    show_trip(result, origin, destination, datetime.combine(day, at), source)


if __name__ == "__main__":  # streamlit runs the script as __main__
    main()
