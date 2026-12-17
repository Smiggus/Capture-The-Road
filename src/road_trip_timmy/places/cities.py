"""Mainland Spanish cities that work as trip ends, so the demo needs no search."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Place:
    """A named point, in degrees."""

    name: str
    lat: float
    lon: float

    @property
    def point(self) -> tuple[float, float]:
        """(latitude, longitude), the order the routing code takes."""
        return (self.lat, self.lon)


CITIES = (
    Place("A Coruña", 43.3623, -8.4115),
    Place("Albacete", 38.9943, -1.8585),
    Place("Alicante", 38.3452, -0.4810),
    Place("Almería", 36.8381, -2.4597),
    Place("Badajoz", 38.8794, -6.9707),
    Place("Barcelona", 41.3874, 2.1686),
    Place("Bilbao", 43.2630, -2.9350),
    Place("Burgos", 42.3440, -3.6969),
    Place("Cádiz", 36.5271, -6.2886),
    Place("Castellón de la Plana", 39.9864, -0.0513),
    Place("Córdoba", 37.8882, -4.7794),
    Place("Girona", 41.9794, 2.8214),
    Place("Granada", 37.1773, -3.5986),
    Place("Gijón", 43.5322, -5.6611),
    Place("León", 42.5987, -5.5671),
    Place("Lleida", 41.6176, 0.6200),
    Place("Logroño", 42.4627, -2.4450),
    Place("Madrid", 40.4168, -3.7038),
    Place("Málaga", 36.7213, -4.4214),
    Place("Murcia", 37.9922, -1.1307),
    Place("Pamplona", 42.8125, -1.6458),
    Place("Salamanca", 40.9701, -5.6635),
    Place("San Sebastián", 43.3183, -1.9812),
    Place("Santander", 43.4623, -3.8099),
    Place("Sevilla", 37.3891, -5.9845),
    Place("Tarragona", 41.1189, 1.2445),
    Place("Toledo", 39.8628, -4.0273),
    Place("Valencia", 39.4699, -0.3763),
    Place("Valladolid", 41.6523, -4.7245),
    Place("Vigo", 42.2406, -8.7207),
    Place("Zaragoza", 41.6488, -0.8891),
)


def city(name: str) -> Place:
    """The city with this name.

    Raises:
        KeyError: There is no such city.
    """
    for place in CITIES:
        if place.name == name:
            return place
    raise KeyError(f"No city called {name!r}.")
