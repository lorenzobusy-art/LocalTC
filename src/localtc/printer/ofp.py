"""The SimBrief OFP on the cockpit printer, section by section (as the pilot picks them), and the AIRAC cycle.

The OFP is SimBrief's JSON as it comes (``flightplan.fetch_simbrief_data``): its XML turned into JSON, so a field
left empty is ``{}`` and not "" (``g``), and ``atc.fir_enroute`` is a string when the route crosses one FIR and a list
when it crosses more (``route_codes``).
"""

from datetime import date, datetime, timedelta, timezone
from typing import Any

from localtc.printer.escpos import FEED_RECESSED, ReceiptBuilder

SECTIONS = ("general", "fuel_weights", "alternate", "weather_notam", "metar_orig", "metar_dest", "metar_altn",
            "airac_check")
AIRAC_ANCHOR = date(2025, 1, 23)  # cycle 2501's first day; each cycle is 28 days, starting on a Thursday

# The receipts' words, in English and Italian (the window's language; others print English).
WORDS = {
    "en": {"none_alt": "No alternate planned", "no_wx": "No weather available", "no_metar": "METAR not available",
           "airac_ofp": "OFP cycle", "airac_now": "Current cycle", "airac_valid": "Valid", "airac_na": "OFP AIRAC not available.",
           "airac_ok": "Navigation data up to date.", "airac_old": "WARNING: OFP AIRAC differs from the current one.",
           "no_section": "No section selected.", "local": "Local", "online": "ONLINE NETWORK",
           "coverage": "ATC ON THE ROUTE", "no_coverage": "No ATC coverage found.", "atis": "ATIS/METAR",
           "no_atis": "No ATIS/METAR found for departure/arrival.", "atc_update": "ATC UPDATE",
           "atc_new": "NEW ATC ONLINE", "atc_gone": "ATC DISCONNECTED", "atc_now": "ATC ONLINE NOW",
           "atis_update": "ATIS UPDATE", "updated": "Updated", "no_network": "No network chosen (Only LocalTC): METAR only."},
    "it": {"none_alt": "Nessun alternato pianificato", "no_wx": "Nessun dato meteo disponibile",
           "no_metar": "METAR non disponibile", "airac_ofp": "Ciclo OFP", "airac_now": "Ciclo attuale",
           "airac_valid": "Valido", "airac_na": "Ciclo AIRAC dell'OFP non disponibile.",
           "airac_ok": "Dati di navigazione aggiornati.", "airac_old": "ATTENZIONE: AIRAC dell'OFP diverso da quello attuale.",
           "no_section": "Nessuna sezione selezionata.", "local": "Locale", "online": "RETE ONLINE",
           "coverage": "COPERTURA ATC SULLA ROTTA", "no_coverage": "Nessuna copertura ATC trovata.", "atis": "ATIS/METAR",
           "no_atis": "Nessun ATIS/METAR trovato per partenza/arrivo.", "atc_update": "AGGIORNAMENTO ATC",
           "atc_new": "NUOVI COLLEGAMENTI ATC", "atc_gone": "ATC DISCONNESSI", "atc_now": "ATC ATTUALMENTE CONNESSI",
           "atis_update": "AGGIORNAMENTO ATIS", "updated": "Aggiornato",
           "no_network": "Nessuna rete scelta (solo LocalTC): solo METAR."},
}


def words(language: str) -> dict[str, str]:
    return WORDS.get((language or "en")[:2], WORDS["en"])


def g(d: Any, key: str, default: Any = "") -> Any:
    """``d[key]``, and ``default`` for SimBrief's empty fields ({})."""
    if not isinstance(d, dict):
        return default
    value = d.get(key, default)
    return default if isinstance(value, dict) and not value else value


def section(ofp: dict, name: str) -> dict:
    value = ofp.get(name) if isinstance(ofp, dict) else None
    return value if isinstance(value, dict) else {}


def route_codes(ofp: dict) -> tuple[str, str, str, set[str], set[str]]:
    """(origin, destination, alternate, the flight's airports, the FIRs the route crosses: the departure's,
    the destination's, the alternate's and each one en route)."""
    origin, dest, altn = (str(g(section(ofp, k), "icao_code")).strip().upper()
                          for k in ("origin", "destination", "alternate"))
    atc = section(ofp, "atc")
    enroute = atc.get("fir_enroute") or []
    if isinstance(enroute, str):  # one FIR: a string ("LSAS"), not a list
        enroute = enroute.split()
    firs = {g(atc, "fir_orig"), g(atc, "fir_dest"), g(atc, "fir_altn"), *[c for c in enroute if isinstance(c, str)]}

    def clean(codes) -> set[str]:
        return {c.strip().upper() for c in codes if isinstance(c, str) and c.strip()}

    return origin, dest, altn, clean({origin, dest, altn}), clean(firs)


def later_firs(ofp: dict) -> set[str]:
    """The FIRs after the departure's: en route, the destination's and the alternate's."""
    atc = section(ofp, "atc")
    enroute = atc.get("fir_enroute") or []
    if isinstance(enroute, str):
        enroute = enroute.split()
    codes = {g(atc, "fir_dest"), g(atc, "fir_altn"), *[c for c in enroute if isinstance(c, str)]}
    return {c.strip().upper() for c in codes if isinstance(c, str) and c.strip()}


def schedule(ofp: dict) -> tuple[int | None, int | None]:
    """(STD, STA) as Unix seconds, None where the OFP has none."""
    times = section(ofp, "times")

    def epoch(value) -> int | None:
        try:
            return int(value) or None
        except (TypeError, ValueError):
            return None

    return epoch(times.get("sched_out")), epoch(times.get("sched_in"))


def summary(ofp: dict) -> dict:
    """What the page shows of the OFP loaded."""
    general, atc, aircraft = section(ofp, "general"), section(ofp, "atc"), section(ofp, "aircraft")
    origin, dest, altn, _airports, firs = route_codes(ofp)
    std, sta = schedule(ofp)
    return {"callsign": g(atc, "callsign") or f"{g(general, 'icao_airline')}{g(general, 'flight_number')}",
            "origin": origin, "destination": dest, "alternate": altn, "aircraft": g(aircraft, "icaocode"),
            "registration": g(aircraft, "reg"), "std": std, "sta": sta, "firs": sorted(firs),
            "airac": g(section(ofp, "params"), "airac")}


# --- formats ----------------------------------------------------------------------------------------------------


def fmt_num(value, default: str = "-") -> str:
    try:
        return f"{int(float(value)):,}".replace(",", " ")
    except (TypeError, ValueError):
        return default


def fmt_time(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%H:%MZ")
    except (TypeError, ValueError, OSError):
        return "--:--"


def fmt_time_local(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%H:%M")
    except (TypeError, ValueError, OSError):
        return "--:--"


def fmt_date(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%d %b %Y").upper()
    except (TypeError, ValueError, OSError):
        return ""


def fmt_duration(seconds) -> str:
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "-"
    hours, rest = divmod(total, 3600)
    return f"{hours}h{rest // 60:02d}m"


def fmt_fl(feet) -> str:
    try:
        return f"FL{int(float(feet)) // 100:03d}"
    except (TypeError, ValueError):
        return "-"


def step_climbs(text) -> list[str]:
    """"LIPZ/0190/ROVIG/0230" -> ["LIPZ FL190", "ROVIG FL230"]."""
    if not text or not isinstance(text, str):
        return []
    parts = text.split("/")
    steps = []
    for i in range(0, len(parts) - 1, 2):
        fix, level = parts[i], parts[i + 1]
        try:
            level = f"FL{int(level):03d}"
        except ValueError:
            pass
        steps.append(f"{fix} {level}")
    return steps


def units(ofp: dict) -> str:
    return "KG" if g(section(ofp, "params"), "units", "kgs") == "kgs" else "LB"


def _start_on_or_before(day: date) -> date:
    return AIRAC_ANCHOR + timedelta(days=28 * ((day - AIRAC_ANCHOR).days // 28))


def current_airac(today: date | None = None) -> tuple[str, date, date]:
    """(the cycle in effect, "2601"; its first day; its last day)."""
    start = _start_on_or_before(today or date.today())
    first = _start_on_or_before(date(start.year, 1, 1))
    if first.year < start.year:
        first += timedelta(days=28)
    return f"{start.year % 100:02d}{(start - first).days // 28 + 1:02d}", start, start + timedelta(days=27)


# --- sections ---------------------------------------------------------------------------------------------------


def section_general(b: ReceiptBuilder, ofp: dict, w: dict, local_time: bool = False) -> None:
    general, origin, dest = section(ofp, "general"), section(ofp, "origin"), section(ofp, "destination")
    atc, times, aircraft = section(ofp, "atc"), section(ofp, "times"), section(ofp, "aircraft")
    callsign = g(atc, "callsign") or f"{g(general, 'icao_airline')}{g(general, 'flight_number')}"
    b.bold_center(callsign or "FLIGHT")
    b.center_line(f"{g(origin, 'icao_code', '----')} > {g(dest, 'icao_code', '----')}")
    b.separator()
    b.line(f"A/C: {g(aircraft, 'icaocode', '-')}  REG: {g(aircraft, 'reg', '-')}")
    b.line(f"DATE: {fmt_date(times.get('sched_out'))}")
    b.line(f"STD: {fmt_time(times.get('sched_out'))}   STA: {fmt_time(times.get('sched_in'))}")
    if local_time:
        b.line(f"{w['local']}: {fmt_time_local(times.get('sched_out'))} - {fmt_time_local(times.get('sched_in'))}")
    b.line(f"BLOCK TIME: {fmt_duration(times.get('est_block'))}")
    b.line(f"AIR TIME: {fmt_duration(times.get('est_time_enroute'))}")
    b.line(f"CRUISE ALT: {fmt_fl(g(general, 'initial_altitude', '0'))}")
    steps = step_climbs(g(general, "stepclimb_string"))
    if len(steps) > 1:
        b.line("STEP CLIMB: " + " / ".join(steps))
    sid, star = g(general, "sid_ident"), g(general, "star_ident")
    if sid or star:
        b.blank()
        b.bold_line("SID / STAR")
        if sid:
            b.line(f"SID: RWY {g(origin, 'plan_rwy', '-')} - {sid}")
        if star:
            b.line(f"STAR: RWY {g(dest, 'plan_rwy', '-')} - {star}")
    b.blank()
    b.bold_line("ROUTE")
    b.line(g(general, "route") or g(atc, "route") or "N/A")


def section_fuel_weights(b: ReceiptBuilder, ofp: dict, w: dict) -> None:
    fuel, weights, u = section(ofp, "fuel"), section(ofp, "weights"), units(ofp)
    b.bold_line("FUEL PLAN")
    b.separator()
    for label, key in (("Taxi", "taxi"), ("Trip", "enroute_burn"), ("Contingency", "contingency"),
                       ("Alternate", "alternate_burn"), ("Reserve", "reserve"), ("Extra", "extra")):
        b.line(f"{label}: {fmt_num(fuel.get(key))} {u}")
    b.separator()
    b.line(f"BLOCK FUEL: {fmt_num(fuel.get('plan_ramp'))} {u}")
    b.line(f"T/O FUEL: {fmt_num(fuel.get('plan_takeoff'))} {u}")
    b.line(f"LDG FUEL: {fmt_num(fuel.get('plan_landing'))} {u}")
    b.blank()
    b.bold_line("WEIGHTS")
    b.separator()
    b.line(f"ZFW: {fmt_num(weights.get('est_zfw'))} {u} (MAX {fmt_num(weights.get('max_zfw'))})")
    b.line(f"TOW: {fmt_num(weights.get('est_tow'))} {u} (MAX {fmt_num(weights.get('max_tow'))})")
    b.line(f"LDW: {fmt_num(weights.get('est_ldw'))} {u} (MAX {fmt_num(weights.get('max_ldw'))})")
    b.line(f"PAYLOAD: {fmt_num(weights.get('payload'))} {u}   PAX: {g(weights, 'pax_count', '-')}")


def section_alternate(b: ReceiptBuilder, ofp: dict, w: dict) -> None:
    alt = section(ofp, "alternate")
    b.bold_line("ALTERNATE")
    b.separator()
    if not g(alt, "icao_code"):
        b.line(w["none_alt"])
        return
    b.line(f"{g(alt, 'icao_code', '----')} - {g(alt, 'name', '')}")
    b.line(f"RWY: {g(alt, 'plan_rwy', '-')}   DIST: {g(alt, 'distance', '-')} NM")
    b.line(f"FUEL TO ALTN: {fmt_num(alt.get('burn'))} {units(ofp)}")
    if route := g(alt, "route"):
        b.blank()
        b.line("ROUTE:")
        b.line(route)


def section_weather_notam(b: ReceiptBuilder, ofp: dict, w: dict) -> None:
    weather, notams = section(ofp, "weather"), section(ofp, "notams")
    airports = route_codes(ofp)[3]
    b.bold_line("WEATHER")
    b.separator()
    any_weather = False
    for label, metar_key, taf_key in (("ORIG", "orig_metar", "orig_taf"), ("DEST", "dest_metar", "dest_taf"),
                                      ("ALTN", "altn_metar", "altn_taf")):
        metar, taf = g(weather, metar_key), g(weather, taf_key)
        if not metar and not taf:
            continue
        any_weather = True
        b.line(f"-- {label} --")
        if metar:
            b.line(f"METAR {metar}")
        if taf:
            b.line(f"TAF {taf}")
        b.blank()
    if not any_weather:
        b.line(w["no_wx"])
    records = notams.get("notamdrec")
    if isinstance(records, dict):
        records = [records]
    if records:
        # SimBrief's FIR-wide NOTAMs too: the flight's airports' only (all, if that leaves none)
        records = [r for r in records if g(r, "icao_id") in airports] or records
        b.bold_line(f"NOTAM ({len(records)})")
        b.separator()
        for record in records:
            b.line(f"[{g(record, 'icao_id', '-')}] {g(record, 'notam_id', '-')}")
            b.line(g(record, "notam_report") or g(record, "notam_text", ""))
            b.blank()


def _section_metar(b: ReceiptBuilder, ofp: dict, w: dict, label: str, key: str) -> None:
    b.bold_center(f"METAR {label}")
    b.separator()
    b.line(g(section(ofp, "weather"), key) or w["no_metar"])


def section_airac(b: ReceiptBuilder, ofp: dict, w: dict, today: date | None = None) -> None:
    planned = g(section(ofp, "params"), "airac")
    code, start, end = current_airac(today)
    b.bold_line("AIRAC")
    b.separator()
    b.line(f"{w['airac_ofp']}: {planned or 'N/A'}")
    b.line(f"{w['airac_now']}: {code}")
    b.line(f"{w['airac_valid']}: {start.strftime('%d %b').upper()} - {end.strftime('%d %b %Y').upper()}")
    b.line(w["airac_na"] if not planned else w["airac_ok"] if str(planned) == code else w["airac_old"])


BUILDERS = {
    "general": section_general,
    "fuel_weights": section_fuel_weights,
    "alternate": section_alternate,
    "weather_notam": section_weather_notam,
    "metar_orig": lambda b, ofp, w: _section_metar(b, ofp, w, "ORIG", "orig_metar"),
    "metar_dest": lambda b, ofp, w: _section_metar(b, ofp, w, "DEST", "dest_metar"),
    "metar_altn": lambda b, ofp, w: _section_metar(b, ofp, w, "ALTN", "altn_metar"),
    "airac_check": section_airac,
}


def compose(ofp: dict, sections: dict[str, bool], *, width: int = 30, font_size: str = "normal",
            language: str = "en", local_time: bool = False, feed_lines: int = FEED_RECESSED) -> ReceiptBuilder:
    """The OFP's receipt: the sections picked, in their fixed order, a line between each."""
    w = words(language)
    b = ReceiptBuilder(width=width, font_size=font_size)
    printed = False
    for name in SECTIONS:
        if not sections.get(name):
            continue
        if printed:
            b.blank()
            b.separator()
            b.blank()
        if name == "general":
            section_general(b, ofp, w, local_time=local_time)
        else:
            BUILDERS[name](b, ofp, w)
        printed = True
    if not printed:
        b.line(w["no_section"])
    b.finish(feed_lines)
    return b
