"""An arrival that goes on by the approach's transition is flown, a sector's name isn't a runway's, and a handoff
reminder ends once another controller has the flight."""

from types import SimpleNamespace

from localtc.atc_core.engine import AtcEngine
from localtc.atc_core.facilities import station_name
from localtc.crew.watches import icing_conditions

from test_crew_monitor import own


def test_a_frequency_named_for_its_runway_takes_the_airports_name():
    airport = SimpleNamespace(icao="EHAM", name="Schiphol")
    assert station_name(SimpleNamespace(name="RWY 04/22"), airport, "tower") == "Schiphol Tower"


def test_icing_is_not_left_by_a_degree():
    args = dict(on_ground=True, temperature_c=11.0, visibility_m=800)
    assert not icing_conditions(own(1.0, **args), 0.0)[0]
    assert icing_conditions(own(1.0, **args), 0.0, 2.0)[0]


def test_a_short_transition_is_always_flown():
    way = (SimpleNamespace(lat=52.0, lon=4.0), SimpleNamespace(lat=52.1, lon=4.0))
    assert AtcEngine._flown_on(None, None, (), None, way, slow=False)
