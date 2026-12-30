"""Directs and the route: the callsign is no fix, a shortcut goes on from the direct flown, a flight off its route is
brought back, every direct on the map; the flaps set confirmed; a station's name without "ARR"."""

from test_atc_operations import CENTER, _own, engine_at_kbfi

from localtc.atc_core.readback import Interpretation
from localtc.atc_core.route import RouteFix


def _routed(engine):
    engine.state.flight.destination = "KBFI"
    engine.route = type(engine.route)((
        RouteFix("ALPHA", 45.0, -122.0, via="DCT"), RouteFix("BRAVO", 45.5, -122.0, via="DCT"),
        RouteFix("CHRLY", 46.0, -122.0, via="DCT"), RouteFix("DELTA", 46.5, -122.0, via="DCT"),
        RouteFix("ECHOO", 47.0, -122.0, via="DCT")))
    engine.state.phase = "CRUISE"


def test_the_callsign_is_no_fix():
    """ "Direct to Itarrow 1128" (a readback with the fix cut out) sounded like IDOVI, 400 miles down the route, and the
    flight was cleared there."""
    from helpers.airports import kbfi

    from localtc.atc_core.engine import AtcEngine, EngineConfig
    from localtc.sim_api import AirportData

    engine = AtcEngine(EngineConfig(callsign="ITY1128", destination="KBFI", seed=3))
    engine.handle(AirportData(t=0.0, airport=kbfi()))
    _routed(engine)
    own = _own(engine, 50.0, lat=44.8, lon=-122.0, hdg_true=0.0, on_ground=False, alt=36000.0)
    engine.state.aircraft = own
    engine._direct(Interpretation(kind="request", intent="request_direct", values={"fix": "Itarrow"}, text="direct to Itarrow"),
                   CENTER, 50.0, own)
    assert engine._scheduled[-1].instruction_id == "common.say_again"


def test_a_shortcut_goes_on_from_the_direct_being_flown_and_every_direct_is_on_the_map():
    """ "Direct KPT, saves 20 miles" came to a flight cleared direct to IDOVI, beyond KPT."""
    engine = engine_at_kbfi()
    _routed(engine)
    own = _own(engine, 50.0, lat=44.8, lon=-122.0, hdg_true=0.0, on_ground=False, alt=36000.0)
    engine.state.aircraft = own
    engine._schedule(50.0, "common.direct", {"fix": "DELTA"}, CENTER)
    direct = [a for a in engine.amendments if a.state == "active" and a.kind == "direct"]
    assert direct and direct[0].fix == "DELTA" and len(direct[0].line) == 2  # the map's line
    engine._shortcut_t = -1e9
    engine._shortcut(own, CENTER)
    assert not any(s.slots.get("fix") in ("BRAVO", "CHRLY") for s in engine._scheduled[1:])  # never one before DELTA


def test_off_the_route_the_flight_is_brought_back_with_a_direct_and_the_reason():
    """After a direct to the SID's last fix, the flight flew on 20 miles off its route for half an hour: nothing said."""
    engine = engine_at_kbfi()
    _routed(engine)
    on = _own(engine, 50.0, lat=45.2, lon=-122.0, hdg_true=0.0, on_ground=False, alt=36000.0)
    engine.state.aircraft = on
    engine._next_fix(on, engine._route_points())
    away = lambda t: _own(engine, t, lat=45.8, lon=-122.5, hdg_true=0.0, on_ground=False, alt=36000.0)  # noqa: E731
    assert not engine._off_course(away(100.0), CENTER)  # (off a while first)
    assert engine._off_course(away(200.0), CENTER)
    item = engine._scheduled[-1]
    assert item.instruction_id == "common.direct" and item.slots["fix"] in ("CHRLY", "DELTA")
    assert "off your route" in item.note.display


def test_the_station_name_has_no_arr():
    from localtc.atc_core.facilities import station_name
    from localtc.sim_api.airport import Airport, Frequency

    airport = Airport(icao="EBBR", name="BRUSSELS", lat=0.0, lon=0.0, elev_ft=0.0)
    assert station_name(Frequency(kind="approach", mhz=118.255, name="BRUSSELS ARR"), airport, "approach") == "Brussels Approach"


def test_on_the_way_to_the_routes_first_fix_the_flight_is_on_its_route():
    """Climbing out towards DESIG, 12 miles short of it: "proceed direct DESIG, you're 12 miles off your route"."""
    from localtc.atc_core.readback.extract import values_equal

    engine = engine_at_kbfi()
    _routed(engine)
    engine.state.flight.origin = "KBFI"
    here = engine.geometry("KBFI").airport
    halfway = _own(engine, 50.0, lat=(here.lat + 45.0) / 2, lon=(here.lon - 122.0) / 2, hdg_true=180.0,
                   on_ground=False, alt=15000.0)
    assert engine._off_route_nm(halfway) < 1.0
    assert values_equal("fix", "Descend", "DESIG") and not values_equal("fix", "Descend", "HUNQI")


def test_a_fix_spelled_with_its_first_letter_misheard():
    # "Delta India Kilo" heard as "TOD India Kilo": DIK, not the next fix along (GILIR, TONDA).
    from localtc.atc_core.engine import _part_spelled

    known = {"DIK", "NIK", "GILIR", "TONDA", "ELSIK"}
    assert _part_spelled("Itarrow 1128 request direct TOD India Kilo.", known) == "DIK"
    assert _part_spelled("request direct to DIK", known) is None  # (said as it is: the usual way)
    assert _part_spelled("request direct Uniform India Kilo", known) is None  # neither one's first letter in it
