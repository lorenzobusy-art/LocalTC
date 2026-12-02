"""The way in: the miles along it for the top of descent, the terrain on vectors, and what isn't a STAR request."""

from types import SimpleNamespace

from test_atc_operations import CENTER, _own, engine_at_kbfi

from localtc.atc_core.engine import ASKS_HIGHER
from localtc.atc_core.llm.grounding import missing_cue
from localtc.atc_core.readback import Interpretation, normalize
from localtc.atc_core.route import Route, RouteFix


def test_a_sequence_read_back_isnt_a_request_for_the_star():
    """ "Numbers for arrival" (number 2 for the runway, said back) was taken for "request the STAR", and the flight was
    sent direct to the arrival's next fix in the middle of its vectors."""
    assert missing_cue("request_star", normalize("Numbers for arrival, Itarrow 1128."))
    assert missing_cue("request_star", normalize("Itarrow 1128 request star.")) is None
    assert missing_cue("request_star", normalize("can we fly the published arrival")) is None


def test_a_level_said_back_isnt_asking_to_go_higher():
    """ "Climb 4,000 feet" said back at 5,600 ft was taken for a request to go up: "climb to FL190"."""
    assert not ASKS_HIGHER.search("Climb 4,000 feet. Itarrow 1128.")
    assert ASKS_HIGHER.search("request altitude increase") and ASKS_HIGHER.search("can we climb")


def _vectored(engine, alt):
    own = _own(engine, 100.0, on_ground=False, alt=alt)
    engine.state.aircraft = own
    engine.state.assignments.altitude_ft = 3000
    approach = SimpleNamespace(display="ILS 14R", landing_runway="14R", kind="ILS", runway="14R")
    engine._arrival_plan = lambda o: {"final": "14R", "approach": approach}
    engine._vector = lambda o, runway: SimpleNamespace(leg="downwind", heading_true=120.0, side="left", track_nm=20.0)
    engine._terrain_floor = lambda o, hdg=None: 3800
    engine._safe_heading = lambda o, hdg, level: None
    engine._airborne_controller = lambda facility, o: True
    engine._scheduled.clear()
    engine._vectors(Interpretation(kind="request", intent="request_vectors", text="request vectors"), CENTER, 100.0, own)
    return engine._scheduled[-1]


def test_vectors_over_high_ground_from_above_it_stop_the_descent_there_with_the_heading():
    """At 5,700 ft on the way down to 3,000, "request vectors" over ground needing 4,000: "climb to 4,000 feet", and no
    heading came with it."""
    item = _vectored(engine_at_kbfi("icao"), 5700.0)
    assert item.instruction_id == "approach.turn_descend" and item.slots["altitude"] == 4000 and item.slots["heading"]
    item = _vectored(engine_at_kbfi("icao"), 2500.0)  # below it: up first
    assert item.instruction_id == "common.climb" and item.slots["altitude"] == 4000


def test_the_miles_to_go_follow_the_way_in_round_to_the_final():
    """Coming in from the far side of the field to land the other way, the miles to fly are far more than the distance:
    the top of descent is where the FMS has it, not minutes before."""
    engine = engine_at_kbfi("icao")
    engine.state.flight.destination = "KBFI"
    geo = engine.geometry("KBFI")
    apt = geo.airport
    end = geo.end("14R")
    # Ten miles beyond the field on the landing side (14R lands south-east): the final is on the other side.
    beyond = geo.frame.to_latlon(end.runway.center[0] - (end.threshold[0] - end.runway.center[0]) * 20,
                                 end.runway.center[1] - (end.threshold[1] - end.runway.center[1]) * 20)
    engine.route = Route((RouteFix("FAR", beyond[0], beyond[1]),))
    engine.state.assignments.arrival_runway = "14R"
    own = _own(engine, 100.0, lat=beyond[0] + 0.3, lon=beyond[1], hdg_true=180.0, on_ground=False, alt=19000.0)
    engine.state.aircraft = own
    straight = geo.distance_nm(own.lat, own.lon)
    track = engine.track_to_go(own)
    assert track is not None and track > straight + 15, (track, straight)
    # On the final's side, lined up: about the distance itself.
    final = geo.frame.to_latlon(end.threshold[0] + (end.threshold[0] - end.runway.center[0]) * 8,
                                end.threshold[1] + (end.threshold[1] - end.runway.center[1]) * 8)
    engine.route = Route(())
    own = _own(engine, 100.0, lat=final[0], lon=final[1], hdg_true=end.heading_true, on_ground=False, alt=3000.0)
    assert abs(engine.track_to_go(own) - geo.distance_nm(own.lat, own.lon)) < 2.0
    assert engine.descent_needed_nm(19000, apt.elev_ft) > 60


def test_a_taxi_route_keeps_to_a_taxiway_rather_than_zigzag_for_a_few_metres():
    """The shortest way by a few metres went over ten taxiways ("A, B, C, D, NW, E, N1, T9, NE, T11") where a
    controller gives a few, each followed: going onto another taxiway costs some taxiing."""
    from localtc.atc_core.airport.taxi_route import TaxiGraph, _Edge

    graph = TaxiGraph.__new__(TaxiGraph)
    # A straight line along A (0 to 4, 100 m apart), and a zigzag through B and C that's 10 m shorter overall.
    graph.positions = {("point", i): (i * 100.0, 0.0) for i in range(5)}
    graph.positions.update({("point", 10): (100.0, 30.0), ("point", 11): (300.0, 30.0)})
    edges = {n: [] for n in graph.positions}

    def link(a, b, name, length):
        edges[("point", a)].append(_Edge(("point", b), length, length, name, ""))
        edges[("point", b)].append(_Edge(("point", a), length, length, name, ""))

    for i in range(4):
        link(i, i + 1, "A", 100.0)
    link(1, 10, "B", 25.0)
    link(10, 11, "C", 140.0)
    link(11, 3, "B", 25.0)
    graph.edges = edges
    steps = graph.shortest_path(("point", 0), {("point", 4)})
    names = [edge.name for _, edge in steps if edge is not None]
    assert set(names) == {"A"}, names


def test_the_copilots_readback_is_worded_where_the_controller_is():
    """ "Descend FL140" over Europe was read back "descend to one four thousand" (the US's words, outside a step of the
    engine's): the flight went below FL140."""
    from localtc.atc_core.engine import AtcEngine, EngineConfig

    engine = AtcEngine(EngineConfig(callsign="ITY1128", destination="LTFM", seed=3, phraseology="icao", transition_ft=10000))
    said = engine.pilot_words("common.descend", {"altitude": 14000, "callsign": engine._callsign()})
    assert "flight level one four zero" in said.lower() or "fl140" in said.lower(), said


def test_back_from_the_network_mid_descent_the_level_it_was_cleared_to_stands():
    """Cleared to 5,000, handed to a VATSIM controller and taken back 40 s later while descending: no level at all,
    and approach's first call "descended" the flight to FL140."""
    from localtc.sim_api import OnlineController

    engine = engine_at_kbfi("icao")
    engine.state.assignments.altitude_ft = 5000
    engine._online_quiet()
    assert engine.state.assignments.altitude_ft is None
    own = _own(engine, 100.0, on_ground=False, alt=23000.0)
    own = own.__class__(**{**{f: getattr(own, f) for f in own.__struct_fields__}, "vs_fpm": -2000.0})
    engine.state.aircraft = own
    engine.state.phase = "ARRIVAL"
    left = OnlineController(callsign="IST_W_APP", frequency_mhz=120.5, kind="APP", lat=41.2, lon=28.7)
    engine._online_back(own, left, "VATSIM")
    assert engine.state.assignments.altitude_ft == 5000
