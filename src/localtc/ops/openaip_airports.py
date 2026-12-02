"""The airports' real frequencies and runways, from openAIP (the pilot's own free key), cached on disk.

The sim's frequencies are often old or rounded: Malpensa's tower came out as "Malpensa Planning Tower 120.9" and
Fiumicino's as 118.705, where the charts, ChartFox and VATSIM have 128.35 / 123.6 and 118.70. openAIP's airports have
each frequency by kind (tower, ground, delivery, approach, departure, ATIS), named, with the primary one marked, and
each runway with its length, width and surface.

``AirportStore.get(icao)`` answers at once from memory or the disk cache (kept for an AIRAC cycle); an airport not
cached yet is fetched on a background thread and ``get`` returns None until it's in (the sim's frequencies meanwhile).
Without an openAIP key nothing is asked: the sim's frequencies, as before. ``frequencies`` gives them as the sim's own
``Frequency`` records, so the ATC builds its controllers from them unchanged.
"""

import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

from localtc.sim_api.airport import Frequency

log = logging.getLogger(__name__)

AIRPORTS_URL = "https://api.core.openaip.net/api/airports"
MAX_AGE_S = 28 * 86400  # an AIRAC cycle
RETRY_S = 600.0
TIMEOUT_S = 20.0

# openAIP's frequency types, as the sim names its kinds (the ones LocalTC's controllers are built from). Information
# (FIS), gliding, lights and the like aren't a controller of the airport's.
KINDS = {0: "approach", 2: "approach", 5: "clearance", 6: "departure", 9: "ground", 14: "tower", 15: "atis"}
APRON_TYPE = 1  # an apron: a ground controller named so (``facilities.apron_word``)
SURFACES = {0: "asphalt", 1: "concrete", 2: "grass", 3: "sand", 4: "water", 5: "bitumen", 6: "brick", 7: "macadam",
            8: "stone", 9: "coral", 10: "clay", 11: "laterite", 12: "gravel", 13: "earth", 14: "ice", 15: "snow",
            17: "metal", 20: "wood"}
M_TO_FT = 3.28084


@dataclass(frozen=True)
class Runway:
    designator: str  # "16L"
    length_m: int
    width_m: int
    surface: str
    heading_true: int


@dataclass(frozen=True)
class RealAirport:
    icao: str
    name: str
    elevation_ft: int | None
    frequencies: tuple[tuple[str, float, str, bool], ...]  # (kind, MHz, name, primary)
    runways: tuple[Runway, ...]

    def as_frequencies(self) -> list[Frequency]:
        """As the sim's frequency records, the primary one of each kind first."""
        ordered = sorted(self.frequencies, key=lambda f: not f[3])
        return [Frequency(kind=kind, mhz=mhz, name=name) for kind, mhz, name, _ in ordered]

    def to_json(self) -> dict:
        return {"icao": self.icao, "name": self.name, "elevation_ft": self.elevation_ft,
                "frequencies": [list(f) for f in self.frequencies], "runways": [asdict(r) for r in self.runways]}

    @staticmethod
    def from_json(data: dict) -> "RealAirport":
        return RealAirport(data["icao"], data.get("name", ""), data.get("elevation_ft"),
                           tuple((k, float(m), n, bool(p)) for k, m, n, p in data.get("frequencies", [])),
                           tuple(Runway(**r) for r in data.get("runways", [])))


def _name(raw: str) -> str:
    """ "ISTANBUL TOWER1" -> "ISTANBUL TOWER" (a position's number glued on), "MALPENSA ARR. INFO" as it is."""
    return re.sub(r"(?<=[A-Z])\d+\b", "", (raw or "").upper()).strip()


def parse(icao: str, item: dict) -> RealAirport:
    """One airport of openAIP's ``/airports`` answer."""
    freqs = []
    for f in item.get("frequencies") or ():
        try:
            mhz = float(f.get("value"))
        except (TypeError, ValueError):
            continue
        if f.get("unit") not in (None, 2) or not 118.0 <= mhz < 137.0 or f.get("publicUse") is False:
            continue  # (MHz only, the airband, the public's)
        name = _name(f.get("name", ""))
        kind = KINDS.get(f.get("type"))
        if f.get("type") == APRON_TYPE:
            kind, name = "ground", name if re.search(r"\b(APRON|RAMP)\b", name) else f"{name} APRON".strip()
        if kind:
            freqs.append((kind, round(mhz, 3), name, bool(f.get("primary"))))
    runways = []
    for r in item.get("runways") or ():
        dim = r.get("dimension") or {}
        length, width = (dim.get("length") or {}), (dim.get("width") or {})
        to_m = lambda v: int(round(float(v.get("value") or 0) / (M_TO_FT if v.get("unit") == 1 else 1)))  # noqa: E731
        surface = SURFACES.get((r.get("surface") or {}).get("mainComposite"), "")
        runways.append(Runway(str(r.get("designator") or ""), to_m(length), to_m(width), surface, int(r.get("trueHeading") or 0)))
    elevation = item.get("elevation") or {}
    feet = elevation.get("value")
    if feet is not None and elevation.get("unit", 0) == 0:  # metres
        feet = feet * M_TO_FT
    return RealAirport(icao.upper(), item.get("name", ""), int(round(feet)) if feet is not None else None,
                       tuple(freqs), tuple(runways))


def fetch(icao: str, key: str, *, timeout_s: float = TIMEOUT_S) -> RealAirport | None:
    """The airport from openAIP, or None when it has no airport with that ICAO code."""
    url = AIRPORTS_URL + "?" + urllib.parse.urlencode({"search": icao.upper(), "limit": 10})
    request = urllib.request.Request(url, headers={"x-openaip-api-key": key, "User-Agent": "LocalTC (https://localtc.tech)"})
    with urllib.request.urlopen(request, timeout=timeout_s) as response:
        data = json.loads(response.read())
    item = next((a for a in data.get("items") or () if (a.get("icaoCode") or "").upper() == icao.upper()), None)
    return parse(icao, item) if item is not None else None


class AirportStore:
    """``key``: the openAIP key now ("" without one: nothing fetched)."""

    def __init__(self, directory: Path, key, *, fetcher=fetch, background: bool = True) -> None:
        self.directory = directory
        self.key = key
        self.fetcher = fetcher
        self.background = background
        self._memory: dict[str, RealAirport | None] = {}
        self._failed: dict[str, float] = {}
        self._fetching: set[str] = set()
        self._lock = threading.Lock()

    def _path(self, icao: str) -> Path:
        return self.directory / f"{icao}.json"

    def get(self, icao: str) -> RealAirport | None:
        icao = (icao or "").upper()
        if not icao.isalnum() or len(icao) != 4:
            return None
        with self._lock:
            if icao in self._memory:
                return self._memory[icao]
        path = self._path(icao)
        try:
            if path.exists() and time.time() - path.stat().st_mtime < MAX_AGE_S:
                raw = json.loads(path.read_text(encoding="utf-8"))
                data = RealAirport.from_json(raw) if raw else None
                with self._lock:
                    self._memory[icao] = data
                return data
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("openAIP cache for %s unreadable; fetching it again", icao)
        key = self.key() if callable(self.key) else self.key
        if not key:
            return None
        with self._lock:
            if icao in self._fetching or time.monotonic() - self._failed.get(icao, -RETRY_S) < RETRY_S:
                return None
            self._fetching.add(icao)
        if self.background:
            threading.Thread(target=self._load, args=(icao, key), name=f"openaip-{icao}", daemon=True).start()
            return None
        self._load(icao, key)
        with self._lock:
            return self._memory.get(icao)

    def frequencies(self, icao: str) -> list[Frequency] | None:
        """The airport's real frequencies as the sim's records, or None: not known (yet)."""
        data = self.get(icao)
        return data.as_frequencies() if data is not None and data.frequencies else None

    def _load(self, icao: str, key: str) -> None:
        try:
            data = self.fetcher(icao, key)
        except Exception as exc:  # noqa: BLE001 - offline, a bad key: the sim's frequencies for now
            log.info("openAIP airport %s not fetched: %s", icao, exc)
            with self._lock:
                self._failed[icao] = time.monotonic()
                self._fetching.discard(icao)
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._path(icao).write_text(json.dumps(data.to_json() if data is not None else {}), encoding="utf-8")
        except OSError:
            log.warning("openAIP cache for %s not saved", icao)
        log.info("openAIP airport %s: %s", icao,
                 f"{len(data.frequencies)} frequencies, {len(data.runways)} runways" if data is not None else "not found")
        with self._lock:
            self._memory[icao] = data
            self._fetching.discard(icao)


_SHARED: AirportStore | None = None


def shared() -> AirportStore:
    """The app's one store (ATC's frequencies and the Airport Lookup's card from the same cache), with the pilot's
    openAIP key from the credential store as it is now (set in Settings > Real-world data, used from the next ask)."""
    global _SHARED
    if _SHARED is None:
        from localtc.config import data_dir
        from localtc.ops.keys import default_keys

        keys = default_keys()
        _SHARED = AirportStore(data_dir() / "openaip_airports", lambda: keys.get("openaip") if keys.has("openaip") else "")
    return _SHARED


def card(data: RealAirport | None) -> dict | None:
    """The Airport Lookup's real-world part: the runways (length, width, surface) and the frequencies."""
    if data is None:
        return None
    return {"source": "openAIP", "elevation_ft": data.elevation_ft,
            "runways": [{"name": r.designator, "length_m": r.length_m, "length_ft": round(r.length_m * M_TO_FT),
                         "width_m": r.width_m, "surface": r.surface} for r in data.runways],
            "frequencies": [{"kind": k, "mhz": m, "name": n, "primary": p} for k, m, n, p in data.frequencies]}
