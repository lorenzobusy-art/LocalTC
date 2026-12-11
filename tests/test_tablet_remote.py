"""The tablet's remote (ui/tablet.py): off without its file, and only its own calls reachable."""

import asyncio
import json
from types import SimpleNamespace

from localtc.ui import tablet
from localtc.ui.server import EventStream


def test_off_without_its_file(tmp_path):
    assert tablet.load(tmp_path) is None
    (tmp_path / tablet.CONFIG).write_text("not json")
    assert tablet.load(tmp_path) is None
    (tmp_path / tablet.CONFIG).write_text("{}")
    assert tablet.load(tmp_path) == {"port": tablet.DEFAULT_PORT, "frametablet": ""}


class Controller:
    """What the remote asks of the app."""

    def __init__(self):
        self.stream = EventStream()
        self.calls = []
        self.live = None
        self.flight, self.own = {}, None
        self.status, self.status_detail, self.muted = "idle", "", False
        self.cfg = SimpleNamespace(copilot=SimpleNamespace(mode="off"), voice=SimpleNamespace(enabled=True),
                                   crew=SimpleNamespace(enabled=True))

    def __getattr__(self, name):
        if not name.startswith("api_"):
            raise AttributeError(name)

        async def call(args):
            self.calls.append((name, args))
            return {}

        return call


async def request(port, method, path, *, headers=(), body=b""):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    head = [f"{method} {path} HTTP/1.1", "Host: x", f"Content-Length: {len(body)}", "Connection: close", *headers]
    writer.write(("\r\n".join(head) + "\r\n\r\n").encode() + body)
    await writer.drain()
    head = (await reader.readuntil(b"\r\n\r\n")).decode()
    length = int(head.split("Content-Length: ")[1].split("\r\n")[0])
    answer = await reader.readexactly(length)
    writer.close()
    return int(head.split(" ", 2)[1]), answer


def test_only_the_remotes_calls_and_only_from_its_page():
    async def run():
        controller = Controller()
        remote = tablet.Remote(controller)
        port = await remote.start(0)
        mine = ("X-LocalTC-Remote: 1",)
        try:
            status, page = await request(port, "GET", "/")
            assert status == 200 and b"remote.js" in page
            status, body = await request(port, "GET", "/api/state")
            assert status == 200 and json.loads(body)["flying"] is False
            for path in ("/api/events", "/api/settings", "/api/cloud", "/../server.py", "/static/../controller.py"):
                assert (await request(port, "GET", path))[0] == 404, path
            # Another site's page can't send the header: nothing happens
            assert (await request(port, "POST", "/api/radio/say", body=b'{"text":"hi"}'))[0] == 404
            assert controller.calls == []
            assert (await request(port, "POST", "/api/radio/say", headers=mine, body=b'{"text":"hi"}'))[0] == 200
            assert (await request(port, "POST", "/api/settings", headers=mine, body=b"{}"))[0] == 404
            assert controller.calls == [("api_say", {"text": "hi"})]
        finally:
            await remote.close()

    asyncio.run(run())


def test_the_microphone_is_let_go_when_the_tablet_goes_quiet(monkeypatch):
    monkeypatch.setattr(tablet, "PTT_HOLD_S", 0.05)

    async def run():
        controller = Controller()
        remote = tablet.Remote(controller)
        await remote.api_ptt({"down": True})
        await remote.api_ptt({"down": True})  # still held: not pressed again
        await asyncio.sleep(0.2)
        assert [a["down"] for _, a in controller.calls] == [True, False]

    asyncio.run(run())
