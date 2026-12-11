"""A remote for a tablet on the local network, through frametablet (a dock of web pages served by a Node proxy).

Off unless ``tablet.json`` is in LocalTC's data folder, and in no menu:

    {"port": 8790, "frametablet": "C:/path/to/frametablet"}

``port``: the remote's own server, on 127.0.0.1 only like the app's; frametablet's proxy is what puts it on the network.
``frametablet`` (optional): its folder; its proxy is then started with LocalTC and stopped with it.

The remote has a server of its own with only the calls its page makes: the settings, the keys, the account and the files
are out of its reach. Its POSTs need the ``X-LocalTC-Remote`` header, which another site's page can't send here.
"""

import asyncio
import json
import logging
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

from localtc.ui.server import AppServer, HttpError

log = logging.getLogger(__name__)

CONFIG = "tablet.json"
PAGE = Path(__file__).parent / "tablet"
DEFAULT_PORT = 8790
DOCK_PORT = 9000  # frametablet's own: listening already, its proxy is left as it is
HEADER = "x-localtc-remote"
PTT_HOLD_S = 3.0  # the page says "still held" each second: silent this long (the tablet gone), the microphone is let go
FLIGHT_KEYS = ("callsign", "callsign_radio", "origin", "destination", "phase_label", "squawk", "altitude_ft", "runway",
               "approach", "tuned", "expected", "pending", "readback", "directs", "atis", "taxi", "ete")


def load(folder: Path) -> dict | None:
    """``tablet.json``'s settings; None: no remote."""
    try:
        data = json.loads((folder / CONFIG).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("The tablet remote's %s couldn't be read: %s", CONFIG, exc)
        return None
    if not isinstance(data, dict):
        return None
    return {"port": int(data.get("port") or DEFAULT_PORT), "frametablet": str(data.get("frametablet") or "")}


class RemoteServer(AppServer):
    def refuses(self, method: str, path: str, headers: dict[str, str]) -> bool:
        # (The app's event stream carries everything, the log included: the remote asks, it doesn't listen.)
        return path == "/api/events" or (method != "GET" and HEADER not in headers)


class Remote:
    def __init__(self, controller: Any) -> None:
        self.controller = controller
        self.server = RemoteServer(self.routes(), controller.stream, static_dir=PAGE)
        self.proxy: subprocess.Popen | None = None
        self._ptt: asyncio.TimerHandle | None = None

    def routes(self) -> dict:
        c = self.controller

        def only(handler):
            """The app's own call, without its answer: the whole state has more than the remote needs."""
            async def call(args: dict) -> dict:
                await handler(args)
                return {}
            return call

        async def copilot(args: dict) -> dict:
            await c.api_copilot({"on": bool(args.get("on"))})  # on or off: how it works is a setting
            return {}

        return {
            ("GET", "state"): self.api_state,
            ("GET", "panel"): c.api_panel,
            ("POST", "flight/start"): only(c.api_start),
            ("POST", "flight/stop"): only(c.api_stop),
            ("POST", "radio/say"): c.api_say,
            ("POST", "radio/crew"): c.api_crew,
            ("POST", "radio/silent_readback"): c.api_silent_readback,
            ("POST", "radio/copilot_tune"): c.api_copilot_tune,
            ("POST", "radio/tune"): c.api_tune,
            ("POST", "radio/select"): c.api_select_radio,
            ("POST", "radio/mute"): only(c.api_mute),
            ("POST", "radio/copilot"): copilot,
            ("POST", "radio/ptt"): self.api_ptt,
        }

    async def api_state(self, args: dict) -> dict:
        c = self.controller
        flight = c.flight or {}
        own = c.own or {}
        airport = flight.get("airport") or {}
        return {
            "status": c.status, "detail": c.status_detail, "flying": c.live is not None, "muted": c.muted,
            "copilot": (c.live.copilot_mode if c.live else c.cfg.copilot.mode) != "off",
            "voice": c.cfg.voice.enabled, "crew": c.cfg.crew.enabled,
            "com1": own.get("com1"), "com2": own.get("com2"), "tx": own.get("tx"),
            "flight": {k: flight.get(k) for k in FLIGHT_KEYS},
            "airport": {"icao": airport.get("icao"), "name": airport.get("name"),
                        "frequencies": airport.get("frequencies") or []},
        }

    async def api_ptt(self, args: dict) -> dict:
        """The transmit button on the tablet: the PC's microphone. Held: sent again each second."""
        if not args.get("down"):
            await self._release()
            return {}
        if self._ptt is None:
            await self.controller.api_ptt({"down": True, "intercom": bool(args.get("intercom"))})
            self._intercom = bool(args.get("intercom"))
        else:
            self._ptt.cancel()
        self._ptt = asyncio.get_running_loop().call_later(PTT_HOLD_S, lambda: asyncio.ensure_future(self._release()))
        return {}

    async def _release(self) -> None:
        if self._ptt is None:
            return
        self._ptt.cancel()
        self._ptt = None
        try:
            await self.controller.api_ptt({"down": False, "intercom": self._intercom})
        except HttpError as exc:  # the flight ended with the button down
            log.debug("Nothing to let go: %s", exc)

    async def start(self, port: int) -> int:
        return await self.server.start(port)

    def start_proxy(self, folder: str) -> None:
        """frametablet's proxy, if it isn't running already. Never fails: the app works without it."""
        script = Path(folder) / "frame-proxy.js"
        node = shutil.which("node")
        if not script.is_file() or node is None:
            log.warning("The tablet remote: no frametablet at %s, or no Node.js", folder)
            return
        if _listening(DOCK_PORT):
            log.info("The tablet remote: frametablet is running already")
            return
        try:
            self.proxy = subprocess.Popen([node, script.name], cwd=folder, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            log.info("The tablet remote: frametablet started, on port %d", DOCK_PORT)
        except OSError as exc:
            log.warning("The tablet remote: frametablet didn't start: %s", exc)

    async def close(self) -> None:
        await self._release()
        await self.server.close()
        if self.proxy is not None and self.proxy.poll() is None:
            self.proxy.terminate()
        self.proxy = None


def _listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


async def start(controller: Any, folder: Path) -> Remote | None:
    """The remote, when ``tablet.json`` asks for it; None otherwise, or when its port is taken."""
    settings = load(folder)
    if settings is None:
        return None
    remote = Remote(controller)
    try:
        port = await remote.start(settings["port"])
    except OSError as exc:
        log.warning("The tablet remote has no port %d (%s)", settings["port"], exc)
        return None
    log.info("The tablet remote at http://127.0.0.1:%d/", port)
    if settings["frametablet"]:
        await asyncio.to_thread(remote.start_proxy, settings["frametablet"])
    return remote
