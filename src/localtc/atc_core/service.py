"""Connects ``AtcEngine`` to the bus: feeds it sim and pilot events, publishes what it says and decides.

With a copilot, also carries out what the copilot decides: its words become ``Transcript``
events, its frequency changes become sim commands.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import msgspec

from localtc.airports import AirportCache
from localtc.atc_core import online as online_atc
from localtc.atc_core.engine import AtcEngine
from localtc.atc_core.facilities import channel_khz
from localtc.bus import EventBus
from localtc.sim_api import (
    CabinIncident,
    SIM_EVENT_TYPES,
    AirportData,
    AtcAlert,
    CrewSpeech,
    OnlineAtc,
    PttPressed,
    PttReleased,
    RequestAirportData,
    RequestApproaches,
    RequestDepartures,
    SendSimEvent,
    SetComFrequency,
    SimSource,
    Transcript,
    WeatherReport,
)

log = logging.getLogger(__name__)

AUTO_TUNE_AFTER_S = 4.0  # after the readback, before the frequency is changed
# The destination's real ATIS looked for this often once the flight is this close: the copilot reads it out on the
# way in, and it was the one fetched an hour before.
ATIS_NEAR_NM, ATIS_NEAR_S = 300.0, 60.0
DESCENT_FRESH_S = 120.0  # at the descent, the destination's weather no older than this
DESCENT_FETCH_WAIT_S = 6.0  # ... and looked at again this long after asking for it
WEATHER_CHECK_S = 30.0  # the airports' METARs looked at this often (session time); fetched in the background
ONLINE_CHECK_S = 20.0  # the online network's controllers looked at this often (session time; the store fetches each minute) ...
ONLINE_FIRST_S = 5.0  # ... and this often until its first list is in


class AtcService:
    def __init__(
        self,
        engine: AtcEngine,
        bus: EventBus,
        source: SimSource | None = None,
        cache: AirportCache | None = None,
        *,
        copilot: Any = None,  # localtc.copilot.Copilot; the ATC core doesn't import it
    ) -> None:
        self.engine = engine
        self.bus = bus
        self.source = source
        self.cache = cache
        self.copilot = copilot
        self.tune_prefs = lambda: (False, "swap")  # the ATC tab's button and Active / Standby (set by the app)
        self._tune_wanted: tuple[float, float] | None = None  # (MHz, since when) not yet set by the button
        self._tune_done: float | None = None
        self._refreshed: set[str] = set()  # airports asked of the sim again this session (the cache may be old scenery)
        self.deck = None  # the flight deck the copilot shares with the intercom copilot (set by the app)
        # The flight's airports' real weather reports (the app's ``MetarStore.get``), or None: none.
        self.weather_source: Callable[[str], WeatherReport | None] | None = None
        self._weather_t = -WEATHER_CHECK_S
        self._descent_fetched: float | None = None  # the descent the destination's weather was fetched fresh for
        self._weather_sent: dict[str, str] = {}  # icao: the METAR last published for it
        self._atis_from: dict[str, set[str]] = {}  # icao: where the ATIS last published for it was from
        self.atis_source: Callable[[str], list | None] | None = None  # the real ATIS (the app's ``AtisStore.get``)
        self.pirep_source: Callable[[str], Any] | None = None  # pilot reports around an airport (``PirepStore.get``)
        self.notam_source: Callable[[str], Any] | None = None  # the OFP's NOTAMs' closures (``notamo.Notamo.get``)
        # The online network's controllers (``localtc.online.OnlineStore.get``: (list or None, error)), or None: no network.
        self.online_source: Callable[[], tuple] | None = None
        self.online_network = engine.cfg.online_network  # the network its lists are for (changed in flight: set_online)
        self._online_t = -ONLINE_CHECK_S
        self._online_sent: tuple | None = None
        # Subscribe now, not in run(): a fast source could publish everything before run() starts.
        # Only inputs: the engine's own outputs (AtcTransmission, PhaseChanged, ...) are not fed back in.
        self._inputs = bus.subscribe(*SIM_EVENT_TYPES, Transcript, PttPressed, PttReleased, CabinIncident)

    async def run(self) -> None:
        async for event in self._inputs:
            try:
                if isinstance(event, Transcript):
                    # Understanding a transmission can mean a language model call: keep the loop responsive.
                    outputs = await asyncio.to_thread(self.engine.handle, event)
                else:
                    outputs = self.engine.handle(event)
            except Exception:
                log.exception("ATC engine failed on %s", type(event).__name__)
                continue
            for output in outputs:
                self.bus.publish(output)
            if self.engine.deferred is not None:
                # The model missed the call: now it gets its time, with the app showing the controller thinking.
                try:
                    later = await asyncio.to_thread(self.engine.resolve_deferred)
                except Exception:
                    log.exception("ATC engine failed answering after the model's second look")
                    later = []
                outputs = [*outputs, *later]
                for output in later:
                    self.bus.publish(output)
            if self.copilot is not None:
                try:
                    await self._copilot(event, outputs)
                except Exception:  # the copilot failing never stops ATC
                    log.exception("Copilot failed on %s", type(event).__name__)
            try:
                await self._auto_tune(event.t)
            except Exception:
                log.exception("Setting the next frequency failed")
            await self._fetch_airports(event.t)
            self._fetch_weather(event.t)
            self._fetch_online(event.t)

    async def _set_frequency(self, hz: int, standby: bool) -> None:
        """On the radio the pilot transmits on: in standby for them to flip, or active with the old one to standby."""
        own = self.engine.state.aircraft
        radio = own.tx_radio if own is not None else 1
        stby = "COM2_STBY_RADIO_SET_HZ" if radio == 2 else "COM_STBY_RADIO_SET_HZ"
        if standby:
            await self.source.send(SendSimEvent(name=stby, value=hz))
            return
        old = own.tx_mhz if own is not None else None
        if old and channel_khz(old) * 1000 != hz:
            await self.source.send(SendSimEvent(name=stby, value=channel_khz(old) * 1000))
        await self.source.send(SetComFrequency(hz=hz, radio=radio))

    async def _auto_tune(self, t: float) -> None:
        """With the button on, each new frequency the flight is given goes on the radio, once it's been read back."""
        on, mode = self.tune_prefs()
        if not on or self.source is None or (self.copilot is not None and self.copilot.mode == "full"):
            self._tune_wanted = self._tune_done = None
            return
        found = self.engine.next_frequency()
        if found is None or found[0] == self._tune_done or self.engine.state.pending is not None:
            self._tune_wanted = None
            return
        if self._tune_wanted is None or self._tune_wanted[0] != found[0]:
            self._tune_wanted = (found[0], t)
        if t - self._tune_wanted[1] < AUTO_TUNE_AFTER_S:
            return
        self._tune_wanted, self._tune_done = None, found[0]  # once: the pilot flipping back isn't fought
        await self._set_frequency(channel_khz(found[0]) * 1000, mode == "standby")

    async def _copilot(self, event, outputs) -> None:
        for observed in (event, *outputs):
            self.copilot.observe(observed)
        for action in self.copilot.due(event.t):
            if action.kind == "say":
                self.bus.publish(Transcript(t=action.t, text=action.text, source="copilot",
                                            language=getattr(self.engine, "radio_language", "")))
            elif action.kind == "tune":
                if self.source is not None:
                    # The radio the pilot transmits on: switched to COM2, the copilot set COM1 (which nobody was
                    # listening to) and told the captain at every handoff that the frequency "didn't change".
                    # (Working the whole radio it has to be on the frequency to call on it.)
                    # Active, whatever the ATC tab's Active / Standby says (that's its next-frequency button's): with
                    # the radios handed over, a frequency left in standby is one nobody changed to.
                    await self._set_frequency(action.hz, False)
            elif action.kind == "aside":
                self.bus.publish(CrewSpeech(t=action.t, text=action.text, kind="callout"))
            elif action.kind == "note":
                log.warning("Copilot: %s", action.text)
                self.bus.publish(AtcAlert(t=action.t, kind="copilot", detail=action.text))
        deck = getattr(self.copilot, "deck", None)
        if deck is not None:
            for note in deck.drain():  # the copilot's record (each published once, by whichever drains it first)
                self.bus.publish(note)

    async def _fetch_airports(self, t: float) -> None:
        while self.engine.approach_requests:
            icao = self.engine.approach_requests.pop(0)
            if self.source is not None:
                await self.source.send(RequestApproaches(icao=icao))
        while self.engine.airport_requests:
            icao = self.engine.airport_requests.pop(0)
            cached = await asyncio.to_thread(self.cache.get, icao) if self.cache else None
            if cached is not None:
                log.info("Using cached airport data for %s", icao)
                # Published on the bus so it's recorded and the engine picks it up like any airport data.
                self.bus.publish(AirportData(t=t, airport=cached))
                if self.source is not None:
                    # The cache has the layout, not the SIDs: Paris's clearance gave "radar vectors" and no SID, its
                    # departures from the sim coming half an hour later.
                    await self.source.send(RequestDepartures(icao=icao))
                if self.source is not None and icao.upper() not in self._refreshed:
                    # ... and it's the scenery as it was: asked of the sim again once a session, the new layout
                    # replacing it (Phoenix's cached 183 stands stayed when Flightbeam's, with 249, was installed).
                    self._refreshed.add(icao.upper())
                    await self.source.send(RequestAirportData(icao=icao))
            elif self.source is not None:
                await self.source.send(RequestAirportData(icao=icao))
            else:
                log.warning("No airport data for %s", icao)

    def _fetch_online(self, t: float) -> None:
        """The online network's controllers around the flight and its route, published when they change (recorded, and
        the engine works to them: ``OnlineAtc``)."""
        network = self.online_network
        if self.online_source is None or not network:
            return
        if t - self._online_t < (ONLINE_CHECK_S if self._online_sent is not None else ONLINE_FIRST_S):
            return
        self._online_t = t
        try:
            controllers, error = self.online_source()
        except Exception:  # noqa: BLE001 - the network is a nicety: never stops ATC
            log.exception("The online controllers failed")
            return
        if controllers is None:
            return
        engine = self.engine
        own = engine.state.aircraft
        points = [(own.lat, own.lon)] if own is not None else []
        for icao in (engine.state.flight.origin, engine.state.flight.destination):
            geo = engine.geometry(icao) if icao else None
            if geo is not None:
                points.append((geo.airport.lat, geo.airport.lon))
        points += [(f.lat, f.lon) for f in engine.cfg.route]
        kept = tuple(sorted(online_atc.relevant(controllers, points), key=lambda c: c.callsign)) if points else ()
        if kept != self._online_sent:
            self._online_sent = kept
            self.bus.publish(OnlineAtc(t=t, network=network, controllers=kept, error=error))

    def set_online(self, network: str, source: Callable[[], tuple] | None, t: float) -> None:
        """Another network chosen in flight ("" LocalTC only): its lists from now on, and the engine told (an
        ``OnlineAtc`` of it, recorded, with nobody in it yet: the next fetch fills it)."""
        self.online_network, self.online_source = network, source
        self._online_sent, self._online_t = None, -ONLINE_CHECK_S
        self.bus.publish(OnlineAtc(t=t, network=network, controllers=()))

    def _near(self, icao: str) -> bool:
        """Within ``ATIS_NEAR_NM`` of ``icao``, the destination, in the air."""
        own, geo = self.engine.state.aircraft, self.engine.geometry(icao)
        return icao == self.engine.state.flight.destination and own is not None and not own.on_ground             and geo is not None and geo.distance_nm(own.lat, own.lon) <= ATIS_NEAR_NM

    def _fetch_notams(self, t: float) -> None:
        """The departure's and destination's closures by their NOTAMs: published when first known and when they
        change (a new OFP)."""
        if self.notam_source is None:
            return
        flight = self.engine.state.flight
        for icao in dict.fromkeys(a for a in (flight.origin, flight.destination) if a):
            try:
                report = self.notam_source(icao)
            except Exception:  # noqa: BLE001 - never stops ATC
                log.exception("NOTAMs for %s failed", icao)
                continue
            if report is None:
                continue
            key = repr((report.notices, report.stands, report.partial))
            if self._weather_sent.get(f"{icao}/notams") != key:
                self._weather_sent[f"{icao}/notams"] = key
                self.bus.publish(msgspec.structs.replace(report, t=t))

    def _fetch_weather(self, t: float) -> None:
        """A new METAR for the departure or the destination: published (recorded, and the engine takes it in)."""
        self._fetch_notams(t)
        if self.weather_source is None and self.atis_source is None and self.pirep_source is None:
            return
        flight = self.engine.state.flight
        descent = getattr(self.engine, "descent_cleared_t", None)
        if descent is None and self.engine.state.phase == "ARRIVAL":
            descent = -1.0  # on the way down with no clearance of LocalTC's (the network's controller gave it)
        if descent is not None and descent != self._descent_fetched and flight.destination:
            # The descent's cleared (or begun): the destination's METAR and ATIS fetched fresh for the copilot's
            # weather for the arrival's numbers, whatever their age.
            self._descent_fetched = descent
            try:
                if self.weather_source is not None:
                    self.weather_source(flight.destination, max_age_s=DESCENT_FRESH_S)
                if self.atis_source is not None:
                    self.atis_source(flight.destination, max_age_s=DESCENT_FRESH_S)
            except Exception:  # noqa: BLE001 - the weather is a nicety
                log.exception("fresh weather for %s failed", flight.destination)
            self._weather_t = t - WEATHER_CHECK_S + DESCENT_FETCH_WAIT_S  # looked at again once it's in
        if t - self._weather_t < WEATHER_CHECK_S:
            return
        self._weather_t = t
        # ... and the airport whose ATIS is tuned: Claremore's was tuned on the way in, with no plan filed, and never
        # played (no METAR asked for, and none of the sim's weather seen there).
        tuned = getattr(self.engine, "_atis_tuned", None)
        # ... and the airports a diversion might go to: one in fog is no place to send anyone.
        around = getattr(self.engine, "weather_wanted", lambda: ())()
        for icao in dict.fromkeys(a for a in (flight.origin, flight.destination, tuned, *around) if a):
            try:
                report = self.weather_source(icao) if self.weather_source is not None else None
                atis = None if icao not in (flight.origin, flight.destination, tuned) \
                    else self.atis_source(icao, max_age_s=ATIS_NEAR_S) if self.atis_source is not None and self._near(icao) \
                    else self.atis_source(icao) if self.atis_source is not None else None
            except Exception:  # noqa: BLE001 - the weather is a nicety: never stops ATC
                log.exception("METAR or ATIS for %s failed", icao)
                continue
            try:
                pireps = self.pirep_source(icao) if self.pirep_source is not None \
                    and icao in (flight.origin, flight.destination) else None
            except Exception:  # noqa: BLE001 - a nicety, as the weather
                pireps = None
            if pireps is not None and self._weather_sent.get(f"{icao}/pireps") != (key := str(hash(tuple(r.raw for r in pireps.reports)))):
                self._weather_sent[f"{icao}/pireps"] = key
                self.bus.publish(msgspec.structs.replace(pireps, t=t))
            if report is not None and self._weather_sent.get(icao) != report.raw:
                self._weather_sent[icao] = report.raw
                self.bus.publish(msgspec.structs.replace(report, t=t))
            if atis and self._atis_from.get(icao) != (sources := {one.source for one in atis}):
                # From the network's ATIS to the airport's real one (or back): each sent again, as the engine keeps
                # only one of them (the real one's text unchanged since it was last sent was never sent back)
                self._atis_from[icao] = sources
                for kind in ("both", "arrival", "departure"):
                    self._weather_sent.pop(f"{icao}/{kind}", None)
            for one in atis or ():
                if self._weather_sent.get(f"{icao}/{one.kind}") != one.text:
                    self._weather_sent[f"{icao}/{one.kind}"] = one.text
                    self.bus.publish(msgspec.structs.replace(one, t=t))
