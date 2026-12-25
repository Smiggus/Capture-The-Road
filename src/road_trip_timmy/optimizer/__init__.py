"""Where to refuel on a trip and how much to buy, compared with simpler strategies."""

from road_trip_timmy.optimizer.baselines import plan_cheapest_in_range, plan_fill_at_quarter
from road_trip_timmy.optimizer.cheapest import plan_cheapest
from road_trip_timmy.optimizer.compare import Comparison, compare
from road_trip_timmy.optimizer.trip import InfeasibleTripError, Plan, Trip

__all__ = [
    "Comparison",
    "InfeasibleTripError",
    "Plan",
    "Trip",
    "compare",
    "plan_cheapest",
    "plan_cheapest_in_range",
    "plan_fill_at_quarter",
]
