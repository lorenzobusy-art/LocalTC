"""The online network's sectors as its controllers really split them: which position works a piece of airspace, at
which levels, and who takes it over when that position is offline (VATSIM only).

From the VATGlasses data project (https://github.com/vatglasses-project/vatglasses-data, CC BY-NC-SA 4.0), downloaded
by the app (``localtc.online.SectorsStore``), never bundled, and read here as it is. Each airspace has its pieces
(an outline between two flight levels) and an ordered list of positions: the first of them online works it. A
position is a callsign prefix, a type and a frequency ("Roma Radar", LIRR, CTR, 127.350: LIRR_TS1_CTR).

Without it a centre controller worked the whole FIR: LIRR_TS1_CTR, online alone, was taken to work Elba at FL330,
where its sector never reaches (the north-west's are NW1, NE1 and ROM's), and the flight was sent to it there.
"""

from __future__ import annotations

import math

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

SAME_MHZ = 0.004  # 121.800 and 121.805 are one frequency (8.33 kHz spacing)
NO_CEILING_FL = 999


@dataclass(frozen=True)
class Position:
    key: str  # unique across the files: "li.json/TS1"
    ident: str  # its id in its file ("TS1")
    prefixes: tuple[str, ...]  # the callsigns it's logged on with start so ("LIRR")
    kind: str  # CTR, APP, DEP, FSS, TWR ...
    mhz: float


@dataclass(frozen=True)
class Piece:
    floor_fl: int
    ceiling_fl: int
    ring: tuple[tuple[float, float], ...]  # (lat, lon)
    box: tuple[float, float, float, float]  # south, west, north, east

    def contains(self, lat: float, lon: float, fl: float) -> bool:
        south, west, north, east = self.box
        if not (self.floor_fl <= fl <= self.ceiling_fl and south <= lat <= north and west <= lon <= east):
            return False
        inside = False
        ring = self.ring
        for i in range(len(ring)):
            (y1, x1), (y2, x2) = ring[i], ring[i - 1]
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                inside = not inside
        return inside


@dataclass(frozen=True)
class Airspace:
    ident: str  # "LIRR-NW7"
    owners: tuple[str, ...]  # position keys, in order: the first online works it
    pieces: tuple[Piece, ...]


class SectorMap:
    """Every network's sector the data has, and its positions."""

    def __init__(self, positions: Mapping[str, Position], airspaces: Iterable[Airspace]) -> None:
        self.positions = dict(positions)
        self.airspaces = tuple(airspaces)
        # A degree's grid of where each airspace may be: a lookup reads a handful, not the world's eight thousand.
        self._grid: dict[tuple[int, int], list[int]] = {}
        for i, space in enumerate(self.airspaces):
            cells = set()
            for piece in space.pieces:
                south, west, north, east = piece.box
                for y in range(math.floor(south), math.floor(north) + 1):
                    for x in range(math.floor(west), math.floor(east) + 1):
                        cells.add((y, x))
            for cell in cells:
                self._grid.setdefault(cell, []).append(i)
        self._memo: dict[tuple, tuple[bool, str | None]] = {}

    def __len__(self) -> int:
        return len(self.airspaces)

    def position_of(self, callsign: str, mhz: float) -> Position | None:
        """The position an online callsign is logged on as: its prefix ("LIRR" of LIRR_TS1_CTR), its type (the last
        part) and its frequency; the one whose id is in the callsign ("TS1") when more than one fit."""
        parts = callsign.upper().split("_")
        if len(parts) < 2:
            return None
        kind = {"DEP": ("DEP", "APP"), "APP": ("APP", "DEP"), "CTR": ("CTR",), "FSS": ("FSS", "CTR")}.get(parts[-1], ())
        fits = [p for p in self.positions.values()
                if p.kind in kind and abs(p.mhz - mhz) <= SAME_MHZ and any(callsign.upper().startswith(x) for x in p.prefixes)]
        if not fits:
            return None
        middle = set(parts[1:-1])
        return next((p for p in fits if p.ident in middle), fits[0])

    def frequency_at(self, lat: float, lon: float, alt_ft: float) -> float | None:
        """The frequency of the radar sector here at this level, whoever is online: its first centre owner's (the
        vACCs take them from the real charts); None: no sector here, or none with a frequency in the data."""
        fl = alt_ft / 100.0
        for i in self._grid.get((math.floor(lat), math.floor(lon)), ()):
            space = self.airspaces[i]
            if any(piece.contains(lat, lon, fl) for piece in space.pieces):
                for key in space.owners:
                    position = self.positions.get(key)
                    if position is not None and position.kind == "CTR" and 118.0 <= position.mhz < 137.0:
                        return position.mhz
        return None

    def owner_at(self, lat: float, lon: float, alt_ft: float, online: Iterable[str]) -> tuple[bool, str | None]:
        """(whether the data has an airspace here at this level, the key of the online position working it or None).
        Where two airspaces overlap the first in the data with someone online wins."""
        fl = alt_ft / 100.0
        on = frozenset(online)
        memo_key = (round(lat, 2), round(lon, 2), int(fl), on)
        if (hit := self._memo.get(memo_key)) is not None:
            return hit
        if len(self._memo) > 20000:
            self._memo.clear()
        found = self._owner_at(lat, lon, fl, on)
        self._memo[memo_key] = found
        return found

    def _owner_at(self, lat: float, lon: float, fl: float, on: frozenset[str]) -> tuple[bool, str | None]:
        known = False
        for i in self._grid.get((math.floor(lat), math.floor(lon)), ()):
            space = self.airspaces[i]
            if any(piece.contains(lat, lon, fl) for piece in space.pieces):
                known = True
                owner = next((key for key in space.owners if key in on), None)
                if owner is not None:
                    return True, owner
        return known, None


def _degrees(text: str, width: int) -> float:
    """ "411958" (DDMMSS) or "-0130449" (DDDMMSS, negative west or south)."""
    sign = -1.0 if text.startswith("-") else 1.0
    digits = text.lstrip("+-").zfill(width)
    d, m, s = int(digits[:-4]), int(digits[-4:-2]), int(digits[-2:])
    return sign * (d + m / 60.0 + s / 3600.0)


def _folders_merged(files: Mapping[str, Any]) -> dict[str, Any]:
    """The project's folder form (the US's centres, Ireland: "zab/positions.json", "zab/airspace.json" by id without
    owners, "zab/ownership/default.json" with them) put into the one-file form; the other files as they are."""
    out = dict(files)
    for name in [n for n in files if n.endswith("/airspace.json")]:
        folder = name.rsplit("/", 1)[0]
        spaces = files[name].get("airspace") if isinstance(files[name], dict) else None
        positions = files.get(f"{folder}/positions.json")
        ownership = files.get(f"{folder}/ownership/default.json")
        if not isinstance(spaces, dict) or not isinstance(positions, dict) or not isinstance(ownership, dict):
            continue
        owners = ownership.get("airspace") or {}
        for part in [n for n in out if n.startswith(f"{folder}/")]:
            del out[part]
        out[f"{folder}.json"] = {
            "positions": positions.get("positions") or {},
            "airspace": [{**space, "owner": owners.get(ident) or ()}
                         for ident, space in spaces.items() if isinstance(space, dict)],
        }
    return out


def parse(files: Mapping[str, Any]) -> SectorMap:
    """The data project's files (name -> parsed JSON) as one map. A file that doesn't fit the format is left out."""
    positions: dict[str, Position] = {}
    by_ident: dict[str, list[str]] = {}
    raw_spaces: list[tuple[str, dict]] = []
    for name, data in sorted(_folders_merged(files).items()):
        if not isinstance(data, dict):
            continue
        for ident, p in (data.get("positions") or {}).items():
            if not isinstance(p, dict):
                continue
            try:
                mhz = float(p.get("frequency") or 0)
            except (TypeError, ValueError):
                continue
            key = f"{name}/{ident}"
            positions[key] = Position(key, str(ident).upper(), tuple(str(x).upper() for x in p.get("pre") or ()),
                                      str(p.get("type") or "").upper(), mhz)
            by_ident.setdefault(str(ident).upper(), []).append(key)
        for space in data.get("airspace") or ():
            if isinstance(space, dict):
                raw_spaces.append((name, space))
    airspaces = []
    for name, space in raw_spaces:
        owners = []
        for ident in space.get("owner") or ():
            key = f"{name}/{ident}"
            if key not in positions:  # a position of another file (a shared one): by its id
                key = next(iter(by_ident.get(str(ident).upper(), ())), "")
            if key:
                owners.append(key)
        pieces = []
        for sector in space.get("sectors") or ():
            try:
                ring = tuple((_degrees(str(la), 6), _degrees(str(lo), 7)) for la, lo in sector.get("points") or ())
            except (TypeError, ValueError):
                continue
            if len(ring) < 3:
                continue
            lats, lons = [p[0] for p in ring], [p[1] for p in ring]
            floor = sector.get("min")
            ceiling = sector.get("max")
            pieces.append(Piece(int(floor) if floor is not None else 0,
                                int(ceiling) if ceiling is not None else NO_CEILING_FL, ring,
                                (min(lats), min(lons), max(lats), max(lons))))
        if owners and pieces:
            airspaces.append(Airspace(str(space.get("id") or ""), tuple(owners), tuple(pieces)))
    return SectorMap(positions, airspaces)
