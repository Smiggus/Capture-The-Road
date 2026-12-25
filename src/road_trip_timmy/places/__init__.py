"""Places to start and end a trip: a list of Spanish cities and a place search."""

from road_trip_timmy.places.cities import CITIES, Place, city
from road_trip_timmy.places.nominatim import NominatimClient

__all__ = ["CITIES", "NominatimClient", "Place", "city"]
