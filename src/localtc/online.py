"""The controllers online on VATSIM or IVAO, from the networks' public data feeds (no account, no key):

- VATSIM: ``data.vatsim.net/v3/vatsim-data.json`` (callsign, frequency, facility, visual range) and
  ``transceivers-data.json`` (where each controller's transceivers are). Refreshed by VATSIM every 15 s.
- IVAO: ``api.ivao.aero/v2/tracker/whazzup`` (callsign, frequency, position, where they are).

``OnlineStore.get()`` answers at once with the last list fetched, and fetches again in the background once it's a
minute old. The ATC never reaches the network: the list goes to it as ``OnlineAtc`` events (``atc_core.online``).

The same feeds carry the controllers' ATIS texts (VATSIM's ``atis[].text_atis``; IVAO's ``atis.lines`` in an ATIS's
or a tower's own session): ``atis_texts`` finds an airport's, ``network_atis`` makes ATC's ``AtisReport`` of them, and
``NetworkAtisStore`` keeps them, so the network's ATIS comes before ATIS.guru's and LocalTC's own where a controller
broadcasts one. Each feed is downloaded once for all of them (``feed``, kept ``FEED_KEEP_S``).
"""

import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from localtc.atc_core.online import airport_field, kind_of, range_of
from localtc.ops.fetch import http_json
from localtc.sim_api import AtisReport, OnlineController

log = logging.getLogger(__name__)

VATSIM_DATA = "https://data.vatsim.net/v3/vatsim-data.json"
VATSIM_TRANSCEIVERS = "https://data.vatsim.net/v3/transceivers-data.json"
IVAO_WHAZZUP = "https://api.ivao.aero/v2/tracker/whazzup"
REFRESH_S = 60.0  # the feeds asked once a minute
RETRY_S = 60.0  # ... and a minute after one failed
VATSIM_FACILITY = {1: "FSS", 2: "DEL", 3: "GND", 4: "TWR", 5: "APP", 6: "CTR"}
UNUSED_MHZ = 199.998  # VATSIM's "no frequency" (observers, a controller not yet primed)
AIRPORT_KINDS = ("DEL", "GND", "TWR", "APP", "ATIS")  # positions at an airport: there, when the feed has no place


def _airport_spot(callsign: str) -> tuple[float, float] | None:
    """Where an airport position is when the feed doesn't say: its airport (LIRF_TWR at Fiumicino; SEA_GND at KSEA)."""
    return airport_field(callsign.upper().split("_", 1)[0])


def parse_vatsim(data: dict, transceivers: list | None) -> list[OnlineController]:
    """VATSIM's controllers with a frequency, where their transceivers are (their airport's place without them)."""
    where: dict[str, tuple[float, float]] = {}
    for entry in transceivers or ():
        spots = [(t.get("latDeg"), t.get("lonDeg")) for t in entry.get("transceivers") or ()]
        spots = [(lat, lon) for lat, lon in spots if isinstance(lat, int | float) and isinstance(lon, int | float)]
        if spots and entry.get("callsign"):
            where[entry["callsign"].upper()] = (sum(s[0] for s in spots) / len(spots), sum(s[1] for s in spots) / len(spots))
    out = []
    for c in [*(data.get("controllers") or ()), *(data.get("atis") or ())]:
        callsign = str(c.get("callsign") or "").upper()
        try:
            mhz = float(c.get("frequency") or 0)
        except ValueError:
            continue
        kind = "ATIS" if callsign.endswith("_ATIS") else VATSIM_FACILITY.get(c.get("facility")) or kind_of(callsign)
        if not kind or not 118.0 <= mhz < 137.0 or abs(mhz - UNUSED_MHZ) < 0.001:
            continue
        spot = where.get(callsign) or (_airport_spot(callsign) if kind in AIRPORT_KINDS else None)
        if spot is None:
            continue
        out.append(OnlineController(callsign=callsign, frequency_mhz=round(mhz, 3), kind=kind, lat=spot[0], lon=spot[1],
                                    range_nm=range_of(kind, float(c.get("visual_range") or 0))))
    return out


def parse_ivao(data: dict) -> list[OnlineController]:
    """IVAO's controllers with a frequency and a place."""
    out = []
    for c in ((data.get("clients") or {}).get("atcs")) or ():
        callsign = str(c.get("callsign") or "").upper()
        session = c.get("atcSession") or {}
        track = c.get("lastTrack") or {}
        kind = str(session.get("position") or "").upper()
        if kind == "DEP":
            kind = "APP"
        elif kind not in ("DEL", "GND", "TWR", "APP", "CTR", "FSS", "ATIS"):
            kind = kind_of(callsign)
        try:
            mhz = float(session.get("frequency") or 0)
        except (TypeError, ValueError):
            continue
        if not kind or not 118.0 <= mhz < 137.0:
            continue
        try:
            lat, lon = float(track["latitude"]), float(track["longitude"])
        except (KeyError, TypeError, ValueError):
            spot = _airport_spot(callsign) if kind in AIRPORT_KINDS else None
            if spot is None:
                continue
            lat, lon = spot
        out.append(OnlineController(callsign=callsign, frequency_mhz=round(mhz, 3), kind=kind, lat=lat, lon=lon,
                                    range_nm=range_of(kind)))
    return out


GROUND_KT = 50  # a pilot slower than this is on the ground, where the network doesn't say


def _pilot(callsign: Any, lat: Any, lon: Any, alt: Any, hdg: Any, gs: Any, kind: Any, ground: Any = None) -> dict | None:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    gs = int(float(gs or 0))
    return {"callsign": str(callsign or "").upper(), "lat": lat, "lon": lon, "alt": int(float(alt or 0)),
            "hdg": int(float(hdg or 0)) % 360, "gs": gs, "type": str(kind or ""),
            "ground": bool(ground) if ground is not None else gs < GROUND_KT}


def parse_vatsim_pilots(data: dict) -> list[dict]:
    """VATSIM's pilots: where each is, how high and fast, its type (its flight plan's)."""
    out = []
    for p in data.get("pilots") or ():
        plan = p.get("flight_plan") or {}
        found = _pilot(p.get("callsign"), p.get("latitude"), p.get("longitude"), p.get("altitude"), p.get("heading"),
                       p.get("groundspeed"), plan.get("aircraft_short"))
        if found is not None and found["callsign"]:
            out.append(found)
    return out


def parse_ivao_pilots(data: dict) -> list[dict]:
    """IVAO's pilots, from their last position."""
    out = []
    for p in ((data.get("clients") or {}).get("pilots")) or ():
        track, plan = p.get("lastTrack") or {}, p.get("flightPlan") or {}
        found = _pilot(p.get("callsign"), track.get("latitude"), track.get("longitude"), track.get("altitude"),
                       track.get("heading"), track.get("groundSpeed"), plan.get("aircraftId"), track.get("onGround"))
        if found is not None and found["callsign"]:
            out.append(found)
    return out


FEED_KEEP_S = 30.0  # a feed (VATSIM's is a few MB, new every 15 s) downloaded at most this often, whoever asks
FEEDS = {"vatsim": VATSIM_DATA, "ivao": IVAO_WHAZZUP}
_feeds: dict[str, tuple[float, Any]] = {}
_feeds_lock = threading.Lock()


def feed(network: str, *, max_age_s: float = FEED_KEEP_S, getter: Callable[[str], Any] = http_json) -> dict:
    """The network's whole data feed (blocking): the copy downloaded in the last ``max_age_s``, else a new one. The
    ATC's controllers, the network's ATIS and the Printer's coverage all read the same download."""
    url = FEEDS.get(network)
    if url is None:
        raise ValueError(f"no such network: {network}")
    with _feeds_lock:
        held = _feeds.get(network)
        if held is not None and time.monotonic() - held[0] < max_age_s:
            return held[1]
    data = getter(url) or {}
    if not isinstance(data, dict):
        data = {}
    with _feeds_lock:
        _feeds[network] = (time.monotonic(), data)
    return data


def fetch_all(network: str, getter: Callable[[str], Any] = http_json) -> tuple[list[OnlineController], list[dict]]:
    """The network's controllers and pilots now (blocking): one download for both."""
    if network == "vatsim":
        data = (feed("vatsim") if getter is http_json else getter(VATSIM_DATA)) or {}
        try:
            transceivers = getter(VATSIM_TRANSCEIVERS)
        except Exception as exc:  # noqa: BLE001 - the airports' places still do for most
            log.info("VATSIM transceivers not fetched: %s", exc)
            transceivers = None
        return parse_vatsim(data, transceivers), parse_vatsim_pilots(data)
    if network == "ivao":
        data = (feed("ivao") if getter is http_json else getter(IVAO_WHAZZUP)) or {}
        return parse_ivao(data), parse_ivao_pilots(data)
    raise ValueError(f"no such network: {network}")


def fetch(network: str, getter: Callable[[str], Any] = http_json) -> list[OnlineController]:
    """The network's controllers now (blocking)."""
    return fetch_all(network, getter)[0]


class OnlineStore:
    """The last list of a network's controllers, fetched again in the background each minute."""

    def __init__(self, network: str, *, fetcher: Callable[[str], Any] = fetch_all,
                 background: bool = True, clock: Callable[[], float] = time.monotonic) -> None:
        self.network = network
        self.fetcher = fetcher
        self.background = background
        self.clock = clock
        self.refresh_s = REFRESH_S
        self._held: tuple[OnlineController, ...] | None = None
        self.pilots: tuple[dict, ...] = ()  # the network's pilots, last fetched (for the Live Map)
        self._got: float | None = None
        self._failed: float | None = None
        self.error = ""
        self._fetching = False
        self._lock = threading.Lock()

    def get(self) -> tuple[tuple[OnlineController, ...] | None, str]:
        """(the controllers last fetched, None before the first answer; why the newest fetch failed, "" fine)."""
        now = self.clock()
        with self._lock:
            due = (self._got is None or now - self._got >= self.refresh_s) \
                and (self._failed is None or now - self._failed >= RETRY_S) and not self._fetching
            if due:
                self._fetching = True
        if due:
            if self.background:
                threading.Thread(target=self._load, name=f"online-{self.network}", daemon=True).start()
            else:
                self._load()
        with self._lock:
            return self._held, self.error

    def pilots_near(self, lat: float, lon: float, nm: float) -> list[dict]:
        """The network's pilots within ``nm`` of a place (the Live Map's view of them)."""
        from localtc.sim_api.geo import haversine_nm

        return [p for p in self.pilots if haversine_nm(lat, lon, p["lat"], p["lon"]) <= nm]

    def _load(self) -> None:
        try:
            got = self.fetcher(self.network)
            pilots: tuple[dict, ...] | None = None
            if isinstance(got, tuple) and len(got) == 2 and isinstance(got[1], list | tuple):
                got, pilots = got[0], tuple(got[1])
            found = tuple(got)
        except Exception as exc:  # noqa: BLE001 - offline, or the network's feed down: the last list stands
            log.info("%s controllers not fetched: %s", self.network, exc)
            with self._lock:
                self._failed, self.error, self._fetching = self.clock(), str(exc) or type(exc).__name__, False
            return
        with self._lock:
            self._held, self._got, self._failed, self.error, self._fetching = found, self.clock(), None, "", False
            if pilots is not None:
                self.pilots = pilots
        log.info("%s: %d controllers online", self.network, len(found))


# --- the network's ATIS ----------------------------------------------------------------------------------------------

# The phase in a dedicated ATIS's callsign (LEPA_A_ATIS, EDDF_DEP_ATIS, LIRF_ARRIVAL_ATIS). In a controller's own
# callsign the same letter is a sector (EHAM_A_TWR): there it's no phase, and its ATIS is the airport's.
DEPARTURE_MARKERS = {"D", "DEP", "DEPARTING", "DEPARTURE"}
ARRIVAL_MARKERS = {"A", "ARR", "ARRIVAL", "ARRIVING"}


def atis_kind(callsign: str) -> str:
    """"departure", "arrival" or "both" (one ATIS for all, or a callsign that says nothing of a phase)."""
    parts = (callsign or "").upper().split("_")
    if len(parts) < 3 or parts[-1] != "ATIS":
        return "both"
    return "departure" if parts[-2] in DEPARTURE_MARKERS else "arrival" if parts[-2] in ARRIVAL_MARKERS else "both"


def atis_texts(network: str, data: dict, icao: str, phase: str | None = None) -> list[dict]:
    """The ATIS a controller of the network broadcasts at ``icao`` ({network, callsign, text, code, kind}), from its
    feed: VATSIM's ATIS stations, IVAO's ATIS in any session at the airport (often a tower's or an approach's own).
    ``phase`` ("departure", "arrival"): only the one for it where the airport has one of each (a combined one always)."""
    icao = (icao or "").upper()
    out = []
    if network == "vatsim":
        for a in data.get("atis") or ():
            callsign = str(a.get("callsign") or "").upper()
            lines = [str(x) for x in a.get("text_atis") or () if str(x).strip()]
            if callsign.split("_")[0] == icao and lines:
                out.append({"network": "VATSIM", "callsign": callsign, "text": "\n".join(lines),
                            "code": str(a.get("atis_code") or "").upper()[:1], "kind": atis_kind(callsign)})
    elif network == "ivao":
        for c in ((data.get("clients") or {}).get("atcs")) or ():
            callsign = str(c.get("callsign") or "").upper()
            atis = c.get("atis") or {}
            lines = [str(x) for x in atis.get("lines") or ()]
            # The first line is IVAO's server and the session's callsign ("ts-1.eu-west-2.ivao.aero/LIRF_TWR")
            if lines and lines[0].strip().upper().endswith(f"/{callsign}"):
                lines = lines[1:]
            lines = [x for x in lines if x.strip()]
            if callsign.split("_")[0] == icao and lines:
                revision = str(atis.get("revision") or "").upper()
                out.append({"network": "IVAO", "callsign": callsign, "text": "\n".join(lines),
                            "code": revision[:1] if revision[:1].isalpha() else "", "kind": atis_kind(callsign)})
    if phase in ("departure", "arrival"):
        out = [a for a in out if a["kind"] in ("both", phase)]
    return out


def network_atis(icao: str, network: str, data: dict | None = None, *, now_zulu: str = "") -> list[AtisReport] | None:
    """The network's ATIS at ``icao`` as ATC reads a real one (its letter, runways and approaches; the weather the real
    METAR's, ``atc_core.engine``); None where no controller broadcasts one. ``data``: the feed (the tests'); its time
    the text's own ("... 1350Z ..."), else now's (``now_zulu``: the tests')."""
    if network not in FEEDS:
        return None
    found = atis_texts(network, data if data is not None else feed(network), icao)
    out = []
    for a in found:
        text = " ".join(a["text"].split())
        letter = a["code"]
        if not letter:
            m = re.search(r"\b(?:INFO(?:RMATION)?|ATIS)\s+(?:[A-Z]{4}\s+)?([A-Z])\b", text.upper())
            letter = m.group(1) if m else ""
        if not letter:
            continue  # a text with no letter: nothing ATC can give as current
        stamp = re.search(r"\b([01]\d|2[0-3])([0-5]\d)Z\b", text.upper())
        zulu = stamp.group(1) + stamp.group(2) if stamp else now_zulu or time.strftime("%H%M", time.gmtime())
        # (Its letter and time first, as ATIS.guru's: whatever the controller typed, ATC's reader finds them.)
        out.append(AtisReport(t=0.0, icao=icao.upper(), letter=letter, zulu=zulu, kind=a["kind"],
                              text=f"ATIS {letter} {zulu}Z. {text}", source=network))
    return out or None


class NetworkAtisStore:
    """The network's ATIS at the flight's airports, from the feed each minute, before the airport's real one
    (``fallback``: ``metar_data.AtisStore``'s ``get``) where a controller broadcasts one. ``network`` "": none (Only
    LocalTC): the fallback's alone. Changed in flight with ``set_network``."""

    REFRESH_S = 60.0

    def __init__(self, network: str, fallback: Callable[..., Any] | None = None, *, background: bool = True,
                 fetcher: Callable[[str, str], Any] | None = None) -> None:
        self.network = network
        self.fallback = fallback
        self.background = background
        self.fetcher = fetcher or (lambda icao, net: network_atis(icao, net))
        self._held: dict[str, tuple[float, list[AtisReport] | None]] = {}
        self._fetching: set[str] = set()
        self._lock = threading.Lock()

    def set_network(self, network: str) -> None:
        with self._lock:
            if network != self.network:
                self.network = network
                self._held.clear()

    def get(self, icao: str, max_age_s: float | None = None):
        icao = (icao or "").upper()
        mine = self._network_get(icao) if self.network and icao.isalnum() else None
        if mine:
            return mine
        return self.fallback(icao, max_age_s=max_age_s) if self.fallback is not None else None

    def _network_get(self, icao: str) -> list[AtisReport] | None:
        now = time.monotonic()
        with self._lock:
            held = self._held.get(icao)
            due = (held is None or now - held[0] >= self.REFRESH_S) and icao not in self._fetching
            if due:
                self._fetching.add(icao)
            network = self.network
        if due:
            if self.background:
                threading.Thread(target=self._load, args=(icao, network), name=f"atis-{network}-{icao}", daemon=True).start()
            else:
                self._load(icao, network)
        with self._lock:
            held = self._held.get(icao)
            return held[1] if held else None

    def _load(self, icao: str, network: str) -> None:
        try:
            found = self.fetcher(icao, network)
        except Exception as exc:  # noqa: BLE001 - the feed down: the airport's real ATIS meanwhile
            log.info("%s ATIS for %s not fetched: %s", network, icao, exc)
            found = None
        with self._lock:
            self._fetching.discard(icao)
            if network == self.network:
                self._held[icao] = (time.monotonic(), found)
        if found:
            log.info("%s ATIS for %s: %s", network.upper(), icao, " / ".join(f"{a.kind} {a.letter}" for a in found))


# --- the radar sectors (the VATGlasses data project) ---------------------------------------------------------------------

SECTORS_URL = "https://codeload.github.com/vatglasses-project/vatglasses-data/zip/refs/heads/main"
SECTORS_CREDIT = "Sectors: VATGlasses data project (github.com/vatglasses-project/vatglasses-data), CC BY-NC-SA 4.0"
SECTORS_MAX_AGE_S = 7 * 24 * 3600.0  # fetched again once a week
_sectors_loading = threading.Lock()
_sectors_started = False


def _sectors_path():
    from localtc.config import data_dir

    return data_dir() / "online" / "vatglasses-data.zip"


def read_sectors(path) -> "Any":
    """The data project's zip as a sector map (``atc_core.online_sectors``): its data/*.json, as they are."""
    import io
    import json
    import zipfile

    from localtc.atc_core.online_sectors import parse

    files = {}
    with zipfile.ZipFile(io.BytesIO(path.read_bytes()) if hasattr(path, "read_bytes") else path) as z:
        for name in z.namelist():
            if "/data/" in name and name.endswith(".json"):
                try:
                    files[name.split("/data/", 1)[1]] = json.loads(z.read(name))
                except ValueError:
                    continue
    return parse(files)


def load_sectors(*, downloader: Callable[[str], bytes] | None = None, now: Callable[[], float] = time.time) -> bool:
    """VATSIM's sectors for the ATC: the cached zip, downloaded again when it's a week old (or missing); a failed
    download keeps the old one. Never bundled with LocalTC: fetched from the project on this PC. True when loaded."""
    from localtc.atc_core import online as online_atc

    path = _sectors_path()
    fresh = path.exists() and now() - path.stat().st_mtime < SECTORS_MAX_AGE_S
    if not fresh:
        try:
            body = (downloader or _download)(SECTORS_URL)
            if body[:2] == b"PK":  # a zip
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".part")
                tmp.write_bytes(body)
                tmp.replace(path)
        except Exception as exc:  # noqa: BLE001 - offline, GitHub down: the old copy, or the FIR outlines
            log.info("VATSIM sectors: couldn't download them (%s)%s", exc, "; using the copy from before" if path.exists() else "")
    if not path.exists():
        return False
    try:
        sectors = read_sectors(path)
    except Exception as exc:  # noqa: BLE001 - a broken file: the FIR outlines as before
        log.warning("VATSIM sectors unreadable (%s): the FIR outlines are used", exc)
        return False
    online_atc.set_sectors(sectors)
    log.info("VATSIM sectors: %d airspaces loaded. %s", len(sectors), SECTORS_CREDIT)
    return True


def _download(url: str) -> bytes:
    import urllib.request

    from localtc.ops.fetch import USER_AGENT

    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def start_sectors(network: str = "") -> None:
    """The sectors loaded in the background, once a session: who works what on VATSIM, and the centres' frequencies
    with any network or none."""
    global _sectors_started
    with _sectors_loading:
        if _sectors_started:
            return
        _sectors_started = True
    threading.Thread(target=load_sectors, name="vatsim-sectors", daemon=True).start()
