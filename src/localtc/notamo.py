"""The route's airports' closures from the OFP's NOTAMs (SimBrief), for a pilot flying with Notamo (which puts the works
and their barriers into the scenery): runways and taxiways closed go to ATC as the airport's real NOTAMs
(``NoticesReport``), and closed stands with them, so nobody is sent through or onto an obstacle.
"""

import json
import logging
import re
import time
from pathlib import Path

from localtc.printer.notams import in_force, records
from localtc.sim_api import NoticeItem, NoticesReport

log = logging.getLogger(__name__)

_RESTRICTED = re.compile(r"\b(?:RESTRICTED|EXC|EXCEPT|FOR (?:ACFT|AIRCRAFT)|TO (?:ACFT|AIRCRAFT)|WINGSPAN|CODE [C-F])\b")
_CLOSED = re.compile(r"\bCL(?:O)?S(?:E)?D\b")
_NAME = r"[A-Z]{1,2}\d{0,3}[A-Z]?"
_RUNWAY = r"\d{1,2}[LRC]?"
_TWY = re.compile(rf"\bTWY(?:S)?(?: LINK)? ({_NAME})\b")
_SEGMENT = re.compile(rf"\bTWY(?: LINK)? ({_NAME}) (?:CL(?:O)?SE?D )?(?:BTN|BETWEEN|FROM|FM) (TWY(?: LINK)?|RWY) ({_NAME}|{_RUNWAY}) "
                      rf"(?:AND|TO) (?:(TWY(?: LINK)?|RWY) )?({_NAME}|{_RUNWAY})\b")
_PARTIAL = re.compile(rf"\bTWY(?: LINK)? ({_NAME}) (?:CL(?:O)?SE?D )?(?:BTN|BETWEEN|FROM|FM|NORTH|SOUTH|EAST|WEST|ABEAM)\b")
_STANDS = re.compile(r"\b(?:STANDS?|PS)\b(?: NR| NUMBER)?(?: CL(?:O)?SED)?(?: DUE (?:TO )?(?:WIP|WORKS?))?\s*:?\s*")
_STAND = re.compile(r"(?:[A-Z]?\d{1,3}[A-Z]?)$")


def _words(record: dict) -> str:
    """The NOTAM's E) item in capitals, on one line."""
    raw = str(record.get("notam_text") or "")
    found = re.search(r"(?:^|\s)E\)\s*(.*?)(?=\n\s*[FG]\)\s|\Z)", raw, re.S)
    return " ".join((found.group(1) if found else raw).upper().split())


def _stands(text: str) -> list[str]:
    """"ACFT STANDS 401 402 AND 404 CLOSED", "CLSD PARKING STANDS DUE TO WIP: S1,S2 6,7,7B THE ..." -> the stands."""
    out: list[str] = []
    for found in _STANDS.finditer(text):
        if re.search(r"\b(?:HLP|HELI\w*)\b[\w ]{0,12}$", text[:found.start()]):
            continue  # a helicopter's stand: "HLP WEST STAND 1" isn't gate 1
        if re.search(r"\b(?:FROM|FM|TO|BTN|BETWEEN|ABEAM|BEHIND|OF|AT)\s+(?:ACFT\s+)?$", text[:found.start()]):
            continue  # a place, not a closure: "TWY A FROM PS 6 TO ...", "EAST OF ACFT STAND B35"
        for token in re.split(r"[\s,;]+", text[found.end():]):
            token = token.strip(".")
            if token in ("AND", "&", ""):
                continue
            if not _STAND.fullmatch(token):
                break
            out.append(token)
    return out


def closures(text: str) -> tuple[list[tuple[str, str, str]], list[str], list[str]]:
    """(runways and taxiways closed as (kind, subject, detail), stands closed, taxiways closed only in part) of one
    NOTAM's words. A restriction ("for code D aircraft") is no closure; a stretch whose ends aren't taxiways or
    runways doesn't close the whole taxiway."""
    notices: list[tuple[str, str, str]] = []
    stands: list[str] = []
    partial: list[str] = []
    if not _CLOSED.search(text):
        return notices, stands, partial
    stands += _stands(text)
    for sentence in re.split(r"(?:^|\s)- |\.(?:\s|$)|;", text):
        if not _CLOSED.search(sentence) or _RESTRICTED.search(sentence):
            continue
        if m := re.search(rf"\bRWY ({_RUNWAY}(?:/{_RUNWAY})?)\b[^,]{{0,20}}?\bCL(?:O)?SE?D\b"
                          rf"|\bCL(?:O)?SE?D\b:? RWY ({_RUNWAY}(?:/{_RUNWAY})?)\b", sentence):
            if not re.search(r"\b(?:TWY|BTN|BETWEEN|TAXIING|CROSSING)\b", sentence[:m.start()]):
                notices.append(("runway_closed", m.group(1) or m.group(2), ""))
                continue
        rest = sentence
        for m in _SEGMENT.finditer(sentence):
            ref = lambda kind, name: f"RWY {name.zfill(2)}" if kind and kind.startswith("RWY") else name  # noqa: E731
            notices.append(("taxiway_closed", m.group(1), f"{ref(m.group(2), m.group(3))}/{ref(m.group(4) or m.group(2), m.group(5))}"))
            rest = rest.replace(m.group(0), " ")
        for m in _PARTIAL.finditer(rest):
            partial.append(m.group(1))
        rest = re.sub(_PARTIAL.pattern + r".*$", " ", rest)  # (what follows says where, not what else is closed)
        notices += [("taxiway_closed", name, "") for name in _TWY.findall(rest)]
    return notices, stands, partial


def report(ofp: dict, icao: str, when: float | None = None) -> NoticesReport | None:
    """What's closed at ``icao`` at ``when`` (now) by the OFP's NOTAMs; None: the OFP says nothing of that airport."""
    when = time.time() if when is None else when
    mine = [r for r in records(ofp) if r.get("icao_id") == icao]
    if not mine:
        return None
    notices: dict[tuple[str, str, str], NoticeItem] = {}
    stands: dict[str, None] = {}
    partial: dict[str, None] = {}
    current = [r for r in mine if in_force(r, when)]
    for record in current:
        found, closed, part = closures(_words(record))
        for kind, subject, detail in found:
            notices.setdefault((kind, subject, detail),
                               NoticeItem(kind=kind, subject=subject, detail=detail, id=str(record.get("notam_id") or "NOTAM")))
        stands.update(dict.fromkeys(closed))
        partial.update(dict.fromkeys(part))
    return NoticesReport(t=0.0, icao=icao, notices=tuple(notices.values()), stands=tuple(stands),
                         partial=tuple(partial), source="SimBrief NOTAMs", count=len(current))


class Notamo:
    """The reports from the OFP kept on disk (``simbrief_ofp.json``), read again when it changes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._read: tuple[float, dict] | None = None

    def get(self, icao: str) -> NoticesReport | None:
        try:
            changed = self.path.stat().st_mtime
            if self._read is None or self._read[0] != changed:
                self._read = (changed, json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None
        return report(self._read[1], icao)
