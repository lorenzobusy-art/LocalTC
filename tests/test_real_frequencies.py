"""The airports' real frequencies and runways from openAIP: parsed, cached, and the controllers built from them."""

from helpers.airports import kbfi

from localtc.atc_core.engine import AtcEngine, EngineConfig
from localtc.atc_core.facilities import for_runway
from localtc.ops import openaip_airports
from localtc.sim_api import AirportData
from localtc.sim_api.airport import Frequency

MALPENSA = {
    "icaoCode": "LIMC", "name": "MILANO / MALPENSA", "elevation": {"value": 234, "unit": 0},
    "frequencies": [
        {"value": "121.825", "unit": 2, "type": 9, "name": "MALPENSA GND EAST", "primary": False, "publicUse": True},
        {"value": "123.600", "unit": 2, "type": 14, "name": "MALPENSA TOWER EAST (17L/35R)", "primary": False, "publicUse": True},
        {"value": "128.350", "unit": 2, "type": 14, "name": "MALPENSA TOWER WEST (17R/35R)", "primary": True, "publicUse": True},
        {"value": "126.750", "unit": 2, "type": 0, "name": "MILANO APP (N)", "primary": False, "publicUse": True},
        {"value": "124.925", "unit": 2, "type": 7, "name": "MILANO INFO", "primary": False, "publicUse": True},
        {"value": "120.025", "unit": 2, "type": 15, "name": "MALPENSA ARR. INFO", "primary": False, "publicUse": True},
    ],
    "runways": [{"designator": "35R", "trueHeading": 349, "dimension": {"length": {"value": 3920, "unit": 0},
                                                                          "width": {"value": 60, "unit": 0}},
                 "surface": {"mainComposite": 0}}],
}


def test_openaips_airport_is_read_as_the_sims_frequencies_and_runways():
    data = openaip_airports.parse("LIMC", MALPENSA)
    kinds = {(k, m) for k, m, _, _ in data.frequencies}
    assert ("tower", 123.6) in kinds and ("ground", 121.825) in kinds and ("approach", 126.75) in kinds
    assert ("atis", 120.025) in kinds and not any(m == 124.925 for _, m, _, _ in data.frequencies)  # (FIS: no controller)
    assert data.as_frequencies()[0].mhz == 128.35  # the primary first
    assert data.runways[0].designator == "35R" and data.runways[0].length_m == 3920 and data.runways[0].surface == "asphalt"
    assert data.elevation_ft == 768
    assert openaip_airports.RealAirport.from_json(data.to_json()) == data


def test_the_store_caches_and_asks_nothing_without_a_key(tmp_path):
    asked = []

    def fetcher(icao, key):
        asked.append((icao, key))
        return openaip_airports.parse(icao, MALPENSA)

    assert openaip_airports.AirportStore(tmp_path, "", fetcher=fetcher, background=False).get("LIMC") is None
    assert asked == []
    store = openaip_airports.AirportStore(tmp_path, "secret", fetcher=fetcher, background=False)
    assert store.get("LIMC").icao == "LIMC" and len(asked) == 1
    again = openaip_airports.AirportStore(tmp_path, "secret", fetcher=fetcher, background=False)
    assert again.frequencies("LIMC")[0].mhz == 128.35 and len(asked) == 1  # from the disk cache


def test_the_tower_is_the_one_working_the_runway():
    """Malpensa's 35R is the east tower's, 123.6 (openAIP lists the west one as "17R/35R" too: both its ends win)."""
    towers = [Frequency(kind="tower", mhz=128.35, name="MALPENSA TOWER WEST (17R/35R)"),
              Frequency(kind="tower", mhz=123.6, name="MALPENSA TOWER EAST (17L/35R)")]
    assert for_runway(towers, "35R")[0].mhz == 123.6
    assert for_runway(towers, "17R")[0].mhz == 128.35
    assert for_runway(towers, None)[0].mhz == 128.35


def test_atc_works_the_real_frequencies_and_takes_them_when_they_come():
    real = [Frequency(kind="tower", mhz=118.3, name="BOEING TOWER"), Frequency(kind="ground", mhz=121.95, name="BOEING GROUND")]
    answers = {"KBFI": None}
    engine = AtcEngine(EngineConfig(callsign="N172LT", destination="KPAE", seed=3))
    engine.frequency_source = lambda icao: answers.get(icao)
    engine.state.flight.origin = "KBFI"
    engine.handle(AirportData(t=0.0, airport=kbfi()))
    sim_tower = engine.facility("tower").mhz
    assert sim_tower != 118.3  # not in yet: the sim's
    answers["KBFI"] = real
    engine._real_frequencies_in(100.0)
    assert engine.facility("tower").mhz == 118.3 and engine.facility("ground").mhz == 121.95
    kinds = {f.kind for f in engine.geometry("KBFI").airport.frequencies}
    assert "atis" in kinds or not any(f.kind == "atis" for f in kbfi().frequencies)  # the sim's other kinds kept
