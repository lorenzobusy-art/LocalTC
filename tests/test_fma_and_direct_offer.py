"""The takeoff's mode callout from the Fenix's levers, and approach offering the shortcut down the arrival."""

from types import SimpleNamespace as F

import msgspec

from localtc.crew.pm import PilotMonitoring
from localtc.sim_api import AircraftIdentity, AircraftVars, PhaseChanged

from test_crew_monitor import PROFILES, FakeEngine, fly, own, said, systems
from test_engine import parked_engine

LEFT, RIGHT, ATHR = "L:A_FC_THROTTLE_LEFT_INPUT", "L:A_FC_THROTTLE_RIGHT_INPUT", "L:I_FCU_ATHR"


def _roll(*levers: float) -> list[str]:
    pm = PilotMonitoring(FakeEngine(), profiles=PROFILES)
    pm.observe(AircraftIdentity(t=0.0, title="Fenix A320 CFM", atc_model="A320"))
    pm.observe(PhaseChanged(t=0.5, previous="RUNWAY_HOLD", phase="TAKEOFF"))
    pm.observe(systems(0.6))
    events = []
    for i, lever in enumerate(levers):
        events += [AircraftVars(t=1.0 + i, values={LEFT: lever, RIGHT: lever, ATHR: 1.0}),
                   own(1.5 + i, on_runway=True, gs_kt=10 + 5 * i, ias_kt=10 + 5 * i)]
    return said(fly(pm, events))


def test_flex_is_read_once_the_levers_stay_there():
    assert [w for w in _roll(3, 4, 4, 4, 4) if w.startswith("Man")] == ["Man flex, SRS, autothrust blue."]


def test_toga_passes_through_flex_and_only_toga_is_said():
    assert [w for w in _roll(4, 5, 5, 5) if w.startswith("Man")] == ["Man toga, SRS, autothrust blue."]


def test_no_callout_at_climb_thrust():
    assert not [w for w in _roll(3, 3, 3) if w.startswith("Man")]


def test_approach_offers_direct_when_the_arrival_goes_the_long_way_round():
    engine, spot = parked_engine(destination="KPAE", star="DOGLG1")
    join = F(ident="LAVNO", lat=48.10, lon=-122.28)
    engine._approach_routes["KPAE"] = (F(kind="ils", runway="16R", suffix="", transitions=((join,),),
                                         final=(join, F(ident="RW16R", lat=48.0, lon=-122.28))),)
    engine.state.assignments.arrival_runway = "16R"
    engine.state.assignments.altitude_ft = 3000
    engine.state.phase = "ARRIVAL"
    engine._route_points = lambda: [("DOGLG", 48.45, -122.55), ("LAVNO", 48.10, -122.28)]
    engine._next_fix = lambda own, points: 0
    engine._off_the_approach = lambda own: True
    engine._terrain_floor = lambda *a, **k: None
    engine.state.pending = None
    approach = F(controller="approach", station="Paine Approach", mhz=128.5)
    at = msgspec.structs.replace(spot, lat=48.40, lon=-122.28, hdg_true=180.0, alt_indicated_ft=5000, on_ground=False)
    scheduled = []
    engine._schedule = lambda t, what, slots, facility, **kw: scheduled.append((what, slots))
    assert engine._offer_direct(at, approach)
    assert scheduled == [("common.direct", {"fix": "LAVNO"})]
    assert not engine._offer_direct(at, approach)  # once a flight
    engine._direct_offered = False
    high = msgspec.structs.replace(at, alt_indicated_ft=12000)
    assert not engine._offer_direct(high, approach)  # no room to get down


def test_a_radar_controller_never_sends_a_climbing_flight_to_the_tower():
    """"Inbound" misheard on the way up was taken for a report on final: "contact the tower", three times."""
    from localtc.sim_api import AtcTransmission, Transcript

    from localtc.atc_core.facilities import Facility

    engine, spot = parked_engine()
    radar = Facility("center", "Seattle Center", 125.1, "")
    engine.state.phase = "DEPARTURE"
    up = msgspec.structs.replace(spot, on_ground=False, alt_indicated_ft=14000, alt_agl_ft=14000, com1_mhz=125.1)
    engine.handle(up)
    engine.state.comms.tuned = engine.state.comms.expected = radar
    out = engine.handle(Transcript(t=1.0, text="Seattle Center November 172 Lima Tango, report final"))
    for tick in range(2, 10):
        out += engine.handle(msgspec.structs.replace(up, t=float(tick)))
    assert not [o for o in out if isinstance(o, AtcTransmission) and "Tower" in o.text]
