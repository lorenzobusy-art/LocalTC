"""The online network's controllers along the flight's route, and the departure's and arrival's ATIS (or METAR), for
the cockpit printer.

The airports' positions (DEL, GND, TWR, APP) count on the flight's own airports (its origin, destination and
alternate); the centres (CTR, and FSS: the upper, many-FIR ones like VATSIM's Eurocontrol) on the FIRs the route
crosses. Never the other way round, so a nearby airport's tower or a centre's own airport don't show up. A centre's
callsign isn't always its FIR's code ("ADR_W_CTR" is Zagreb, LDZO; "LON_S_CTR" London, EGTT; "LIUP_CTR" all of
Italy): ``fir_aliases`` has those, the longest prefix first.
"""

from collections.abc import Iterable

from localtc.online import atis_texts
from localtc.printer.escpos import FEED_RECESSED, ReceiptBuilder
from localtc.printer.fir_aliases import FIR_CALLSIGN_ALIASES
from localtc.printer.ofp import route_codes, words

AIRPORT_POSITIONS = {"DEL", "GND", "TWR", "APP"}
FIR_POSITIONS = {"CTR", "FSS"}
NETWORK_NAMES = {"vatsim": "VATSIM", "ivao": "IVAO"}
NETWORK_RANK = {"VATSIM": 0, "IVAO": 1}
# The flight's order: departure's clearance to approach, the centres, the arrival's approach to its clearance, then
# the alternate's.
POSITION_RANK = {
    ("DEP", "DEL"): 0, ("DEP", "GND"): 1, ("DEP", "TWR"): 2, ("DEP", "APP"): 3,
    ("ENR", "CTR"): 4, ("ENR", "FSS"): 4,
    ("ARR", "APP"): 5, ("ARR", "TWR"): 6, ("ARR", "GND"): 7, ("ARR", "DEL"): 8,
    ("ALT", "CTR"): 9, ("ALT", "APP"): 10, ("ALT", "TWR"): 11, ("ALT", "GND"): 12, ("ALT", "DEL"): 13,
}
VATSIM_NO_FREQUENCY = "199.998"


def prefix(callsign: str | None) -> str:
    return (callsign or "").upper().split("_")[0]


def position(callsign: str | None) -> str:
    """The position, the callsign's last part ("LIRF_N_APP" -> "APP"); "" for a one-part callsign."""
    parts = (callsign or "").upper().split("_")
    return parts[-1] if len(parts) > 1 else ""


def callsign_firs(callsign: str | None) -> set[str]:
    """The FIRs a centre's callsign covers: its alias, the longest known prefix first ("ADR_W" before "ADR"); else
    its first part ("LIRR_NE_CTR" -> LIRR)."""
    parts = (callsign or "").upper().split("_")
    head = parts[:-1] if len(parts) > 1 else parts
    for n in range(len(head), 0, -1):
        if firs := FIR_CALLSIGN_ALIASES.get("_".join(head[:n])):
            return set(firs)
    return {head[0]} if head and head[0] else set()


def covers_route(callsign: str | None, airports: set[str], firs: set[str]) -> bool:
    pos = position(callsign)
    if pos in AIRPORT_POSITIONS and prefix(callsign) in airports:
        return True
    return pos in FIR_POSITIONS and bool(callsign_firs(callsign) & firs)


def controllers(network: str, data: dict) -> list[dict]:
    """The network's controllers in its feed: {network, callsign, frequency (None: none set), name}."""
    out = []
    if network == "vatsim":
        for c in data.get("controllers") or ():
            freq = str(c.get("frequency") or "") or None
            out.append({"network": "VATSIM", "callsign": str(c.get("callsign") or "").upper(),
                        "frequency": None if freq == VATSIM_NO_FREQUENCY else freq, "name": c.get("name")})
    elif network == "ivao":
        for c in ((data.get("clients") or {}).get("atcs")) or ():
            freq = (c.get("atcSession") or {}).get("frequency")
            out.append({"network": "IVAO", "callsign": str(c.get("callsign") or "").upper(),
                        "frequency": str(freq) if freq else None, "name": None})
    return out


def scope_map(ofp: dict) -> dict[str, str]:
    """Each airport and FIR of the flight: DEP, ARR, ALT (its airports), ENR (every FIR the route crosses)."""
    origin, dest, altn, _airports, firs = route_codes(ofp)
    scope: dict[str, str] = {}
    if origin:
        scope[origin] = "DEP"
    if dest:
        scope[dest] = "ARR"
    if altn:
        scope.setdefault(altn, "ALT")
    for fir in firs:
        scope.setdefault(fir, "ENR")
    return scope


def scope_of(callsign: str | None, scopes: dict[str, str]) -> str:
    if position(callsign) in FIR_POSITIONS:
        return "ENR" if any(scopes.get(f) == "ENR" for f in callsign_firs(callsign)) else ""
    return scopes.get(prefix(callsign), "")


def sort_key(network: str, callsign: str, scope: str) -> tuple:
    return NETWORK_RANK.get(network, 2), POSITION_RANK.get((scope, position(callsign)), 99), callsign or ""


def coverage(network: str, data: dict, ofp: dict) -> list[dict]:
    """The network's controllers on the flight's route, each with its scope, in the flight's order."""
    _o, _d, _a, airports, firs = route_codes(ofp)
    scopes = scope_map(ofp)
    found = [dict(c, scope=scope_of(c["callsign"], scopes)) for c in controllers(network, data)
             if covers_route(c["callsign"], airports, firs)]
    found.sort(key=lambda c: sort_key(c["network"], c["callsign"], c["scope"]))
    return found


def line(entry: dict) -> str:
    """"[VATSIM] [ENR] LIRR_NE1_CTR  124.200"."""
    return f"[{entry['network']}] [{entry.get('scope', '')}] {entry['callsign']}  {entry.get('frequency') or '-'}"


def atis_or_metar(network: str, data: dict, icao: str, phase: str | None, metar: str | None) -> dict | None:
    """The airport's one text: the network's ATIS where a controller broadcasts one, else its METAR; never both.
    {network ("VATSIM", "IVAO", "METAR"), callsign, text, source ("ATIS VATSIM", "METAR")}; None: neither."""
    if network and data:
        found = atis_texts(network, data, icao, phase)
        if found:
            a = found[0]
            return {"network": a["network"], "callsign": a["callsign"], "text": a["text"], "source": f"ATIS {a['network']}"}
    if metar:
        return {"network": "METAR", "callsign": icao.upper(), "text": metar, "source": "METAR"}
    return None


# --- receipts ---------------------------------------------------------------------------------------------------


def network_receipt(found: list[dict], weather: list[dict], *, width: int = 30, font_size: str = "normal",
                    language: str = "en", network: str = "", feed_lines: int = FEED_RECESSED) -> ReceiptBuilder:
    """The manual check: the controllers on the route, then the departure's and arrival's ATIS or METAR."""
    w = words(language)
    b = ReceiptBuilder(width=width, font_size=font_size)
    b.bold_center(w["online"])
    b.separator()
    b.bold_line(w["coverage"])
    if not network:
        b.line(w["no_network"])
    elif found:
        for entry in found:
            b.line(line(entry))
    else:
        b.line(w["no_coverage"])
    b.blank()
    b.bold_line(w["atis"])
    if weather:
        for entry in weather:
            b.line(f"-- {entry['network']} {entry['callsign']} --")
            b.line(entry["text"])
            b.blank()
    else:
        b.line(w["no_atis"])
    b.finish(feed_lines)
    return b


def atc_update_receipt(added: Iterable[tuple[str, str]], removed: Iterable[tuple[str, str]], freq_now: dict,
                       freq_before: dict, scopes: dict[str, str], found: list[dict], *, width: int = 30,
                       font_size: str = "normal", language: str = "en", feed_lines: int = FEED_RECESSED) -> ReceiptBuilder:
    """Who came on and who went (the frequency they had), then everyone on the route now."""
    w = words(language)
    b = ReceiptBuilder(width=width, font_size=font_size)
    b.bold_center(w["atc_update"])
    b.separator()
    for title, which, freqs in ((w["atc_new"], added, freq_now), (w["atc_gone"], removed, freq_before)):
        which = sorted(which, key=lambda t: sort_key(t[0], t[1], scope_of(t[1], scopes)))
        if not which:
            continue
        b.bold_line(title)
        for network, callsign in which:
            b.line(line({"network": network, "callsign": callsign, "scope": scope_of(callsign, scopes),
                         "frequency": freqs.get((network, callsign))}))
        b.blank()
    b.bold_line(w["atc_now"])
    if found:
        for entry in found:
            b.line(line(entry))
    else:
        b.line(w["no_coverage"])
    b.blank()
    b.finish(feed_lines)
    return b


def atis_update_receipt(changes: list[tuple[str, str, str]], stamp: str, *, width: int = 30, font_size: str = "normal",
                        language: str = "en", feed_lines: int = FEED_RECESSED) -> ReceiptBuilder:
    """Each airport's new ATIS or METAR ((icao, source, text)), and when."""
    w = words(language)
    b = ReceiptBuilder(width=width, font_size=font_size)
    b.bold_center(w["atis_update"])
    b.separator()
    for icao, source, text in changes:
        b.bold_line(f"{icao} -- {source}")
        b.line(text)
        b.blank()
    b.line(f"{w['updated']}: {stamp}")
    b.finish(feed_lines)
    return b


def single_receipt(entry: dict, stamp: str, *, width: int = 30, font_size: str = "normal", language: str = "en",
                   feed_lines: int = FEED_RECESSED) -> ReceiptBuilder:
    """One airport's ATIS or METAR (the search's)."""
    w = words(language)
    b = ReceiptBuilder(width=width, font_size=font_size)
    b.bold_center(f"{entry['callsign'] if entry['network'] == 'METAR' else prefix(entry['callsign'])} {entry['source']}")
    b.separator()
    b.line(entry["text"])
    b.blank()
    b.line(f"{w['updated']}: {stamp}")
    b.finish(feed_lines)
    return b
