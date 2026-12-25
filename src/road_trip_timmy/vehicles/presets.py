"""Typical cars. The numbers are round figures for the class of car, not a specific model's data sheet."""

from dataclasses import dataclass

PETROL = "Gasolina 95 E5"  # fuel names as in the price archive
DIESEL = "Gasoleo A"


@dataclass(frozen=True)
class Car:
    """What the planner needs to know about a car."""

    name: str
    fuel: str
    tank_l: float
    l_per_100km: float


PRESETS = (
    Car("Small petrol (Seat Ibiza class)", PETROL, 40.0, 5.8),
    Car("Compact petrol (Golf class)", PETROL, 50.0, 6.3),
    Car("Compact diesel (Golf TDI class)", DIESEL, 50.0, 5.0),
    Car("Family SUV, diesel", DIESEL, 55.0, 6.5),
    Car("Large SUV, petrol", PETROL, 65.0, 9.0),
    Car("Van, diesel", DIESEL, 70.0, 8.5),
)


def preset(name: str) -> Car:
    """The preset with this name.

    Raises:
        KeyError: There is no such preset.
    """
    for car in PRESETS:
        if car.name == name:
            return car
    raise KeyError(f"No car preset called {name!r}.")
