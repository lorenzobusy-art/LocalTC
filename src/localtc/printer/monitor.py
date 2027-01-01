"""The live check in flight: every few minutes the network's controllers on the route and the departure's and arrival's
ATIS (or METAR), and a receipt only for what changed since the last one.

- It starts from the manual check (its baseline: nothing printed for what that check already showed) and stops with a
  new OFP or at STA + ``STOP_AFTER_MIN``.
- The departure's ATIS and positions until STD + the pilot's minutes (``departure_cutoff_min``, never past
  ``DEPARTURE_CAP_MIN``); the arrival's from STA - ``arrival_lead_min`` (its ATIS printed as soon as that window
  opens: nothing seen of it before counts). A centre covering only the departure's FIR stops at STD +
  ``DEPARTURE_CAP_MIN`` (one covering a FIR still ahead, like LIUP_CTR on a domestic flight, never does). The
  alternate's positions always.
- Another network chosen: a new baseline, nothing printed (the old network's controllers aren't "disconnected").

Pure logic: ``check`` takes what was fetched and the time, and says what to print. ``ui.printer_api`` fetches, runs
it on its own schedule and prints.
"""

import re
from dataclasses import dataclass, field

from localtc.printer.network import FIR_POSITIONS, callsign_firs, position, scope_map, scope_of
from localtc.printer.ofp import g, later_firs, route_codes, schedule, section

MIN_INTERVAL_MIN = 5
STOP_AFTER_MIN = 30  # after STA
DEPARTURE_CAP_MIN = 45  # the most after STD the departure's ATIS and positions (and its FIR's centre) are followed


@dataclass
class Windows:
    """The pilot's settings for the departure and the arrival."""

    departure: bool = True
    departure_cutoff_min: int = 15
    arrival: bool = True
    arrival_lead_min: int = 30


@dataclass
class Changes:
    added: set[tuple[str, str]] = field(default_factory=set)
    removed: set[tuple[str, str]] = field(default_factory=set)
    freq_now: dict = field(default_factory=dict)
    freq_before: dict = field(default_factory=dict)
    weather: list[tuple[str, str, str]] = field(default_factory=list)  # (icao, source, text)

    @property
    def any(self) -> bool:
        return bool(self.added or self.removed or self.weather)


class Monitor:
    def __init__(self, ofp: dict, windows: Windows) -> None:
        self.ofp = ofp
        self.windows = windows
        self.origin, self.destination, _altn, _airports, _firs = route_codes(ofp)
        self.std, self.sta = schedule(ofp)
        self.departure_fir = str(g(section(ofp, "atc"), "fir_orig")).strip().upper()
        self.later_firs = later_firs(ofp)
        self.scopes = scope_map(ofp)
        self.last: frozenset[tuple[str, str]] = frozenset()
        self.last_freq: dict[tuple[str, str], str] = {}
        self.last_weather: dict[str, tuple[str, str]] = {}
        self.airborne = False  # taken off: the departure's ATIS or METAR isn't wanted any more

    # --- the windows ---

    def departure_over(self, now: float) -> bool:
        if not self.windows.departure:
            return True
        if self.std is None:
            return False
        return now >= self.std + min(max(0, self.windows.departure_cutoff_min), DEPARTURE_CAP_MIN) * 60

    def arrival_open(self, now: float) -> bool:
        return self.windows.arrival and self.sta is not None and now >= self.sta - max(0, self.windows.arrival_lead_min) * 60

    def departure_fir_over(self, now: float) -> bool:
        return self.std is not None and now >= self.std + DEPARTURE_CAP_MIN * 60

    def finished(self, now: float) -> bool:
        return self.sta is not None and now > self.sta + STOP_AFTER_MIN * 60

    def weather_airports(self, now: float) -> list[tuple[str, str]]:
        """The airports whose ATIS or METAR is followed now: [(icao, "departure" | "arrival")]."""
        out = []
        if self.origin and not self.airborne and not self.departure_over(now):
            out.append((self.origin, "departure"))
        if self.destination and self.arrival_open(now):
            out.append((self.destination, "arrival"))
        return out

    # --- the checks ---

    @staticmethod
    def _signature(found: list[dict]) -> frozenset[tuple[str, str]]:
        return frozenset((c["network"], c["callsign"]) for c in found)

    @staticmethod
    def _freqs(found: list[dict]) -> dict[tuple[str, str], str]:
        return {(c["network"], c["callsign"]): c.get("frequency") or "-" for c in found}

    def baseline(self, found: list[dict], weather: dict[str, tuple[str, str]], *, departure_only: bool = True) -> None:
        """What's been seen, nothing printed for it: the manual check's (the departure's weather only: the arrival's
        is printed when its window opens), or a new network's (everything)."""
        self.last, self.last_freq = self._signature(found), self._freqs(found)
        self.last_weather = {k: v for k, v in weather.items() if not departure_only or k == self.origin}

    def _gated(self, callsign: str, now: float) -> bool:
        scope = scope_of(callsign, self.scopes)
        if scope == "DEP" and self.departure_over(now):
            return True
        if scope == "ARR" and not self.arrival_open(now):
            return True
        if scope == "ENR" and self.departure_fir and self.departure_fir_over(now) and position(callsign) in FIR_POSITIONS:
            firs = callsign_firs(callsign)
            return self.departure_fir in firs and not (firs & self.later_firs)
        return False

    def check(self, found: list[dict], weather: dict[str, tuple[str, str]], now: float) -> Changes:
        """This check's controllers on the route and the followed airports' (source, text): what changed."""
        new = self._signature(found)
        changes = Changes(freq_now=self._freqs(found), freq_before=dict(self.last_freq))
        changes.added = {(n, c) for n, c in new - self.last if not self._gated(c, now)}
        changes.removed = {(n, c) for n, c in self.last - new if not self._gated(c, now)}
        for icao, entry in weather.items():
            if not worth_printing(self.last_weather.get(icao), entry):
                continue
            self.last_weather[icao] = entry
            changes.weather.append((icao, entry[0], entry[1]))
        self.last, self.last_freq = new, changes.freq_now
        return changes


def _report_key(entry: tuple[str, str] | None) -> str:
    """A report's words, whatever its spacing, its "METAR"/"SPECI" in front or its closing "=": one report fetched twice
    (or from two places) is one."""
    if entry is None:
        return ""
    words = " ".join(entry[1].split()).rstrip("= ").upper()
    for head in ("METAR ", "SPECI "):
        words = words.removeprefix(head)
    return words


_LETTERS = "ALFA ALPHA BRAVO CHARLIE DELTA ECHO FOXTROT GOLF HOTEL INDIA JULIETT JULIET KILO LIMA MIKE NOVEMBER " \
           "OSCAR PAPA QUEBEC ROMEO SIERRA TANGO UNIFORM VICTOR WHISKEY XRAY X-RAY YANKEE ZULU"
_ATIS_LETTER = re.compile(rf"\b(?:ATIS|INFORMATION|INFO)\s+(?:INFORMATION\s+|INFO\s+)?([A-Z]|{'|'.join(_LETTERS.split())})\b")
_WIND = re.compile(r"\b(\d{3}|VRB)(\d{2,3})(?:G(\d{2,3}))?(KT|MPS)\b")
_PHENOMENA = re.compile(r"(?<!\S)(?:[-+]|VC)?(?:TS|SH|FZ|BL|DR|MI|BC|PR)?(?:DZ|RA|SN|SG|PL|GR|GS|FG|SQ|FC|SS|DS)+(?!\S)"
                        r"|(?<!\S)(?:[-+]|VC)?TS(?!\S)")
_CEILINGS_FT = (200, 500, 1000, 1500, 3000)
_VISIBILITY_M = (800, 1500, 3000, 5000, 8000)
WIND_KT, WIND_DEG, QNH_HPA = 10, 60, 3.0


def _metar_facts(text: str) -> dict:
    """What of a METAR matters to a crew: wind, visibility, weather, ceiling, storm clouds, QNH."""
    words = " " + " ".join(text.split()).upper().split(" RMK ")[0].split(" TEMPO ")[0].split(" BECMG ")[0] + " "
    wind = _WIND.search(words)
    vis = re.search(r"\s(\d{4})(?:NDV)?\s", words[words.find("KT"):] if "KT" in words else words)
    ceilings = [int(h) * 100 for h in re.findall(r"\b(?:BKN|OVC|VV)(\d{3})", words)]
    qnh = re.search(r"\bQ(\d{4})\b", words)
    inches = re.search(r"\bA(\d{4})\b", words)
    ceiling = min(ceilings, default=99999)
    metres = int(vis.group(1)) if vis else 9999
    return {"from": None if wind is None or wind.group(1) == "VRB" else int(wind.group(1)),
            "speed": int(wind.group(2)) if wind else 0, "gust": int(wind.group(3) or 0) if wind else 0,
            "visibility": sum(metres >= v for v in _VISIBILITY_M), "ceiling": sum(ceiling >= c for c in _CEILINGS_FT),
            "weather": set(_PHENOMENA.findall(words)), "storm": bool(re.search(r"\d{3}(?:CB|TCU)\b", words)),
            "qnh": float(qnh.group(1)) if qnh else int(inches.group(1)) * 0.338639 if inches else None}


def worth_printing(seen: tuple[str, str] | None, entry: tuple[str, str]) -> bool:
    """A report another receipt is worth: a new ATIS letter, or weather that changed in what matters. A METAR every half
    hour with the same weather, or the same one fetched again, is not ("two in a minute")."""
    if seen is None:
        return True
    if _report_key(seen) == _report_key(entry):
        return False
    atis, was_atis = entry[0].startswith("ATIS"), seen[0].startswith("ATIS")
    if atis != was_atis:
        return atis  # a controller's ATIS now: theirs; gone again, its METAR says nothing new
    if atis:
        old, new = (_ATIS_LETTER.findall(e[1].upper()) for e in (seen, entry))
        if old and new:
            return old[-1][0] != new[-1][0]
        return True
    if entry[1].lstrip().upper().startswith("SPECI"):
        return True
    a, b = _metar_facts(seen[1]), _metar_facts(entry[1])
    if any(a[k] != b[k] for k in ("visibility", "ceiling", "weather", "storm")):
        return True
    if abs(a["speed"] - b["speed"]) >= WIND_KT or abs(a["gust"] - b["gust"]) >= WIND_KT:
        return True
    if a["from"] is not None and b["from"] is not None and max(a["speed"], b["speed"]) >= WIND_KT \
            and abs((a["from"] - b["from"] + 180) % 360 - 180) >= WIND_DEG:
        return True
    return a["qnh"] is not None and b["qnh"] is not None and abs(a["qnh"] - b["qnh"]) >= QNH_HPA
