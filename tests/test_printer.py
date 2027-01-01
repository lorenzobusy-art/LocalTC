"""The cockpit printer (localtc.printer) and the online network's ATIS: the receipts, the controllers on the route,
the ATIS-or-METAR, the live check in flight, and the network's ATIS before the airport's real one."""

from datetime import date

from localtc.atc_core.atis import real
from localtc.online import NetworkAtisStore, atis_kind, atis_texts, network_atis
import pytest

from localtc.printer import license as lic
from localtc.printer import network as net

REAL_VERIFY = lic.verify  # (the fixture below stands in for it everywhere else)
from localtc.printer import ofp as ofp_mod
from localtc.printer.escpos import CUT, MODE_LARGE, ReceiptBuilder
from localtc.printer.monitor import Monitor, Windows
from localtc.sim_api import AtisReport

STD = 1_800_000_000
STA = STD + 3 * 3600


@pytest.fixture(autouse=True)
def pro(monkeypatch):
    """Never this PC's own unlock, and never the license server: Pro unless a test says otherwise."""
    monkeypatch.setattr(lic, "machine_id", lambda: "AAAA-BBBB-CCCC-DDDD")
    monkeypatch.setattr(lic, "original_app_signature", lambda: "signed")
    monkeypatch.setattr(lic, "verify", lambda code, signature, *a: signature == "signed")

    def offline(*a, **k):
        raise lic.LicenseError("no network in tests")

    monkeypatch.setattr(lic, "consume", offline)
    monkeypatch.setattr(lic, "check_unlock", offline)


def ofp(origin="LIRF", dest="LDZA", altn="LDZD", fir_orig="LIRR", fir_dest="LDZO", enroute="LIBB") -> dict:
    return {
        "fetch": {"status": "Success"},
        "origin": {"icao_code": origin, "plan_rwy": "25"}, "destination": {"icao_code": dest, "plan_rwy": "22"},
        "alternate": {"icao_code": altn, "name": "Zadar", "plan_rwy": "22", "distance": "150", "burn": "1500", "route": {}},
        "atc": {"callsign": "AZA123", "fir_orig": fir_orig, "fir_dest": fir_dest, "fir_altn": "LDZO", "fir_enroute": enroute},
        "general": {"icao_airline": "AZA", "flight_number": "123", "initial_altitude": "35000", "route": "PEXIR Y12 SOR",
                    "stepclimb_string": "LIRF/0350/SOR/0370", "sid_ident": "PEXI5A", "star_ident": {}},
        "times": {"sched_out": str(STD), "sched_in": str(STA), "est_block": "6000", "est_time_enroute": "5400"},
        "aircraft": {"icaocode": "A320", "reg": "EI-DSA"},
        "fuel": {"taxi": "200", "enroute_burn": "4500.0", "plan_ramp": "9000"},
        "weights": {"est_zfw": "60000", "max_zfw": "62500", "pax_count": "150"},
        "params": {"units": "kgs", "airac": "2601"},
        "weather": {"orig_metar": "LIRF 031150Z 25010KT CAVOK 12/05 Q1020", "dest_metar": {}},
        "notams": {"notamdrec": {"icao_id": "LIRF", "notam_id": "A1/26", "notam_report": "TWY B CLSD"}},
    }


VATSIM = {
    "controllers": [
        {"callsign": "LIRF_TWR", "frequency": "118.700", "name": "A"},
        {"callsign": "LIRA_TWR", "frequency": "120.200", "name": "B"},  # Ciampino: not the flight's
        {"callsign": "LIRR_NE_CTR", "frequency": "124.200", "name": "C"},
        {"callsign": "ADR_W_CTR", "frequency": "134.450", "name": "D"},  # Zagreb, as Adria Radar
        {"callsign": "LDZA_APP", "frequency": "120.600", "name": "E"},
        {"callsign": "LDZA_CTR", "frequency": "199.998", "name": "F"},  # an airport's code with CTR: no FIR of the route
        {"callsign": "EDGG_CTR", "frequency": "136.000", "name": "G"},
        {"callsign": "LIRF_DEL", "frequency": "199.998", "name": "H"},
    ],
    "atis": [
        {"callsign": "LIRF_ATIS", "atis_code": "B", "frequency": "121.700",
         "text_atis": ["LIRF ATIS INFORMATION B 1150Z. DEPARTURE RWY 25. ARRIVAL RWY 16L.", "QNH 1020"]},
        {"callsign": "LEPA_A_ATIS", "atis_code": "J", "text_atis": ["LEPA ARR ATIS J. RWY IN USE FOR ARRIVALS 24 LEFT."]},
        {"callsign": "LEPA_D_ATIS", "atis_code": "J", "text_atis": ["LEPA DEP ATIS J. RWY IN USE FOR DEPARTURES 24 RIGHT."]},
    ],
}
IVAO = {"clients": {"atcs": [
    {"callsign": "LIRF_TWR", "atcSession": {"frequency": 118.7},
     "atis": {"revision": "C", "lines": ["ts-1.eu-west-2.ivao.aero/LIRF_TWR", "Roma Fiumicino information C", "RWY 25 in use"]}},
    {"callsign": "EHAM_A_TWR", "atcSession": {"frequency": 118.1},
     "atis": {"revision": "D", "lines": ["ts-1.eu.ivao.aero/EHAM_A_TWR", "Schiphol information D 1200Z"]}},
]}}


# --- the receipt --------------------------------------------------------------------------------------------------


def test_a_receipt_has_its_bytes_and_its_text_and_is_cut():
    b = ReceiptBuilder(width=20)
    b.bold_center("AZA123")
    b.line("ROUTE PEXIR Y12 SOR T164 UNTIL THE END")
    raw = b.finish(7)
    assert b.plain_lines[0].strip() == "AZA123" and all(len(x) <= 20 for x in b.plain_lines)
    assert raw.endswith(b"\n" * 7 + CUT)
    large = ReceiptBuilder(width=30, font_size="large")
    assert large.width == 15 and MODE_LARGE in large.raw
    odd = ReceiptBuilder(width=30)
    odd.line("Côte → 2°")
    assert b"\x1b\x21\x01" not in odd.raw  # never Font B
    assert "?".encode() in bytes(odd.raw)  # what cp437 hasn't


# --- the OFP ------------------------------------------------------------------------------------------------------


def test_one_fir_en_route_is_a_string_and_still_one_fir():
    origin, dest, altn, airports, firs = ofp_mod.route_codes(ofp(enroute="LSAS"))
    assert (origin, dest, altn) == ("LIRF", "LDZA", "LDZD") and airports == {"LIRF", "LDZA", "LDZD"}
    assert firs == {"LIRR", "LDZO", "LSAS"}
    assert ofp_mod.route_codes(ofp(enroute=["LIBB", "LDZO"]))[4] == {"LIRR", "LDZO", "LIBB"}


def test_the_ofp_receipt_prints_the_sections_picked_in_their_order():
    text = ofp_mod.compose(ofp(), {"general": True, "fuel_weights": True, "weather_notam": True, "airac_check": True},
                           width=32).plain_text()
    flat = " ".join(text.split())  # (wrapped at 32)
    assert "LIRF > LDZA" in text and "STEP CLIMB: LIRF FL350 / SOR FL370" in flat and "SID: RWY 25 - PEXI5A" in text
    assert "STAR:" not in text  # SimBrief's empty {}: none
    assert "Trip: 4 500 KG" in text and "PAX: 150" in text
    assert "[LIRF] A1/26" in text and "TWY B CLSD" in text
    assert text.index("FUEL PLAN") < text.index("WEATHER") < text.index("AIRAC")
    assert "No section selected." in ofp_mod.compose(ofp(), {}).plain_text()
    assert "Nessuna sezione selezionata." in ofp_mod.compose(ofp(), {}, language="it").plain_text()


def test_the_airac_cycle():
    assert ofp_mod.current_airac(date(2025, 1, 23))[0] == "2501"
    assert ofp_mod.current_airac(date(2025, 2, 19))[0] == "2501"
    assert ofp_mod.current_airac(date(2025, 2, 20))[0] == "2502"
    code, start, end = ofp_mod.current_airac(date(2026, 1, 1))
    assert code == "2513" and (end - start).days == 27
    assert ofp_mod.current_airac(date(2026, 1, 22))[0] == "2601"


# --- the controllers on the route ---------------------------------------------------------------------------------


def test_the_airports_positions_count_on_the_flights_airports_and_the_centres_on_its_firs():
    found = net.coverage("vatsim", VATSIM, ofp())
    calls = [c["callsign"] for c in found]
    assert "LIRA_TWR" not in calls and "EDGG_CTR" not in calls and "LDZA_CTR" not in calls
    assert calls == ["LIRF_DEL", "LIRF_TWR", "ADR_W_CTR", "LIRR_NE_CTR", "LDZA_APP"]  # the flight's order
    scopes = {c["callsign"]: c["scope"] for c in found}
    assert scopes == {"LIRF_DEL": "DEP", "LIRF_TWR": "DEP", "ADR_W_CTR": "ENR", "LIRR_NE_CTR": "ENR", "LDZA_APP": "ARR"}
    assert next(c for c in found if c["callsign"] == "LIRF_DEL")["frequency"] is None  # VATSIM's 199.998
    assert net.line(found[2]) == "[VATSIM] [ENR] ADR_W_CTR  134.450"


def test_a_centres_callsign_the_longest_alias_first():
    assert net.callsign_firs("ADR_W_CTR") == {"LDZO", "LJLA", "LQSB"}
    assert {"LIRR", "LIMM"} <= net.callsign_firs("LIUP_CTR")
    assert net.callsign_firs("LIRR_NE_CTR") == {"LIRR"}


def test_the_network_atis_first_then_the_metar_never_both():
    assert net.atis_or_metar("vatsim", VATSIM, "LIRF", "departure", "LIRF METAR")["source"] == "ATIS VATSIM"
    assert net.atis_or_metar("vatsim", VATSIM, "LDZA", "arrival", "LDZA 031200Z")["source"] == "METAR"
    assert net.atis_or_metar("", {}, "LDZA", None, None) is None
    ivao = net.atis_or_metar("ivao", IVAO, "LIRF", "departure", None)
    assert ivao["text"] == "Roma Fiumicino information C\nRWY 25 in use"  # IVAO's server line left out


def test_a_phase_only_in_a_dedicated_atis_callsign():
    assert atis_kind("LEPA_A_ATIS") == "arrival" and atis_kind("EDDF_DEP_ATIS") == "departure"
    assert atis_kind("EHAM_A_TWR") == "both" and atis_kind("LIRF_ATIS") == "both" and atis_kind("X_Q_ATIS") == "both"
    assert [a["callsign"] for a in atis_texts("vatsim", VATSIM, "LEPA", "arrival")] == ["LEPA_A_ATIS"]
    assert [a["callsign"] for a in atis_texts("ivao", IVAO, "EHAM", "departure")] == ["EHAM_A_TWR"]


def test_the_network_receipts():
    found = net.coverage("vatsim", VATSIM, ofp())
    text = net.network_receipt(found, [{"network": "METAR", "callsign": "LDZA", "text": "LDZA 031200Z"}],
                               network="vatsim").plain_text()
    assert "ATC ON THE ROUTE" in text and "LIRR_NE_CTR" in text and "-- METAR LDZA --" in text
    assert "METAR only" in net.network_receipt([], [], network="").plain_text()


# --- the live check -----------------------------------------------------------------------------------------------


def test_the_live_check_prints_only_what_changed():
    m = Monitor(ofp(), Windows())
    first = net.coverage("vatsim", VATSIM, ofp())
    m.baseline(first, {"LIRF": ("ATIS VATSIM", "B"), "LDZA": ("METAR", "x")})
    assert m.last_weather == {"LIRF": ("ATIS VATSIM", "B")}  # the arrival's printed when its window opens
    now = STD - 600
    assert not m.check(first, {"LIRF": ("ATIS VATSIM", "B")}, now).any
    later = [c for c in first if c["callsign"] != "LIRR_NE_CTR"] + [
        {"network": "VATSIM", "callsign": "LIRF_GND", "frequency": "121.900", "scope": "DEP"}]
    changes = m.check(later, {"LIRF": ("ATIS VATSIM", "C")}, now)
    assert changes.added == {("VATSIM", "LIRF_GND")} and changes.removed == {("VATSIM", "LIRR_NE_CTR")}
    assert changes.freq_before[("VATSIM", "LIRR_NE_CTR")] == "124.200"
    assert changes.weather == [("LIRF", "ATIS VATSIM", "C")]


def test_the_departure_and_arrival_windows():
    m = Monitor(ofp(), Windows(departure_cutoff_min=90, arrival_lead_min=30))
    assert m.weather_airports(STD) == [("LIRF", "departure")]
    assert m.departure_over(STD + 45 * 60)  # 90 asked: 45 at most
    assert m.weather_airports(STA - 20 * 60) == [("LDZA", "arrival")]
    assert not m.finished(STA + 29 * 60) and m.finished(STA + 31 * 60)
    m.baseline([], {})
    gnd = [{"network": "VATSIM", "callsign": "LDZA_GND", "frequency": "121.8"}]
    assert not m.check(gnd, {}, STA - 60 * 60).added  # the arrival's positions: not before its window
    assert m.check([], {}, STA - 20 * 60).removed == {("VATSIM", "LDZA_GND")}  # its going, inside it


def test_the_departures_centre_stops_unless_the_flight_stays_in_its_fir():
    away = Monitor(ofp(), Windows())
    away.baseline([], {})
    rome = [{"network": "VATSIM", "callsign": "LIRR_CTR", "frequency": "125.5"}]
    assert not away.check(rome, {}, STD + 50 * 60).added
    italy = [{"network": "VATSIM", "callsign": "LIUP_CTR", "frequency": "127.1"}]
    assert away.check(italy, {}, STD + 50 * 60).added == {("VATSIM", "LIUP_CTR")}  # all Italy: LIBB still ahead
    domestic = Monitor(ofp(dest="LICC", altn="LICJ", fir_dest="LIRR", enroute=[]), Windows())
    domestic.baseline([], {})
    assert domestic.check(rome, {}, STD + 50 * 60).added == {("VATSIM", "LIRR_CTR")}  # LIRF to LICC: all in LIRR


def test_a_new_baseline_prints_nothing_for_what_it_finds():
    m = Monitor(ofp(), Windows())
    m.baseline(net.coverage("vatsim", VATSIM, ofp()), {})
    ivao = net.coverage("ivao", IVAO, ofp())
    m.baseline(ivao, {"LIRF": ("ATIS IVAO", "C")}, departure_only=False)
    assert not m.check(ivao, {"LIRF": ("ATIS IVAO", "C")}, STD).any


# --- the network's ATIS for ATC -----------------------------------------------------------------------------------


def test_the_networks_atis_is_read_as_a_real_one():
    reports = network_atis("LIRF", "vatsim", VATSIM, now_zulu="1155")
    assert [(r.letter, r.zulu, r.kind, r.source) for r in reports] == [("B", "1150", "both", "vatsim")]
    parsed = real.parse(reports[0].text, reports[0].kind, source=reports[0].source, zulu=reports[0].zulu)
    assert parsed.letter == "B" and parsed.departing == ("25",) and parsed.landing == ("16L",)
    ivao = network_atis("LIRF", "ivao", IVAO, now_zulu="1155")
    assert ivao[0].letter == "C" and ivao[0].zulu == "1155" and ivao[0].source == "ivao"
    assert network_atis("LDZA", "vatsim", VATSIM) is None


def test_the_networks_atis_before_the_airports_real_one():
    guru = [AtisReport(t=0.0, icao="LIRF", letter="Q", text="ATIS Q", source="atis.guru")]
    found = {"LIRF": [AtisReport(t=0.0, icao="LIRF", letter="B", text="ATIS B", source="vatsim")]}
    store = NetworkAtisStore("vatsim", lambda icao, max_age_s=None: guru, background=False,
                             fetcher=lambda icao, network: found.get(icao))
    assert store.get("LIRF")[0].source == "vatsim"
    assert store.get("LDZA") == guru  # no controller's there
    store.set_network("")  # Only LocalTC
    assert store.get("LIRF") == guru


def test_atc_keeps_one_source_of_an_airports_atis():
    from localtc.atc_core.engine import AtcEngine, EngineConfig

    engine = AtcEngine(EngineConfig(destination="LIRF", cruise_ft=5000, callsign="AZA123", seed=7))
    engine.handle(AtisReport(t=1.0, icao="LIRF", letter="Q", kind="arrival", zulu="1150", source="atis.guru",
                             text="LIRF ARR ATIS Q 1150Z. RWY IN USE FOR ARRIVALS 16L."))
    engine.handle(AtisReport(t=2.0, icao="LIRF", letter="B", kind="both", zulu="1150", source="vatsim",
                             text="ATIS B 1150Z. RWY IN USE 25."))
    assert {k: v.source for k, v in engine._real_atis.items()} == {("LIRF", "both"): "vatsim"}
    engine.handle(AtisReport(t=3.0, icao="LIRF", letter="R", kind="arrival", zulu="1220", source="atis.guru",
                             text="LIRF ARR ATIS R 1220Z. RWY IN USE FOR ARRIVALS 16L."))
    assert {k: v.source for k, v in engine._real_atis.items()} == {("LIRF", "arrival"): "atis.guru"}


def test_the_printer_page_checks_the_network_of_the_atc_tab_and_starts_the_live_check(monkeypatch):
    import asyncio

    from localtc.config import Config
    from localtc.ui.printer_api import PrinterRoutes

    class Controller:
        cfg = Config()
        published: list = []

        def publish(self, kind, data):
            self.published.append(kind)

    c = Controller()
    c.cfg.printer.auto_print = False
    page = PrinterRoutes(c)
    page.ofp = ofp()
    monkeypatch.setattr(page, "_fetch_feed", lambda network: {"vatsim": VATSIM, "ivao": IVAO}.get(network, {}))
    monkeypatch.setattr(PrinterRoutes, "_metar", staticmethod(lambda icao: f"{icao} 031150Z 25010KT CAVOK"))

    async def run():
        state = await page.api_check({})  # Only LocalTC: no controllers, the METARs
        assert state["network"] == "" and state["coverage"] == [] and {w["source"] for w in state["weather"]} == {"METAR"}
        page.stop_monitor()
        c.cfg.atc.online_integration, c.cfg.atc.online_network = True, "vatsim"
        state = await page.api_check({})
        assert state["network"] == "vatsim" and "LIRR_NE_CTR" in [x["callsign"] for x in state["coverage"]]
        assert [w["source"] for w in state["weather"]] == ["ATIS VATSIM", "METAR"]
        assert state["monitor"]["active"]
        page.stop_monitor()

    asyncio.run(run())
    assert "printer" in c.published


def test_the_printer_takes_the_ofp_of_the_flights_plan_only_and_follows_the_flight(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from localtc.config import Config
    from localtc.ui.printer_api import PrinterRoutes

    class Controller:
        cfg = Config()
        plan = None

        def publish(self, kind, data):
            pass

    c = Controller()
    c.cfg.printer.auto_print = False
    page = PrinterRoutes(c)
    page.ofp = ofp()
    page.ofp["params"]["static_id"] = "ABC"
    monkeypatch.setattr(page, "_fetch_feed", lambda network: {})
    monkeypatch.setattr(PrinterRoutes, "_metar", staticmethod(lambda icao: f"{icao} 031150Z 25010KT CAVOK"))
    assert "printer/fetch" not in [path for _method, path in page.routes()]  # New Flight imports it, once

    async def run():
        c.plan = SimpleNamespace(simbrief_id="ABC", origin="LIRF", destination="LDZA")
        assert page.matches_plan()
        page.flight_started()  # the live check with the flight
        await asyncio.sleep(0.05)
        assert page.monitor is not None
        page.landed()  # down: nothing more to print
        assert page.monitor is None
        page.flight_started()
        await asyncio.sleep(0.05)
        c.plan = SimpleNamespace(simbrief_id="", origin="LIMC", destination="EGLL")  # another plan typed in
        page.plan_changed()
        assert page.monitor is None and not page.state()["plan_matches"]
        page.flight_started()
        await asyncio.sleep(0.05)
        assert page.monitor is None  # not for another flight's OFP

    asyncio.run(run())


def test_new_flights_simbrief_import_gives_the_printer_its_ofp_once_the_plan_is_saved(monkeypatch, tmp_path):
    import asyncio

    import localtc.flightplan as flightplan
    import localtc.ui.controller as controller_mod
    from localtc.config import Config
    from localtc.ui.controller import AppController

    monkeypatch.setattr(flightplan, "ofp_path", lambda: tmp_path / "simbrief_ofp.json")
    data = ofp()
    data["params"]["static_id"] = "ABC"
    fetched = []
    monkeypatch.setattr(controller_mod, "fetch_simbrief_data", lambda user: fetched.append(user) or data)
    cfg = Config()
    cfg.ui.simbrief_user = "me"
    cfg.printer.auto_print = False
    c = AppController(cfg, plan_path=tmp_path / "flightplan.json", cache=None)

    async def run():
        r = await c.api_simbrief({"user": "me"})
        assert c.printer.ofp is None  # fetched, not yet the flight's
        await c.api_plan({"plan": r["plan"]})
        assert c.printer.ofp is data and c.printer.matches_plan()
        assert flightplan.load_ofp() == data
        await c.api_plan({"origin": "LIMC", "destination": "EGLL", "callsign": "AZA1", "route": "DCT"})
        assert not c.printer.matches_plan()  # a typed plan: the OFP isn't its

    asyncio.run(run())
    assert fetched == ["me"]  # one SimBrief import


def test_the_paper_saver_prints_the_atis_and_not_the_controllers(monkeypatch):
    import asyncio

    from localtc.config import Config
    from localtc.ui.printer_api import PrinterRoutes

    class Controller:
        cfg = Config()

        def publish(self, kind, data):
            pass

    c = Controller()
    c.cfg.printer.auto_print, c.cfg.printer.printer, c.cfg.printer.live_updates = True, "Thermal", False
    c.cfg.atc.online_integration, c.cfg.atc.online_network = True, "vatsim"
    page = PrinterRoutes(c)
    page.ofp = ofp()
    monkeypatch.setattr(page, "_fetch_feed", lambda network: {"vatsim": VATSIM, "ivao": IVAO}.get(network, {}))
    monkeypatch.setattr(PrinterRoutes, "_metar", staticmethod(lambda icao: f"{icao} 031150Z 25010KT CAVOK"))
    printed = []
    monkeypatch.setattr(page, "_print", lambda receipt, job, quiet=False: printed.append(job) or True)
    asyncio.run(page.api_check({}))
    assert printed == ["network"]
    printed.clear()
    c.cfg.printer.paper_saver = True
    asyncio.run(page.api_check({}))
    assert printed == ["ATIS"]


def _free_page(monkeypatch, uses: dict):
    """A Printer page on a PC without Pro, the server's counts in ``uses``."""
    from localtc.config import Config
    from localtc.ui.printer_api import PrinterRoutes

    class Controller:
        cfg = Config()
        saved: list = []

        def publish(self, kind, data):
            pass

        async def api_save_settings(self, args):
            self.saved.append(args)

    monkeypatch.setattr(lic, "original_app_signature", lambda: "")

    def consume(code, feature):
        uses[feature] = uses.get(feature, 0) + 1
        return {"allowed": uses[feature] <= lic.FREE_USES, "unlocked": False, "used": uses[feature], "limit": 3}

    monkeypatch.setattr(lic, "consume", consume)
    c = Controller()
    c.cfg.printer.auto_print = False
    page = PrinterRoutes(c)
    page.ofp = ofp()
    monkeypatch.setattr(page, "_fetch_feed", lambda network: {"vatsim": VATSIM}.get(network, {}))
    monkeypatch.setattr(PrinterRoutes, "_metar", staticmethod(lambda icao: f"{icao} 031150Z 25010KT CAVOK"))
    return page, c


def test_without_pro_three_free_checks_and_no_live_check(monkeypatch):
    import asyncio

    from localtc.ui.server import HttpError

    uses: dict = {}
    page, c = _free_page(monkeypatch, uses)
    assert not page.licensed and page.state()["pro"]["machine_id"] == "AAAA-BBBB-CCCC-DDDD"

    async def run():
        for _ in range(3):
            state = await page.api_check({})
            assert not state["monitor"]  # the live check is Pro
        with pytest.raises(HttpError) as refused:
            await page.api_check({})
        assert refused.value.status == 402
        await page.api_search({"icao": "LIRF"})
        await page.api_search({"icao": "LIRF", "quiet": True})  # the page's own refresh: no use taken
        with pytest.raises(HttpError):
            await page.api_monitor({"on": True})

    asyncio.run(run())
    assert uses == {"network_check": 4, "metar_search": 1}


def test_an_unlock_from_the_server_or_a_key_is_kept(monkeypatch):
    import asyncio

    from localtc.ui.server import HttpError

    page, c = _free_page(monkeypatch, {})
    monkeypatch.setattr(lic, "check_unlock", lambda code: None)

    async def run():
        assert not (await page.api_pro_check({}))["pro"]["licensed"]
        with pytest.raises(HttpError):
            await page.api_pro_key({"key": "forged"})
        monkeypatch.setattr(lic, "check_unlock", lambda code: "signed")
        assert (await page.api_pro_check({}))["pro"]["licensed"]

    asyncio.run(run())
    assert c.saved == [{"settings": {"printer": {"license_signature": "signed"}}}]


def test_the_descent_prints_the_arrivals_latest_once(monkeypatch):
    import asyncio

    page, c = _free_page(monkeypatch, {})
    page.licensed = True
    c.cfg.printer.printer = "Thermal"
    printed = []
    monkeypatch.setattr(page, "_print", lambda receipt, job, quiet=False: printed.append(job) or True)

    async def run():
        page.atc_said("center.climb")
        page.atc_said("center.descend_star")
        page.descent_started()  # the phase change after it: the same descent
        await asyncio.sleep(0)
        await page._print_descent_weather(wait_s=0)

    monkeypatch.setattr("localtc.ui.printer_api.DESCENT_PRINT_WAIT_S", 0.0)
    asyncio.run(run())
    assert printed.count("LDZA for the descent") >= 1 and page._descent_printed


def test_the_signature_check_is_ecdsa_p256():
    """Verified in plain Python: a signature made with a test key passes, changed in any way it doesn't."""
    import hashlib

    from localtc.printer.license import _G, _N, _mul

    d, k = 0x1234567890ABCDEF, 0xFEDCBA0987654321
    q = _mul(d, _G)
    public = "04" + q[0].to_bytes(32, "big").hex() + q[1].to_bytes(32, "big").hex()
    z = int.from_bytes(hashlib.sha256(b"AAAA-BBBB-CCCC-DDDD").digest(), "big")
    r = _mul(k, _G)[0] % _N
    s = pow(k, -1, _N) * (z + r * d) % _N
    signature = r.to_bytes(32, "big").hex() + s.to_bytes(32, "big").hex()
    assert REAL_VERIFY("AAAA-BBBB-CCCC-DDDD", signature, public)
    assert not REAL_VERIFY("AAAA-BBBB-CCCC-DDDE", signature, public)  # another PC's code
    forged = (s + 1).to_bytes(32, "big").hex()
    assert not REAL_VERIFY("AAAA-BBBB-CCCC-DDDD", signature[:64] + forged, public)
    assert not REAL_VERIFY("AAAA-BBBB-CCCC-DDDD", "", public) and not REAL_VERIFY("AAAA-BBBB-CCCC-DDDD", "zz", public)


def test_the_descents_print_is_not_printed_again_by_the_live_check(monkeypatch):
    """The arrival's METAR printed at the descent: the live check's arrival window opening minutes later printed it
    again (the same report, fetched twice)."""
    import asyncio

    page, c = _free_page(monkeypatch, {})
    page.licensed = True
    c.cfg.printer.printer = "Thermal"
    printed = []
    monkeypatch.setattr(page, "_print", lambda receipt, job, quiet=False: printed.append(job) or True)
    page.monitor = Monitor(page.ofp, page._windows())
    asyncio.run(page._print_descent_weather(wait_s=0))
    assert printed == ["LDZA for the descent"]
    source, text = page.monitor.last_weather["LDZA"]
    changes = page.monitor.check([], {"LDZA": (source, f"METAR {text} =")}, 0.0)  # the same report, written otherwise
    assert not changes.weather


def test_the_sections_picked_are_kept_with_the_rest_after_a_restart(tmp_path):
    from localtc.config import load_config, save_settings

    path = tmp_path / "settings.toml"
    cfg = load_config(settings=None)
    cfg.printer.sections = {**cfg.printer.sections, "metar_orig": True, "alternate": False}
    save_settings(cfg, base=load_config(settings=None), path=path)

    assert load_config(settings=path).printer.sections == cfg.printer.sections
    assert load_config(settings=path).printer.sections["general"] is True


def test_with_notamo_the_routes_notams_are_printed_in_brief(monkeypatch):
    import asyncio

    from localtc.printer import notams

    def notam(icao, q, text, start="202601010000", end="203001010000"):
        return {"icao_id": icao, "notam_qcode": q, "notam_effective_dtg": start, "notam_expire_dtg": end,
                "notam_text": f"A1/26 NOTAMN\n Q) X\n A) {icao} B) x C) y\n E) {text}\n REF AIP AD 2"}

    data = ofp()
    data["notams"] = {"notamdrec": [
        notam("LIRF", "QMXLC", "TWY B CLSD"), notam("LDZA", "QMRLC", "RWY 04 CLSD"), notam("LDZA", "QOBCE", "CRANE ERECTED"),
        notam("LDZA", "QFAXX", "BIRDS"), notam("LDZD", "QMPLC", "STAND 5 CLSD", end="202001010000"),
        notam("LIBB", "QWULW", "DRONES")]}
    text = notams.compose(data, language="en", now=STD).plain_text()
    assert "TWY B CLSD" in text and text.index("RWY 04 CLSD") < text.index("CRANE ERECTED") and "REF AIP" not in text
    assert "BIRDS" not in text and "STAND 5" not in text and "DRONES" not in text  # not for it, over, not an airport's
    assert "TWY B" not in notams.compose(data, ("arrival",), now=STD).plain_text()
    assert notams.compose(data, ("alternate",), now=STD) is None

    page, c = _free_page(monkeypatch, {})
    page.licensed, page.ofp = True, data
    c.cfg.printer.printer = "Thermal"
    printed = []
    monkeypatch.setattr(page, "_print", lambda receipt, job, quiet=False: printed.append(job) or True)
    asyncio.run(page._print_descent_weather(wait_s=0))
    assert "NOTAM" not in printed  # off until the pilot says they fly with Notamo
    c.cfg.printer.notamo = True
    asyncio.run(page._print_descent_weather(wait_s=0))
    asyncio.run(page.api_print_ofp({}))
    assert printed.count("NOTAM") == 2


def test_a_metar_is_printed_again_only_for_what_matters():
    from localtc.printer.monitor import worth_printing

    def metar(text):
        return ("METAR", text)

    seen = metar("METAR LIMJ 011920Z 21023KT 9999 FEW020 SCT030 14/08 Q1002")
    assert not worth_printing(seen, metar("METAR LIMJ 011950Z 21025KT 9999 FEW020 BKN055 14/08 Q1001"))
    assert worth_printing(seen, metar("METAR LIMJ 011950Z 21025G35KT 9999 FEW020 14/08 Q1002"))  # gusts
    assert worth_printing(seen, metar("METAR LIMJ 011950Z 21023KT 4000 -RA BKN012 14/08 Q1002"))  # rain, ceiling
    assert worth_printing(seen, metar("METAR LIMJ 011950Z 03022KT 9999 FEW020 14/08 Q1002"))  # the wind round
    atis = ("ATIS VATSIM", "LIMJ ARR AND DEP ATIS A. 1950Z. QNH 1001")
    assert not worth_printing(atis, ("ATIS VATSIM", "LIMJ ARR AND DEP ATIS A. 2020Z. QNH 1001"))
    assert worth_printing(atis, ("ATIS VATSIM", "LIMJ ARR AND DEP ATIS B. 2020Z. QNH 1001"))
    assert worth_printing(seen, atis) and not worth_printing(atis, seen)
