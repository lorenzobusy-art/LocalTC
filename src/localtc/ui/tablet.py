"""The tablet server (EFB > Tablet): this app and other web pages of the PC on a tablet or phone on the local network,
in one full-screen page with a bar to go from one to the next.

Off until turned on. Kept in ``tablet.json`` in LocalTC's data folder:

    {"on": true, "pages": [{"name": "Fenix", "address": "http://127.0.0.1:8083", "port": 9083, "icon": "✈️"}],
     "extra": [{"port": 9089, "address": "http://127.0.0.1:8089"}],
     "profiles": [{"name": "A350", "pages": [...], "extra": [...]}]}

A profile is the links (and ``extra``) kept under a name, an aircraft's: loading it puts them back.

The page with the bar is on port ``DOCK_PORT``. An ``http`` address is passed on from a port of its own on the network
(an app that listens on this PC only, or that wouldn't be shown inside another page); an ``https`` one is opened as it
is. "localtc", this app, is always the last page. ``extra``: ports an app's page calls besides its own (no page of
theirs), written by hand. An icon is an emoji, or a picture's name in the ``tablet_icons`` folder.

This app is served to the tablet by a server of its own, which won't change these settings: what's on the network is
decided on the PC.
"""

import asyncio
import json
import logging
import re
import socket
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from localtc.ui.server import STATIC, AppServer, HttpError

log = logging.getLogger(__name__)

CONFIG = "tablet.json"
ICONS = "tablet_icons"
PAGE = Path(__file__).parent / "tablet" / "dock.html"
DOCK_PORT = 9000
APP_PORT = 9086  # "localtc"'s own port on the network
FIRST_PORT = 9087  # a link added without one gets the first free from here
MAX_PAGES = 12
MAX_PROFILES = 30
LOOPBACK = ("127.0.0.1", "localhost", "::1")
HEAD_MAX = 65536
PICTURES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
            ".webp": "image/webp", ".ico": "image/x-icon", ".gif": "image/gif"}
# Response headers that keep a page from being shown inside the bar's
BLOCKING = ("x-frame-options", "cross-origin-opener-policy", "cross-origin-embedder-policy", "cross-origin-resource-policy")
CSP = ("content-security-policy", "content-security-policy-report-only")


def load(folder: Path) -> dict:
    """``tablet.json``; missing or unreadable: off, no links."""
    empty = {"on": False, "pages": [], "extra": [], "profiles": []}
    try:
        data = json.loads((folder / CONFIG).read_text(encoding="utf-8-sig"))
        return {"on": bool(data.get("on")), **_links(data),
                "profiles": [{"name": str(p["name"]), **_links(p)} for p in data.get("profiles") or []]}
    except FileNotFoundError:
        return empty
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        log.warning("The tablet server's %s couldn't be read: %s", CONFIG, exc)
        return empty


def save(folder: Path, settings: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (CONFIG + ".tmp")
    tmp.write_text(json.dumps(settings, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(folder / CONFIG)


def _page(p: dict) -> dict:
    return {"name": str(p.get("name") or ""), "address": str(p.get("address") or ""), "port": int(p.get("port") or 0),
            "icon": str(p.get("icon") or "")}


def _links(data: dict) -> dict:
    return {"pages": [_page(p) for p in data.get("pages") or []],
            "extra": [{"port": int(e["port"]), "address": str(e["address"])} for e in data.get("extra") or []]}


def _profile(profiles: list[dict], name: str) -> dict | None:
    return next((p for p in profiles if p["name"].casefold() == name.casefold()), None)


def pages_from(given: list, extra: list) -> list[dict]:
    """The links as the Tablet page sends them, checked: an address without "http://" given one, each passed-on link
    a port of its own (the first free where none's given)."""
    if not isinstance(given, list) or len(given) > MAX_PAGES:
        raise HttpError(400, f"At most {MAX_PAGES} links")
    pages = []
    for p in given:
        if not isinstance(p, dict):
            raise HttpError(400, "A link has a name and an address")
        name, address = str(p.get("name") or "").strip()[:24], str(p.get("address") or "").strip()
        if not name or not address:
            raise HttpError(400, "A link has a name and an address")
        if "://" not in address:
            address = "http://" + address
        try:
            url = urllib.parse.urlsplit(address)
            _ = url.port
            port = int(p.get("port") or 0)
        except ValueError:
            raise HttpError(400, f"{name}: the address or the port isn't valid") from None
        if url.scheme not in ("http", "https") or not url.hostname or re.search(r"\s", address):
            raise HttpError(400, f"{name}: the address or the port isn't valid")
        if port and not 1024 <= port <= 65535:
            raise HttpError(400, f"{name}: the port is a number from 1024 to 65535")
        pages.append({"name": name, "address": address, "port": port if url.scheme == "http" else 0,
                      "icon": str(p.get("icon") or "").strip()[:64]})
    taken = {DOCK_PORT, APP_PORT, *(e["port"] for e in extra)}
    for p in pages:
        if p["port"]:
            if p["port"] in taken:
                raise HttpError(400, f"{p['name']}: port {p['port']} is another link's")
            taken.add(p["port"])
    for p in pages:
        if not p["port"] and p["address"].startswith("http://"):
            p["port"] = next(n for n in range(FIRST_PORT, 65536) if n not in taken)
            taken.add(p["port"])
    return pages


def lan_address() -> str:
    """This PC's address on the local network (no packet is sent to find it)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


class AppForTablet(AppServer):
    def refuses(self, method: str, path: str, headers: dict[str, str]) -> bool:
        return method != "GET" and path == "/api/tablet"


class Passer:
    """A port on the network passed on to ``address``: HTTP and WebSockets, with the request looking as it would
    have made on the PC, and the answer free to be shown inside the bar's page."""

    def __init__(self, port: int, address: str, ports: dict[int, int] | None = None) -> None:
        url = urllib.parse.urlsplit(address)
        self.port, self.host, self.target = port, url.hostname or "127.0.0.1", url.port or 80
        self.ports = ports or {}  # the PC's ports -> the network's (FlightBagPro lists its own)
        self._server: asyncio.base_events.Server | None = None
        self._open: set[asyncio.Task] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "0.0.0.0", self.port, limit=HEAD_MAX)

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for task in list(self._open):
            task.cancel()
        if self._open:
            await asyncio.wait(self._open, timeout=2)
        self._server = None

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._open.add(task)
        upstream = None
        try:
            line, headers = await _head(reader)
            method, _, rest = line.partition(" ")
            path = rest.partition(" ")[0]
            asked = next((v for k, v in headers if k.lower() == "host"), "").rsplit(":", 1)[0]
            host = f"{(asked or self.host) if self.host in LOOPBACK else self.host}:{self.target}"
            upgrade = any(k.lower() == "upgrade" for k, _ in headers)
            listing = path.startswith("/__fbp/ports") and bool(self.ports)
            if listing:  # to be rewritten: asked the old way, so it isn't sent in pieces
                line = f"{method} {path} HTTP/1.0"
            sent = []
            for name, value in headers:
                low = name.lower()
                if low == "host":
                    value = host
                elif low == "origin":
                    value = f"http://{host}"
                elif low == "referer":
                    value = f"http://{host}/"
                elif (low in ("connection", "keep-alive") and not upgrade) or (low == "accept-encoding" and listing):
                    continue
                sent.append((name, value))
            if not upgrade:
                sent.append(("Connection", "close"))
            try:
                up_reader, upstream = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.target, limit=HEAD_MAX), timeout=3)
            except (OSError, TimeoutError):
                writer.write(_waiting())
                await writer.drain()
                return
            upstream.write(_join(line, sent))
            to_app = asyncio.ensure_future(_copy(reader, upstream))
            back = asyncio.ensure_future(self._answer(up_reader, writer, method, upgrade, listing))
            try:
                done, _ = await asyncio.wait({to_app, back}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                to_app.cancel()
                back.cancel()
                await asyncio.gather(to_app, back, return_exceptions=True)
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError,
                asyncio.CancelledError):
            pass
        except Exception:  # noqa: BLE001 - one request lost, the server stays
            log.warning("The tablet server: a request on port %d failed", self.port, exc_info=True)
        finally:
            self._open.discard(task)
            writer.close()
            if upstream is not None:
                upstream.close()

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, method: str, upgrade: bool,
                      listing: bool) -> None:
        line, headers = await _head(reader)
        upgraded = upgrade and line.split(" ")[1:2] == ["101"]
        sent, length = [], None
        for name, value in headers:
            low = name.lower()
            if low in BLOCKING or (low in ("connection", "keep-alive") and not upgraded):
                continue
            if low in CSP:
                value = "; ".join(d.strip() for d in value.split(";")
                                  if d.strip() and not d.strip().lower().startswith("frame-ancestors"))
                if not value:
                    continue
            if low == "content-length":
                length = int(value)
            sent.append((name, value))
        if not upgraded:
            sent.append(("Connection", "close"))
        if method == "HEAD" or line.split(" ")[1:2] in (["204"], ["304"]):
            length = 0
        if listing and length != 0:
            body = await (reader.read() if length is None else reader.readexactly(length))
            try:
                data = json.loads(body)
                data = {k: self.ports.get(v, v) if isinstance(v, int) else v for k, v in data.items()}
                body = json.dumps(data).encode()
            except (ValueError, AttributeError):
                pass
            sent = [(k, v) for k, v in sent if k.lower() != "content-length"] + [("Content-Length", str(len(body)))]
            writer.write(_join(line, sent) + body)
        else:
            writer.write(_join(line, sent))
            await _copy(reader, writer, None if upgraded else length)
        await writer.drain()


async def _head(reader: asyncio.StreamReader) -> tuple[str, list[tuple[str, str]]]:
    lines = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
    return lines[0], [(k.strip(), v.strip()) for k, _, v in (h.partition(":") for h in lines[1:] if h)]


def _join(line: str, headers: list[tuple[str, str]]) -> bytes:
    return "".join([line, "\r\n", *(f"{k}: {v}\r\n" for k, v in headers), "\r\n"]).encode("latin-1")


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, length: int | None = None) -> None:
    """``length`` bytes, or everything until the other side closes."""
    left = length
    while left is None or left > 0:
        data = await reader.read(65536 if left is None else min(65536, left))
        if not data:
            return
        writer.write(data)
        await writer.drain()
        if left is not None:
            left -= len(data)


def _answer(status: str, content_type: str, body: bytes) -> bytes:
    return (f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n").encode() + body


def _waiting() -> bytes:
    """The app behind a link isn't open: the page tries again by itself."""
    return _answer("502 Bad Gateway", "text/html; charset=utf-8",
                   b'<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="5">'
                   b'<body style="background:#10151c;color:#8a96a6;font:16px system-ui;padding:30px">'
                   b"Waiting for the app on the PC...")


class Tablet:
    def __init__(self, controller: Any, folder: Path, dock_port: int = DOCK_PORT, app_port: int = APP_PORT) -> None:
        self.controller = controller
        self.folder = folder
        self.dock_port, self.app_port = dock_port, app_port
        self.settings = load(folder)
        self.app: AppForTablet | None = None
        self._dock: asyncio.base_events.Server | None = None
        self._passers: list[Passer] = []
        self.failed: dict[int, str] = {}  # port: why it isn't listening
        self._version = 0
        self._changing = asyncio.Lock()
        self.started = False  # the app is serving: the server may run

    def routes(self) -> dict:
        return {("GET", "tablet"): self.api_state, ("POST", "tablet"): self.api_save}

    async def start(self) -> None:
        self.started = True
        async with self._changing:
            await self._listen()

    async def close(self) -> None:
        self.started = False
        async with self._changing:
            await self._stop()
        if self.app is not None:
            self.app._server.close()  # (not waited for: an open page's event stream ends with the app)
            self.app = None

    async def _listen(self) -> None:
        self.failed = {}
        self._version += 1
        if not self.settings["on"]:
            return
        if self.app is None:
            c = self.controller
            self.app = AppForTablet(c.routes(), c.stream, c.on_connect)
            await self.app.start()
        pages, extra = self.settings["pages"], self.settings["extra"]
        ports = {urllib.parse.urlsplit(p["address"]).port or 80: p["port"] for p in [*pages, *extra] if p["port"]}
        passers = [Passer(self.app_port, self.app.url)]
        passers += [Passer(p["port"], p["address"], ports) for p in [*pages, *extra] if p["port"]]
        for passer in passers:
            try:
                await passer.start()
                self._passers.append(passer)
            except OSError as exc:
                self.failed[passer.port] = str(exc)
                log.warning("The tablet server has no port %d: %s", passer.port, exc)
        try:
            self._dock = await asyncio.start_server(self._serve_dock, "0.0.0.0", self.dock_port)
            log.info("The tablet server at http://%s:%d/", lan_address(), self.dock_port)
        except OSError as exc:
            self.failed[self.dock_port] = str(exc)
            log.warning("The tablet server has no port %d: %s", self.dock_port, exc)

    async def _stop(self) -> None:
        if self._dock is not None:
            self._dock.close()
            self._dock = None
        for passer in self._passers:
            await passer.close()
        self._passers = []

    def _shown(self) -> list[dict]:
        """The bar's pages: the pilot's links, then "localtc"."""
        out = [{"name": p["name"], "port": p["port"], "url": "" if p["port"] else p["address"],
                "path": urllib.parse.urlsplit(p["address"]).path or "/", "emoji": p["icon"], "img": f"icon/{i}"}
               for i, p in enumerate(self.settings["pages"])]
        out.append({"name": "localtc", "port": self.app_port, "url": "", "path": "/", "emoji": "", "img": "icon/localtc"})
        return out

    async def _serve_dock(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line, _ = await asyncio.wait_for(_head(reader), timeout=10)
            path = (line.split(" ") + ["", ""])[1].partition("?")[0]
            if path == "/":
                out = _answer("200 OK", "text/html; charset=utf-8", PAGE.read_bytes())
            elif path == "/pages.json":
                out = _answer("200 OK", "application/json", json.dumps(self._shown()).encode())
            elif path == "/__version":
                out = _answer("200 OK", "text/plain", str(self._version).encode())
            elif path.startswith("/icon/") and (found := await asyncio.to_thread(self._icon, path[6:])):
                out = _answer("200 OK", found[0], found[1])
            else:
                out = _answer("404 Not Found", "text/plain", b"not found")
            writer.write(out)
            await writer.drain()
        except (ConnectionError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            pass
        finally:
            writer.close()

    def _icon(self, which: str) -> tuple[str, bytes] | None:
        """A page's picture: LocalTC's, the named one, else the site's own favicon."""
        if which == "localtc":
            return "image/svg+xml", (STATIC / "logo.svg").read_bytes()
        if not which.isdigit() or int(which) >= len(self.settings["pages"]):
            return None
        page = self.settings["pages"][int(which)]
        if (kind := PICTURES.get(Path(page["icon"]).suffix.lower())) is not None:
            file = self.folder / ICONS / Path(page["icon"]).name
            return (kind, file.read_bytes()) if file.is_file() else None
        if page["icon"]:
            return None  # an emoji
        try:
            with urllib.request.urlopen(urllib.parse.urljoin(page["address"], "/favicon.ico"), timeout=3) as r:
                data = r.read(200_000)
                return (r.headers.get_content_type(), data) if len(data) > 100 else None
        except (OSError, ValueError):
            return None

    async def state(self) -> dict:
        async def answering(address: str) -> bool:
            url = urllib.parse.urlsplit(address)
            try:
                _, writer = await asyncio.wait_for(asyncio.open_connection(url.hostname, url.port or 80), timeout=0.5)
            except (OSError, TimeoutError):
                return False
            writer.close()
            return True

        pages = self.settings["pages"]
        profiles = self.settings["profiles"]
        here = {k: self.settings[k] for k in ("pages", "extra")}
        current = next((p["name"] for p in profiles if {k: p[k] for k in here} == here), "")
        up = await asyncio.gather(*(answering(p["address"]) if p["port"] else asyncio.sleep(0, None) for p in pages))
        return {"on": self.settings["on"], "running": self._dock is not None,
                "error": "; ".join(f"port {port}: {why}" for port, why in self.failed.items()),
                "url": f"http://{lan_address()}:{self.dock_port}/",
                "profiles": [p["name"] for p in profiles], "profile": current,
                "pages": [{**p, "answering": a, "busy": p["port"] in self.failed} for p, a in zip(pages, up)]}

    async def api_state(self, args: dict) -> dict:
        return await self.state()

    async def api_save(self, args: dict) -> dict:
        settings = dict(self.settings)
        if "pages" in args:
            settings["pages"] = pages_from(args["pages"], settings["extra"])
        if "on" in args:
            settings["on"] = bool(args["on"])
        profiles = list(settings["profiles"])
        if "profile_save" in args:  # the links as they are now, under a name (one there already: replaced)
            name = str(args["profile_save"] or "").strip()[:24]
            if not name:
                raise HttpError(400, "A profile has a name")
            made = {"name": name, "pages": settings["pages"], "extra": settings["extra"]}
            if (old := _profile(profiles, name)) is not None:
                profiles[profiles.index(old)] = made
            elif len(profiles) >= MAX_PROFILES:
                raise HttpError(400, f"At most {MAX_PROFILES} profiles")
            else:
                profiles.append(made)
        for key in ("profile_load", "profile_delete"):
            if key not in args:
                continue
            found = _profile(profiles, str(args[key]))
            if found is None:
                raise HttpError(404, "No such profile")
            if key == "profile_load":
                settings["pages"], settings["extra"] = found["pages"], found["extra"]
            else:
                profiles.remove(found)
        settings["profiles"] = profiles
        async with self._changing:
            try:
                await asyncio.to_thread(save, self.folder, settings)
            except OSError as exc:
                raise HttpError(500, f"Couldn't be saved: {exc}") from None
            self.settings = settings
            if self.started:
                await self._stop()
                await self._listen()
        return await self.state()
