"""The route's airports' NOTAMs in short, for the cockpit printer: the departure's, the arrival's and the alternate's
before the flight, the arrival's again at the descent.

From the OFP SimBrief gives (``notams.notamdrec``): no other source, no key. What's kept is what shows on the airport
or changes how it's flown (closures, ILS and navaids, works, cranes and obstacles, drones, balloons and jumps: the
things Notamo, https://notamo.flyingart.dev/, puts into the scenery); the rest is only counted. Only the NOTAMs in
force when the flight is there: the departure's at STD, the arrival's and alternate's at STA.
"""

import re
import time
from datetime import datetime, timezone

from localtc.printer.escpos import FEED_RECESSED, ReceiptBuilder
from localtc.printer.ofp import g, route_codes, schedule, section

MARGIN_S = 3600.0  # early or late by this much: still in force
TEXT_CHARS = 110  # one NOTAM's words on the receipt
PER_AIRPORT = 12
PER_KIND = {"obstacle": 3, "warning": 3, "stand": 3}  # an airport's thirty cranes don't bury its closed runway

# The Q code's subject (its second and third letters), in the order printed.
KINDS = ("runway", "approach", "taxiway", "works", "stand", "obstacle", "warning")

WORDS = {
    "en": {"title": "NOTAM IN BRIEF", "departure": "DEPARTURE", "arrival": "ARRIVAL", "alternate": "ALTERNATE",
           "more": "+{n} other NOTAMs", "runway": "RWY/AD", "approach": "APPROACH/NAV", "taxiway": "TAXIWAYS",
           "works": "WORKS", "stand": "APRON/STANDS", "obstacle": "OBSTACLES", "warning": "WARNINGS"},
    "it": {"title": "NOTAM IN BREVE", "departure": "PARTENZA", "arrival": "ARRIVO", "alternate": "ALTERNATO",
           "more": "+{n} altri NOTAM", "runway": "PISTA/AEROPORTO", "approach": "AVVICINAMENTO/RADIO",
           "taxiway": "VIE DI RULLAGGIO", "works": "LAVORI", "stand": "PIAZZALE/STAND", "obstacle": "OSTACOLI",
           "warning": "AVVISI"},
}


def kind_of(record: dict) -> str | None:
    """What the NOTAM is about, or None: not for the receipt (charts, hours, fees, procedures' paperwork)."""
    q = str(g(record, "notam_qcode")).upper()
    subject, condition = q[1:3], q[3:5]
    if condition == "HW":  # work in progress
        return "works"
    if subject == "FA" and condition not in ("LC", "LT", "LP", "AS", "AU"):  # the airport itself: closed or limited
        return None
    if subject in ("MR", "MT", "MD", "FA"):
        return "runway"
    if subject[:1] in ("I", "N") or subject == "PI":
        return "approach"
    if subject == "MX":
        return "taxiway"
    if subject in ("MN", "MP", "MA", "MK"):
        return "stand"
    if subject == "OB":
        return "obstacle"
    if subject[:1] == "W":
        return "warning"
    return None


def _when(record: dict, *keys: str) -> float | None:
    for key in keys:
        raw = str(g(record, key))
        if len(raw) >= 12 and raw[:12].isdigit():
            try:
                return datetime.strptime(raw[:12], "%Y%m%d%H%M").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
    return None


def in_force(record: dict, when: float) -> bool:
    start = _when(record, "notam_effective_dtg")
    end = _when(record, "notam_expire_dtg", "notam_expire_dtg_estimated")
    return (start is None or start <= when + MARGIN_S) and (end is None or end >= when - MARGIN_S)


def brief_text(record: dict) -> str:
    """The NOTAM's own words (its E) item), without the references and remarks, cut to a few lines."""
    raw = str(g(record, "notam_text"))
    found = re.search(r"(?:^|\s)E\)\s*(.*?)(?=\n\s*[FG]\)\s|\Z)", raw, re.S)
    text = found.group(1) if found else str(g(record, "notam_report")) or raw
    text = " ".join(text.split())
    text = re.split(r"\s(?:REF:? AIP|RMK\b|CREATED:)", text)[0].strip(" .")
    if len(text) > TEXT_CHARS:
        text = text[:TEXT_CHARS].rsplit(" ", 1)[0] + "..."
    return text


def records(ofp: dict) -> list[dict]:
    found = section(ofp, "notams").get("notamdrec")
    found = [found] if isinstance(found, dict) else found or []
    return [r for r in found if isinstance(r, dict)]


def for_airport(ofp: dict, icao: str, when: float) -> tuple[list[tuple[str, str]], int]:
    """([(kind, words)] to print, in order; how many more are in force and left out)."""
    mine = [r for r in records(ofp) if g(r, "icao_id") == icao and in_force(r, when)]
    picked: list[tuple[str, str]] = []
    counts: dict[str, int] = {}
    seen: set[str] = set()
    newest = sorted(mine, key=lambda r: _when(r, "notam_effective_dtg") or 0.0, reverse=True)
    for record in sorted(newest, key=lambda r: KINDS.index(kind_of(r)) if kind_of(r) else len(KINDS)):
        kind, text = kind_of(record), brief_text(record)
        if kind is None or not text or text in seen or text.startswith("TRIGGER NOTAM"):  # an AIP amendment's notice
            continue
        seen.add(text)
        if len(picked) >= PER_AIRPORT or counts.get(kind, 0) >= PER_KIND.get(kind, PER_AIRPORT):
            continue
        counts[kind] = counts.get(kind, 0) + 1
        picked.append((kind, text))
    return picked, len(mine) - len(picked)


def compose(ofp: dict, phases: tuple[str, ...] = ("departure", "arrival", "alternate"), *, width: int = 30,
            font_size: str = "normal", language: str = "en", feed_lines: int = FEED_RECESSED,
            now: float | None = None) -> ReceiptBuilder | None:
    """The receipt, or None: nothing worth printing for those airports."""
    w = WORDS.get((language or "en")[:2], WORDS["en"])
    origin, dest, altn = route_codes(ofp)[:3]
    std, sta = schedule(ofp)
    now = time.time() if now is None else now
    airports = {"departure": (origin, std), "arrival": (dest, sta), "alternate": (altn, sta)}
    found = []
    for phase in phases:
        icao, when = airports[phase]
        if not icao:
            continue
        picked, more = for_airport(ofp, icao, when or now)
        if picked:
            found.append((phase, icao, picked, more))
    if not found:
        return None
    b = ReceiptBuilder(width=width, font_size=font_size)
    b.bold_center(w["title"])
    for phase, icao, picked, more in found:
        b.separator()
        b.bold_line(f"{icao} {w[phase]}")
        last = ""
        for kind, text in picked:
            if kind != last:
                b.blank()
                b.bold_line(w[kind])
                last = kind
            b.line(f"- {text}")
        if more:
            b.line(w["more"].format(n=more))
    b.finish(feed_lines)
    return b
