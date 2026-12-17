"""One map with the route, the stations near it (coloured by price) and the chosen stops."""

import polars as pl
import pydeck as pdk

from road_trip_timmy.optimizer import Plan
from road_trip_timmy.places import Place

ROUTE_COLOR = [40, 90, 220]
TOOLTIP = {"html": "<b>{brand}</b><br/>{price_text}<br/>{km_text}", "style": {"fontSize": "13px"}}


def station_records(candidates: pl.DataFrame) -> list[dict[str, object]]:
    """Station dots: green for the cheapest price on this trip, red for the dearest."""
    low, high = candidates.select(low=pl.min("price_eur_l"), high=pl.max("price_eur_l")).row(0)
    if low is None:
        return []
    share = pl.when(high > low).then((pl.col("price_eur_l") - low) / (high - low)).otherwise(0.0)
    return candidates.with_columns(
        color=pl.concat_list(
            (255 * share).cast(pl.Int64),
            (180 * (1 - share) + 40).cast(pl.Int64),
            pl.lit(70, pl.Int64),
            pl.lit(200, pl.Int64),
        ),
        price_text=pl.format("{} €/L", pl.col("price_eur_l").round(3)),
        km_text=pl.format("km {} of the route", pl.col("km_along").round(0).cast(pl.Int64)),
        brand=pl.col("brand").fill_null(""),
    ).to_dicts()


def stop_records(plan: Plan | None) -> list[dict[str, object]]:
    """The stops, numbered, with what to buy at each."""
    if plan is None:
        return []
    return plan.stops.with_columns(
        label=pl.col("stop_no").cast(pl.String),
        price_text=pl.format("buy {} L at {} €/L", pl.col("litres").round(1), pl.col("price_eur_l").round(3)),
        km_text=pl.format("stop {} at km {}", pl.col("stop_no"), pl.col("km_along").round(0).cast(pl.Int64)),
    ).to_dicts()


def build_deck(
    route_points: pl.DataFrame,
    candidates: pl.DataFrame,
    plan: Plan | None,
    origin: Place,
    destination: Place,
) -> pdk.Deck:
    """The whole trip on one map."""
    path = route_points.select("lon", "lat").rows()
    ends = [
        {"name": place.name, "lat": place.lat, "lon": place.lon, "color": color}
        for place, color in ((origin, [20, 150, 60, 255]), (destination, [200, 30, 30, 255]))
    ]
    stops = stop_records(plan)
    layers = [
        pdk.Layer("PathLayer", data=[{"path": path}], get_path="path", get_color=ROUTE_COLOR, width_min_pixels=5),
        pdk.Layer(
            "ScatterplotLayer",
            data=station_records(candidates),
            get_position=["lon", "lat"],
            get_fill_color="color",
            get_radius=300,
            radius_min_pixels=5,
            radius_max_pixels=9,
            pickable=True,
        ),
        pdk.Layer(
            "ScatterplotLayer",
            data=stops,
            get_position=["lon", "lat"],
            get_fill_color=[255, 255, 255, 255],
            get_line_color=[20, 20, 20, 255],
            stroked=True,
            line_width_min_pixels=3,
            get_radius=600,
            radius_min_pixels=14,
            pickable=True,
        ),
        pdk.Layer(
            "TextLayer",
            data=stops,
            get_position=["lon", "lat"],
            get_text="label",
            get_size=16,
            get_color=[0, 0, 0, 255],
            get_alignment_baseline="'center'",
        ),
        pdk.Layer(
            "ScatterplotLayer",
            data=ends,
            get_position=["lon", "lat"],
            get_fill_color="color",
            get_radius=800,
            radius_min_pixels=9,
        ),
        pdk.Layer(
            "TextLayer",
            data=ends,
            get_position=["lon", "lat"],
            get_text="name",
            get_size=15,
            get_color=[20, 20, 20, 255],
            get_pixel_offset=[0, -24],
        ),
    ]
    view = pdk.data_utils.compute_view(path[:: max(1, len(path) // 60)] + [path[-1]], view_proportion=0.9)
    return pdk.Deck(layers=layers, initial_view_state=view, tooltip=TOOLTIP, map_style="light")
