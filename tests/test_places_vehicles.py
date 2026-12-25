import pytest

from road_trip_timmy.http import ServerError
from road_trip_timmy.places import CITIES, NominatimClient, city
from road_trip_timmy.routing.route import LAT_RANGE, LON_RANGE
from road_trip_timmy.vehicles import PRESETS, preset
from tests.conftest import FakeResponse, FakeSession


def test_every_city_is_on_the_mainland_and_has_a_unique_name():
    assert len({c.name for c in CITIES}) == len(CITIES)
    for c in CITIES:
        assert LAT_RANGE[0] <= c.lat <= LAT_RANGE[1]
        assert LON_RANGE[0] <= c.lon <= LON_RANGE[1]


def test_city_lookup():
    assert city("Madrid").point == (40.4168, -3.7038)
    with pytest.raises(KeyError):
        city("Atlantis")


def test_presets_are_sane_and_found_by_name():
    assert {car.fuel for car in PRESETS} == {"Gasoleo A", "Gasolina 95 E5"}
    for car in PRESETS:
        assert preset(car.name) is car
        assert 30 <= car.tank_l <= 100
        assert 3 <= car.l_per_100km <= 15
    with pytest.raises(KeyError):
        preset("Flying car")


def client(*responses):
    return NominatimClient("https://nominatim.test", session=FakeSession(*responses), limiter=None)


def test_search_asks_for_spain_and_returns_places():
    found = client(
        FakeResponse(payload=[{"display_name": "Cuenca, Castilla-La Mancha", "lat": "40.07", "lon": "-2.13"}])
    )
    places = found.search(" Cuenca ")
    assert [(p.name, p.lat, p.lon) for p in places] == [("Cuenca, Castilla-La Mancha", 40.07, -2.13)]
    url, params = found._session.calls[0]
    assert url == "https://nominatim.test/search"
    assert params["q"] == "Cuenca"
    assert params["countrycodes"] == "es"
    assert found._session.last_headers == {"User-Agent": "road-trip-timmy"}


def test_an_empty_query_makes_no_request():
    nobody = client(FakeResponse(payload=[]))
    assert nobody.search("   ") == []
    assert nobody._session.calls == []


@pytest.mark.parametrize(
    "payload", [{"error": "x"}, [{"display_name": "x"}], [{"display_name": "x", "lat": "a", "lon": "b"}]]
)
def test_unreadable_answers_are_server_errors(payload):
    with pytest.raises(ServerError):
        client(FakeResponse(payload=payload)).search("anywhere")
