"""The tablet server (ui/tablet.py, EFB > Tablet): off until turned on, the links checked, and what a tablet gets."""

import asyncio
import json
import socket
import urllib.parse

import pytest

from localtc.ui import tablet
from localtc.ui.server import AppServer, EventStream, HttpError


def test_off_with_no_links_until_set_up(tmp_path):
    empty = {"on": False, "pages": [], "extra": [], "profiles": []}
    assert tablet.load(tmp_path) == empty
    (tmp_path / tablet.CONFIG).write_text("not json")
    assert tablet.load(tmp_path) == empty


def test_links_are_checked_and_given_ports():
    pages = tablet.pages_from([{"name": "A", "address": "localhost:8083", "port": "9083"},
                               {"name": "B", "address": "http://192.168.1.5/x", "port": ""},
                               {"name": "C", "address": "https://example.com/", "port": 9100}], [])
    assert [p["port"] for p in pages] == [9083, tablet.FIRST_PORT, 0]  # https: opened as it is
    assert pages[0]["address"] == "http://localhost:8083"
    for bad in ([{"name": "A", "address": ""}], [{"name": "A", "address": "ftp://x"}],
                [{"name": "A", "address": "a b"}], [{"name": "A", "address": "x", "port": 80}],
                [{"name": "A", "address": "x", "port": tablet.DOCK_PORT}],
                [{"name": "A", "address": "x", "port": 9100}, {"name": "B", "address": "y", "port": 9100}]):
        with pytest.raises(HttpError):
            tablet.pages_from(bad, [])


class Controller:
    def __init__(self):
        self.stream = EventStream()
        self.on_connect = None
        self.said = []

    def routes(self):
        async def say(args):
            self.said.append(args)
            return {}

        async def save(args):
            raise AssertionError("not from the tablet")

        return {("POST", "radio/say"): say, ("POST", "tablet"): save}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def request(port, method, path, body=b""):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    head = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}", f"Content-Length: {len(body)}"]
    writer.write(("\r\n".join(head) + "\r\n\r\n").encode() + body)
    await writer.drain()
    answer = await asyncio.wait_for(reader.read(), timeout=5)  # the server closes after each answer
    writer.close()
    head, _, content = answer.partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), head.decode("latin-1").lower(), content


def test_the_bar_and_the_links_passed_on(tmp_path, monkeypatch):
    monkeypatch.setattr(tablet, "lan_address", lambda: "127.0.0.1")

    async def run():
        async def other(args):
            return {"other": True}

        async def ports(reader, writer):
            line = await reader.readline()
            assert line.endswith(b"HTTP/1.0\r\n")  # HTTP/1.1 would let it answer in pieces
            await reader.readuntil(b"\r\n\r\n")
            body = json.dumps({"other": urllib.parse.urlsplit(behind.url).port, "gsxState": "running"}).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n" + body)
            writer.close()

        behind = AppServer({("GET", "who"): other}, EventStream(), static_dir=tmp_path)
        await behind.start()
        controller = Controller()
        dock, app, link = free_port(), free_port(), free_port()
        server = tablet.Tablet(controller, tmp_path, dock_port=dock, app_port=app)
        await server.start()
        try:
            assert (await server.state())["running"] is False
            state = await server.api_save({"on": True, "pages": [{"name": "Other", "address": behind.url, "port": link}]})
            assert state["running"] and not state["error"] and state["pages"][0]["answering"] is True

            status, _, page = await request(dock, "GET", "/")
            assert status == 200 and b"pages.json" in page
            pages = json.loads((await request(dock, "GET", "/pages.json"))[2])
            assert [(p["name"], p["port"]) for p in pages] == [("Other", link), ("localtc", app)]
            assert b"<svg" in (await request(dock, "GET", "/icon/localtc"))[2]
            for path in ("/settings.toml", "/icon/9", "/icon/../x"):
                assert (await request(dock, "GET", path))[0] == 404, path

            assert json.loads((await request(link, "GET", "/api/who"))[2]) == {"other": True}
            assert (await request(app, "POST", "/api/radio/say", b'{"text":"hi"}'))[0] == 200
            assert controller.said == [{"text": "hi"}]
            assert (await request(app, "POST", "/api/tablet", b'{"on":false}'))[0] == 404  # decided on the PC

            # The app's list of its own ports (FlightBagPro's) names the ones on the network, sent with no length
            listing = await asyncio.start_server(ports, "127.0.0.1", 0)
            where = f"http://127.0.0.1:{listing.sockets[0].getsockname()[1]}"
            second = free_port()
            await server.api_save({"pages": [{"name": "Other", "address": behind.url, "port": link},
                                             {"name": "Bag", "address": where, "port": second}]})
            named = json.loads((await request(second, "GET", "/__fbp/ports"))[2])
            assert named == {"other": link, "gsxState": "running"}
            listing.close()

            await behind.close()
            status, _, page = await request(link, "GET", "/")
            assert status == 502 and b"refresh" in page  # not open: it tries again

            assert (await server.api_save({"on": False}))["running"] is False
            with pytest.raises(OSError):
                await asyncio.open_connection("127.0.0.1", app)
        finally:
            await server.close()
            await behind.close()
        assert tablet.load(tmp_path)["pages"][0]["name"] == "Other"

    asyncio.run(run())


def test_the_links_kept_as_a_profile_come_back(tmp_path, monkeypatch):
    monkeypatch.setattr(tablet, "lan_address", lambda: "127.0.0.1")

    async def run():
        server = tablet.Tablet(Controller(), tmp_path)
        a350 = [{"name": "EFB", "address": "https://example.com/a350"}]
        state = await server.api_save({"pages": a350, "profile_save": "A350"})
        assert (state["profiles"], state["profile"]) == (["A350"], "A350")
        state = await server.api_save({"pages": [{"name": "Bag", "address": "https://example.com/bag"}]})
        assert state["profile"] == ""  # changed: no longer that profile's
        state = await server.api_save({"profile_load": "a350"})
        assert [p["name"] for p in state["pages"]] == ["EFB"] and state["profile"] == "A350"
        assert tablet.load(tmp_path)["profiles"][0]["pages"][0]["name"] == "EFB"  # kept for the next start
        with pytest.raises(HttpError):
            await server.api_save({"profile_save": " "})
        state = await server.api_save({"profile_delete": "A350"})
        assert state["profiles"] == [] and state["pages"]  # the links stay

    asyncio.run(run())
