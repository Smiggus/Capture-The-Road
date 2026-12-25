"""What every refuelling strategy shares: the trip, the stations it may use, and the plan it returns.

Inside the strategies, fuel is counted in usable litres, above the reserve, so "empty" means "at the reserve".
Plans report litres actually in the tank.
"""

from dataclasses import dataclass

import polars as pl

from road_trip_timmy.vehicles import Car

REQUIRED_COLUMNS = ("station_id", "km_along", "detour_km", "price_eur_l")

# Node numbers: stations are 0 .. n-1 in driving order, the origin is START and the destination is n.
START = -1

# Slack for float comparisons of litres.
EPS = 1e-9


class InfeasibleTripError(ValueError):
    """No sequence of stops gets the car to the destination without going below the reserve."""


@dataclass(frozen=True)
class Trip:
    """One trip for one car. The car never plans to go below ``reserve_l`` litres."""

    car: Car
    distance_km: float
    start_fuel_l: float
    reserve_l: float

    def __post_init__(self) -> None:
        tank = self.car.tank_l
        if not self.distance_km > 0:
            raise ValueError("The trip distance must be positive.")
        if not 0 <= self.reserve_l < tank:
            raise ValueError("The reserve must be at least 0 and smaller than the tank.")
        if not self.reserve_l <= self.start_fuel_l <= tank:
            raise ValueError("The starting fuel must be between the reserve and the tank size.")

    @property
    def l_per_km(self) -> float:
        """Consumption in litres per km."""
        return self.car.l_per_100km / 100

    @property
    def usable_l(self) -> float:
        """Litres a full tank holds above the reserve."""
        return self.car.tank_l - self.reserve_l

    @property
    def start_usable_l(self) -> float:
        """Litres above the reserve at the start."""
        return self.start_fuel_l - self.reserve_l


@dataclass(frozen=True)
class Candidates:
    """The stations a plan may use, in driving order, as plain lists for the search loops."""

    trip: Trip
    frame: pl.DataFrame
    km: list[float]
    detour: list[float]
    price: list[float]

    @property
    def end(self) -> int:
        """Node number of the destination."""
        return len(self.km)

    def km_at(self, node: int) -> float:
        """Where a node is along the route."""
        if node == START:
            return 0.0
        return self.trip.distance_km if node == self.end else self.km[node]

    def litres(self, a: int, b: int) -> float:
        """Fuel to drive from node ``a`` to node ``b``: back from a's detour, along the route, out to b."""
        off_a = 0.0 if a == START else self.detour[a]
        off_b = 0.0 if b == self.end else self.detour[b]
        return self.trip.l_per_km * (self.km_at(b) - self.km_at(a) + (off_a + off_b) / 2)


def candidates(stations: pl.DataFrame, trip: Trip) -> Candidates:
    """Stations on the route that sell the fuel, in driving order.

    Args:
        stations: Output of ``routing.stations_along`` joined to prices: needs ``station_id``,
            ``km_along``, ``detour_km`` and ``price_eur_l``. Other columns are kept in the plan.
        trip: The trip; stations beyond its end are dropped.
    """
    missing = [col for col in REQUIRED_COLUMNS if col not in stations.columns]
    if missing:
        raise ValueError(f"stations is missing the columns {', '.join(missing)}")
    frame = stations.filter(
        pl.col("price_eur_l").is_not_null(), pl.col("km_along").is_between(0, trip.distance_km)
    ).sort("km_along", "station_id")
    return Candidates(
        trip, frame, frame["km_along"].to_list(), frame["detour_km"].to_list(), frame["price_eur_l"].to_list()
    )


@dataclass(frozen=True)
class Visit:
    """One stop while a plan is being built: station node, usable litres on arrival, litres bought."""

    node: int
    arrival_l: float
    litres: float


@dataclass(frozen=True)
class Plan:
    """Where one strategy stops and how much it buys.

    ``stops`` has one row per stop, in driving order: the station's columns plus ``stop_no``, ``litres``,
    ``cost_eur``, ``tank_arrival_l`` and ``tank_after_l``. Litres include the fuel burned on detours.
    """

    strategy: str
    stops: pl.DataFrame
    fuel_left_l: float

    @property
    def spent_eur(self) -> float:
        """Money spent on fuel during the trip."""
        return float(self.stops["cost_eur"].sum())

    @property
    def litres(self) -> float:
        """Litres bought during the trip."""
        return float(self.stops["litres"].sum())


def make_plan(strategy: str, cands: Candidates, visits: list[Visit], fuel_left_usable: float) -> Plan:
    """Turn the visits a strategy chose into a ``Plan``."""
    reserve = cands.trip.reserve_l
    visited = pl.DataFrame(
        {
            "_row": [v.node for v in visits],
            "tank_arrival_l": [v.arrival_l + reserve for v in visits],
            "litres": [v.litres for v in visits],
        },
        schema={"_row": pl.UInt32, "tank_arrival_l": pl.Float64, "litres": pl.Float64},
    )
    stops = (
        cands.frame.with_row_index("_row")
        .join(visited, on="_row")
        .sort("_row")
        .drop("_row")
        .with_columns(
            cost_eur=pl.col("litres") * pl.col("price_eur_l"),
            tank_after_l=pl.col("tank_arrival_l") + pl.col("litres"),
        )
        .with_row_index("stop_no", offset=1)
    )
    return Plan(strategy, stops, fuel_left_l=max(fuel_left_usable, 0.0) + reserve)
