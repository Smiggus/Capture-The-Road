"""How sure the plan is: a Monte Carlo over consumption and prices.

Each simulation drives the planned route once, in segments of about a kilometre, and refuels at the planned
stops up to the planned level. What varies:

- Driving: one factor per simulation for speed and style.
- Temperature: the forecast at each point plus one forecast error per simulation. Below 15 °C the car uses more.
- Wind: the forecast speed, with a random direction relative to the road per simulation (the forecast has no
  direction we could trust over a whole route). A headwind adds air drag, a tailwind takes some away.
- Noise: traffic and hills, per segment.
- Prices: each stop's price drifts by up to the station's own volatility.

All of it is one long Polars frame of simulation x segment; fuel left comes from ``cum_sum().over(...)``.
Random numbers are Polars hashes turned into normal draws (Box-Muller), so a seed gives the same result
on the same Polars version.
"""

import math
from dataclasses import dataclass

import polars as pl

from road_trip_timmy.optimizer import Trip

PLAN_COLUMNS = ("km_along", "detour_km", "price_eur_l", "tank_after_l", "cost_eur")
QUANTILES = (0.05, 0.5, 0.95)
EPS = 1e-9


@dataclass(frozen=True)
class Uncertainty:
    """How much each input can be off. Round figures for a car on Spanish motorways, not measurements."""

    driving_sd: float = 0.06  # whole trip, share of consumption: speed and driving style
    segment_sd: float = 0.03  # per segment: traffic, hills
    temp_sd_c: float = 2.0  # forecast error
    cold_per_c: float = 0.004  # extra consumption per degree below comfort_c
    comfort_c: float = 15.0
    speed_kmh: float = 100.0  # for the wind effect
    aero_share: float = 0.5  # share of motorway consumption that is air drag
    price_sd_eur_l: float = 0.01  # for stations without a volatility of their own


@dataclass(frozen=True)
class Risk:
    """What the simulations say about one plan."""

    sims: int
    planned_cost_eur: float
    cost_p5_eur: float
    cost_p50_eur: float
    cost_p95_eur: float
    breach_probability: float  # chance of going below the reserve anywhere on the trip
    stops: pl.DataFrame  # per stop and the destination: arrival fuel P5 and P50, chance of arriving below the reserve
    fuel_band: pl.DataFrame  # fuel in the tank along the route: P5, P50 and P95 per km


def _uniform(index: pl.Expr, stream: int) -> pl.Expr:
    """A uniform draw in (0, 1] for each index; each stream is an independent sequence."""
    return (index.hash(stream).cast(pl.Float64) + 0.5) / 2.0**64


def _normal(index: pl.Expr, stream: int) -> pl.Expr:
    """A standard normal draw for each index (Box-Muller)."""
    return (-2 * _uniform(index, 2 * stream).log()).sqrt() * (2 * math.pi * _uniform(index, 2 * stream + 1)).cos()


def _segments(trip: Trip, stops: pl.DataFrame, conditions: pl.DataFrame | None, segment_km: float) -> pl.DataFrame:
    """The route cut at every ``segment_km`` and at each stop, plus the detours, numbered by leg.

    Leg k ends at stop k (0-based) and the last leg at the destination. ``km`` is where a segment ends.
    """
    stop_km = stops["km_along"].to_list()
    steps = math.ceil(trip.distance_km / segment_km)
    marks = sorted({*(i * segment_km for i in range(steps)), *stop_km, trip.distance_km})
    road = pl.DataFrame({"km": marks[1:], "length_km": [b - a for a, b in zip(marks, marks[1:], strict=False)]})
    road = road.with_columns(leg=pl.Series(stop_km, dtype=pl.Float64).search_sorted(road["km"], side="left"))
    half = [d / 2 for d in stops["detour_km"].to_list()]
    detours = pl.DataFrame(
        {
            "km": stop_km * 2,
            "length_km": half * 2,
            "leg": list(range(len(stop_km))) + list(range(1, len(stop_km) + 1)),  # out to the station, back
        }
    )
    segments = (
        pl.concat([road, detours], how="diagonal_relaxed").with_columns(pl.col("leg").cast(pl.UInt32)).sort("leg", "km")
    )
    if conditions is None:
        return segments.with_columns(temp_c=pl.lit(None, pl.Float64), wind_kmh=pl.lit(0.0))
    return segments.join_asof(
        conditions.select("km", "temp_c", "wind_kmh").sort("km"), on="km", strategy="nearest"
    ).with_columns(pl.col("wind_kmh").fill_null(0.0))


def _draws(sims: int, seed: int, unc: Uncertainty) -> pl.LazyFrame:
    """One row per simulation with its trip-wide draws."""
    sim = pl.col("sim_id").cast(pl.UInt64) + seed * 1_000_003
    return pl.LazyFrame({"sim_id": pl.int_range(sims, dtype=pl.UInt32, eager=True)}).with_columns(
        driving=1 + unc.driving_sd * _normal(sim, 1),
        temp_error=unc.temp_sd_c * _normal(sim, 2),
        head_share=(2 * math.pi * _uniform(sim, 6)).cos(),  # share of the wind blowing against the car
    )


def _drive(
    trip: Trip, segments: pl.DataFrame, draws: pl.LazyFrame, levels: list[float], seed: int, unc: Uncertainty
) -> pl.LazyFrame:
    """Every simulation x segment, with the fuel in the tank at the end of the segment."""
    temp = pl.col("temp_c").fill_null(unc.comfort_c) + pl.col("temp_error")
    cold = 1 + unc.cold_per_c * (unc.comfort_c - temp).clip(lower_bound=0)
    airspeed = (unc.speed_kmh + pl.col("wind_kmh") * pl.col("head_share")) / unc.speed_kmh
    wind = 1 - unc.aero_share + unc.aero_share * airspeed**2
    row = pl.col("sim_id").cast(pl.UInt64) * len(segments) + pl.col("seg") + seed * 7_919
    noise = (1 + unc.segment_sd * _normal(row, 4)).clip(lower_bound=0.5)
    used = trip.l_per_km * pl.col("length_km") * pl.col("driving") * cold * wind * noise
    start = pl.Series("start_l", levels, dtype=pl.Float64)
    return (
        draws.join(segments.lazy().with_row_index("seg"), how="cross")
        .join(pl.LazyFrame({"leg": pl.int_range(len(levels), dtype=pl.UInt32, eager=True), "start_l": start}), on="leg")
        .with_columns(fuel_l=pl.col("start_l") - used.cum_sum().over("sim_id", "leg", order_by="seg"))
        .select("sim_id", "leg", "seg", "km", "fuel_l")
    )


def _quantiles(col: str, prefix: str) -> list[pl.Expr]:
    return [pl.col(col).quantile(q).alias(f"{prefix}_p{round(q * 100)}") for q in QUANTILES]


def simulate(
    trip: Trip,
    stops: pl.DataFrame,
    conditions: pl.DataFrame | None = None,
    price_sd: pl.DataFrame | None = None,
    sims: int = 10_000,
    seed: int = 0,
    segment_km: float = 1.0,
    uncertainty: Uncertainty | None = None,
) -> Risk:
    """Drive one plan ``sims`` times and summarise the spread of cost and of fuel left.

    Args:
        trip: The trip the plan was made for.
        stops: The plan's stops (``Plan.stops``): ``km_along``, ``detour_km``, ``price_eur_l``, ``tank_after_l``
            and ``cost_eur``, plus ``station_id`` when ``price_sd`` is given. At each stop the car is filled up to
            ``tank_after_l``.
        conditions: Weather along the route: ``km``, ``temp_c`` and ``wind_kmh``. Each segment takes the
            nearest row. Without it, the trip is at comfort temperature with no wind.
        price_sd: ``station_id`` and ``price_sd_eur_l`` (for example ``volatility`` from the price insights).
        sims: Number of simulations.
        seed: Same seed, same result.
        segment_km: Length of a segment.
        uncertainty: The size of each shock; defaults to ``Uncertainty()``.

    Raises:
        ValueError: ``sims`` or ``segment_km`` is not positive, or a plan column is missing.
    """
    if sims < 1 or segment_km <= 0:
        raise ValueError("sims and segment_km must be positive")
    missing = [col for col in PLAN_COLUMNS if col not in stops.columns]
    if missing:
        raise ValueError(f"stops is missing the columns {', '.join(missing)}")
    unc = uncertainty or Uncertainty()
    stops = stops.sort("km_along")
    levels = [trip.start_fuel_l, *stops["tank_after_l"].to_list()]
    segments = _segments(trip, stops, conditions, segment_km)
    drive = _drive(trip, segments, _draws(sims, seed, unc), levels, seed, unc)
    arrivals_lf = drive.group_by("sim_id", "leg").agg(arrival_l=pl.col("fuel_l").sort_by("seg").last())
    band_lf = drive.group_by("leg", "km").agg(_quantiles("fuel_l", "fuel")).sort("km", "leg")
    arrivals, band = pl.collect_all([arrivals_lf, band_lf])
    costs = _costs(arrivals, stops, price_sd, seed, unc)
    breach = arrivals.group_by("sim_id").agg(breach=(pl.col("arrival_l") < trip.reserve_l - EPS).any())
    cost_q = costs.select(_quantiles("cost_eur", "cost")).row(0)
    return Risk(
        sims=sims,
        planned_cost_eur=float(stops.select(pl.col("cost_eur").sum()).item()),
        cost_p5_eur=cost_q[0],
        cost_p50_eur=cost_q[1],
        cost_p95_eur=cost_q[2],
        breach_probability=float(breach.select(pl.col("breach").mean()).item()),
        stops=_stop_table(arrivals, stops, trip),
        fuel_band=band,
    )


def _costs(
    arrivals: pl.DataFrame, stops: pl.DataFrame, price_sd: pl.DataFrame | None, seed: int, unc: Uncertainty
) -> pl.DataFrame:
    """What each simulation pays: at each stop, the litres to get back to the planned level at a drifted price."""
    plan = stops.with_row_index("leg").with_columns(pl.col("leg").cast(pl.UInt32))
    if price_sd is not None:
        plan = plan.join(price_sd.select("station_id", "price_sd_eur_l"), on="station_id", how="left")
    else:
        plan = plan.with_columns(price_sd_eur_l=pl.lit(None, pl.Float64))
    sd = pl.col("price_sd_eur_l").fill_null(unc.price_sd_eur_l)
    draw = pl.col("sim_id").cast(pl.UInt64) * (len(stops) + 1) + pl.col("leg") + seed * 104_729
    paid = (
        arrivals.join(plan.select("leg", "price_eur_l", "tank_after_l", "price_sd_eur_l"), on="leg")
        .with_columns(price=(pl.col("price_eur_l") + sd * _normal(draw, 5)).clip(lower_bound=0))
        .with_columns(cost_eur=(pl.col("tank_after_l") - pl.col("arrival_l").clip(lower_bound=0)) * pl.col("price"))
        .group_by("sim_id")
        .agg(pl.col("cost_eur").sum())
    )
    # Plans without stops pay nothing in every simulation.
    every = arrivals.select("sim_id").unique()
    return every.join(paid, on="sim_id", how="left").with_columns(pl.col("cost_eur").fill_null(0.0))


def _stop_table(arrivals: pl.DataFrame, stops: pl.DataFrame, trip: Trip) -> pl.DataFrame:
    """One row per stop and one for the destination."""
    names = stops.get_column("brand", default=pl.Series([None] * stops.height, dtype=pl.String))
    where = pl.DataFrame(
        {
            "leg": pl.Series(range(stops.height + 1), dtype=pl.UInt32),
            "place": [*names.fill_null("Station").to_list(), "Destination"],
            "km": [*stops["km_along"].to_list(), trip.distance_km],
        }
    )
    summary = arrivals.group_by("leg").agg(
        *_quantiles("arrival_l", "arrival")[:2],
        below_reserve=(pl.col("arrival_l") < trip.reserve_l - EPS).mean(),
    )
    return where.join(summary, on="leg").sort("leg").drop("leg")
