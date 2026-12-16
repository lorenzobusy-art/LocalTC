from types import SimpleNamespace

from localtc.atc_core import region as regions
from localtc.atc_core.engine import DISTRESS, FROM_HERE, MISHEARD_MAINTAIN
from localtc.atc_core.phraseology import speech
from localtc.atc_core.values import Callsign
from localtc.crew.answers import answer
from localtc.flightplan import parse_simbrief


def test_a_flight_number_is_said_in_full_outside_north_america():
    traffic = Callsign("ITY1112", telephony="Itarrow", flight_number="1112")
    with regions.speaking(regions.region_for("LIRN")):
        assert speech.callsign(traffic) == "Itarrow one one one two"
    with regions.speaking(regions.FAA):
        assert speech.callsign(traffic) == "Itarrow eleven twelve"


def test_the_plan_s_transition_altitude_and_level():
    plan = parse_simbrief({"origin": {"icao_code": "LROP", "trans_alt": "04000", "trans_level": "05000"},
                           "destination": {"icao_code": "LIRN", "trans_alt": "08000", "trans_level": "09000"},
                           "atc": {"callsign": "ITY1128"}})
    perf = plan.perf
    assert (perf.origin_trans_alt_ft, perf.dest_trans_alt_ft, perf.dest_trans_level_ft) == (4000, 8000, 9000)
    found = regions.with_plan(regions.region_for("LIRN"), "LIRN", {"LIRN": (8000, 9000)})
    assert (found.transition_ft, found.level_ft) == (8000, 9000)
    assert regions.with_plan(regions.region_for("LIRF"), "LIRF", {"LIRN": (8000, 9000)}) == regions.region_for("LIRF")


def test_asking_to_go_from_the_holding_point():
    for said in ("Itarrow request taking off from holding point.", "request intersection departure",
                 "ready for departure from here", "request takeoff, no backtrack"):
        assert FROM_HERE.search(said), said
    for said in ("holding short runway 26L", "Tower, holding point Delta, ready for departure"):
        assert not FROM_HERE.search(said), said


def test_a_maintain_heard_as_mayday():
    heard = "Mayday, 1,000, did I want it?"
    assert MISHEARD_MAINTAIN.match(heard) and not DISTRESS.search(heard)
    for real in ("Mayday, mayday, mayday, Itarrow 1128", "Mayday, engine fire", "Mayday 4000 feet, engine failure"):
        assert not (MISHEARD_MAINTAIN.match(real) and not DISTRESS.search(real)), real


def test_the_frequency_asked_for_is_that_controller_s():
    def facility(controller, station, mhz):
        return SimpleNamespace(controller=controller, station=station, mhz=mhz, airport="LROP")

    engine = SimpleNamespace(
        state=SimpleNamespace(flight=SimpleNamespace(origin="LROP", destination="LIRN")),
        facilities=[facility("clearance", "Otopeni Delivery", 121.955), facility("ground", "Otopeni Ground", 121.855)])
    picture = SimpleNamespace(engine=engine, cockpit=SimpleNamespace(own=SimpleNamespace(on_ground=True)),
                              turnaround_of=None)
    assert answer("What is the frequency to robust clearance?", picture) == "Otopeni Delivery is 121.955."


def test_an_ils_in_the_navdata_counts_without_a_localizer_on_the_runway():
    from localtc.atc_core.airport.geometry import AirportGeometry
    from localtc.sim_api.airport import Airport, ApproachProcedure as Approach, Runway, RunwayEnd

    runway = Runway(lat=53.89, lon=28.05, elev_ft=650, heading_true=318.8, length_m=3700, width_m=59,
                    primary=RunwayEnd(number=31, designator="R"), secondary=RunwayEnd(number=13, designator="L"))
    airport = Airport(icao="UMMS", name="Minsk-2", region="UM", lat=53.88, lon=28.03, elev_ft=650, magvar=0.0,
                      runways=[runway], approaches=[Approach(kind="ils", runway="13L")])
    geo = AirportGeometry(airport)
    assert geo.end("13L").has_ils and not geo.end("31R").has_ils
