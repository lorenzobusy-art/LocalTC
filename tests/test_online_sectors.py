"""VATSIM's sectors (the VATGlasses data, read as it comes): who works a piece of airspace at a level, the first of its
owners online; only on VATSIM, and the FIR outlines where the data has nothing."""

import io
import json
import zipfile

import pytest

from localtc.atc_core import online as online_atc
from localtc.atc_core.online_sectors import parse
from localtc.sim_api import OnlineController

# Two of Rome's: the north-west's (NW1, NE1, ROM) and the south-east's (TS1 among them), above FL305.
DATA = {
    "li.json": {
        "positions": {
            "TS1": {"callsign": "Roma Radar", "frequency": "127.350", "type": "CTR", "pre": ["LIRR"]},
            "NW1": {"callsign": "Roma Radar", "frequency": "124.800", "type": "CTR", "pre": ["LIRR"]},
            "ROM": {"callsign": "Roma Radar", "frequency": "135.615", "type": "CTR", "pre": ["LIRR"]},
            "TW1": {"callsign": "Roma Arrivals", "frequency": "125.500", "type": "APP", "pre": ["LIRR"]},
        },
        "airspace": [
            {"id": "LIRR-NW7", "group": "LIRR", "owner": ["NW1", "ROM"],
             "sectors": [{"min": 305, "max": 660, "points": [["420000", "0090000"], ["440000", "0090000"],
                                                              ["440000", "0110000"], ["420000", "0110000"]]}]},
            {"id": "LIRR-US7", "group": "LIRR", "owner": ["TS1", "ROM"],
             "sectors": [{"min": 305, "max": None, "points": [["410000", "0130000"], ["420000", "0130000"],
                                                               ["420000", "0140000"], ["410000", "0140000"]]}]},
            {"id": "LIRR-TW", "group": "LIRR", "owner": ["TW1", "ROM"],
             "sectors": [{"min": None, "max": 244, "points": [["410000", "0120000"], ["420000", "0120000"],
                                                               ["420000", "0130000"], ["410000", "0130000"]]}]},
        ],
    },
}


def ctl(callsign: str, mhz: float, kind: str) -> OnlineController:
    return OnlineController(callsign=callsign, frequency_mhz=mhz, kind=kind, lat=41.3, lon=13.8, range_nm=300.0, name="")


@pytest.fixture
def rome():
    online_atc.set_sectors(parse(DATA))
    yield
    online_atc.set_sectors(None)
    online_atc.set_online("", ())


def test_a_sector_controller_works_only_the_sectors_it_owns_first_online(rome):
    ts1 = ctl("LIRR_TS1_CTR", 127.35, "CTR")
    online_atc.set_online("vatsim", [ts1])
    elba = online_atc.point(42.9, 10.2, ground=False, alt_ft=33000, agl_ft=33000)
    south = online_atc.point(41.5, 13.4, ground=False, alt_ft=35000, agl_ft=35000)
    assert online_atc.covers(ts1, elba) is False  # the north-west's: NW1, ROM; nobody of them online
    assert online_atc.covers(ts1, south) is True
    rom = ctl("LIRR_CTR", 135.615, "CTR")
    online_atc.set_online("vatsim", [ts1, rom])
    assert online_atc.covers(rom, elba) is True  # ROM takes the north-west
    assert online_atc.covers(ts1, south) is True and online_atc.covers(rom, south) is False  # TS1 first there


def test_an_approach_named_radar_sector_works_its_own_levels(rome):
    tw1 = ctl("LIRR_TW1_APP", 125.5, "APP")
    online_atc.set_online("vatsim", [tw1])
    assert online_atc.covers(tw1, online_atc.point(41.5, 12.5, ground=False, alt_ft=20000, agl_ft=20000)) is True
    assert online_atc.covers(tw1, online_atc.point(41.5, 12.5, ground=False, alt_ft=26000, agl_ft=26000)) is False


def test_only_on_vatsim_and_the_fir_outline_where_the_data_has_nothing(rome):
    ts1 = ctl("LIRR_TS1_CTR", 127.35, "CTR")
    elba = online_atc.point(42.9, 10.2, ground=False, alt_ft=33000, agl_ft=33000)
    online_atc.set_online("ivao", [ts1])
    assert online_atc.sector_covers(ts1, elba) is None  # IVAO: the FIR outline as before
    online_atc.set_online("vatsim", [ts1])
    nowhere = online_atc.point(45.0, 8.0, ground=False, alt_ft=33000, agl_ft=33000)  # not in this data
    assert online_atc.sector_covers(ts1, nowhere) is None
    assert online_atc.sector_covers(ctl("LIRR_X1_CTR", 133.0, "CTR"), elba) is None  # not one of its positions


def test_the_data_is_downloaded_once_a_week_and_read_as_it_is(tmp_path, monkeypatch):
    from localtc import online

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("vatglasses-data-main/data/li.json", json.dumps(DATA["li.json"]))
    calls = []
    monkeypatch.setattr(online, "_sectors_path", lambda: tmp_path / "online" / "vatglasses-data.zip")
    try:
        assert online.load_sectors(downloader=lambda url: calls.append(url) or buffer.getvalue())
        assert len(calls) == 1 and online_atc._sectors is not None and len(online_atc._sectors) == 3
        assert online.load_sectors(downloader=lambda url: calls.append(url) or b"")  # fresh: not fetched again
        assert len(calls) == 1
    finally:
        online_atc.set_sectors(None)


def test_the_folder_form_the_uss_centres_and_irelands_is_read_too():
    # "zab/": positions, airspaces by id without owners, the owners in ownership/default.json.
    square = [["340000", "-1050000"], ["360000", "-1050000"], ["360000", "-1030000"], ["340000", "-1030000"]]
    sectors = parse({
        "zab/positions.json": {"positions": {"15": {"frequency": "127.850", "type": "CTR", "pre": ["ABQ"]}}},
        "zab/airspace.json": {"airspace": {"15": {"id": "BORGER LO", "sectors": [{"min": 155, "max": 284, "points": square}]}}},
        "zab/ownership/default.json": {"airspace": {"15": ["15"]}},
    })
    position = sectors.position_of("ABQ_CTR", 127.85)
    assert position is not None
    assert sectors.owner_at(35.0, -104.0, 20000.0, {position.key}) == (True, position.key)


def test_a_centres_frequency_is_its_sectors_whoever_is_online():
    sectors = parse(DATA)
    assert sectors.frequency_at(43.0, 10.0, 34000.0) == 124.8  # NW1, the first owner
    assert sectors.frequency_at(43.0, 10.0, 10000.0) is None  # below the sector
