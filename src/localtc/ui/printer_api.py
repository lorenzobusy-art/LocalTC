"""The EFB's Printer page: the cockpit printer's routes, and the live check in flight (``printer.monitor``).

Pro (``printer.license``, as the SimBrief OFP Print app): free, 3 uses each of the OFP printed, the network check and
the ATIS/METAR lookup, counted by the license server for this PC; unlocked (one PayPal payment), those without a limit,
the live check in flight and the arrival's weather printed at the descent.

The OFP is SimBrief's whole one (``flightplan.fetch_simbrief_data``), kept in ``simbrief_ofp.json`` when its plan is
saved as the flight's (New Flight: the one import, never another here). The live check starts with the flight (or the
first network check) and stops at its end. The network is the ATC tab's (VATSIM or IVAO hybrid; Only LocalTC, or the integration off:
none, and the METARs alone). The page's state goes out as "printer" messages.
"""

import asyncio
import logging
import time
from datetime import datetime

from localtc.printer import license as lic
from localtc.printer import network as net
from localtc.printer import notams as notams_mod
from localtc.printer import ofp as ofp_mod
from localtc.printer.escpos import FEED_NORMAL, FEED_RECESSED, ReceiptBuilder
from localtc.printer.monitor import MIN_INTERVAL_MIN, Monitor, Windows, worth_printing
from localtc.ui.server import HttpError

log = logging.getLogger(__name__)

LOG_KEEP = 30
PRO_WANTED = 402  # a free use refused: the page shows how to unlock Pro
DESCENT_PRINT_WAIT_S = 8.0  # the arrival's weather printed this long after the descent (fetched fresh meanwhile)
DESCENT_IDS = ("center.descend", "center.checkin_descend", "common.descend_now")  # the descent given (as the copilot's)


class PrinterRoutes:
    def __init__(self, controller) -> None:
        from localtc.flightplan import load_ofp

        self.c = controller
        self.ofp: dict | None = load_ofp()
        self.coverage: list[dict] | None = None  # the last check's controllers on the route
        self.weather: list[dict] = []  # ... and the departure's and arrival's ATIS or METAR
        self.checked_at: float | None = None
        self.checked_network = ""
        self.search: dict | None = None  # {icao, entry (atis_or_metar's), at}
        self.monitor: Monitor | None = None
        self.monitor_network = ""
        self.next_check: float | None = None  # Unix time; None while checking (or no monitor)
        self._task: asyncio.Task | None = None
        self.log: list[str] = []
        self.message = ""
        self.machine_id = lic.machine_id()
        self.licensed = self._signature_ok(self.c.cfg.printer.license_signature) or \
            self._signature_ok(lic.original_app_signature())  # bought for the SimBrief OFP Print app: Pro here too
        self.pro_note = ""  # the last unlock check's answer, for the page
        self._ofp_used = ""  # the OFP whose free use was taken (printed again: no second use)
        self._descent_printed = False
        self._airborne = False  # taken off (the live check's departure weather)

    def routes(self) -> dict:
        get, post = "GET", "POST"
        return {
            (get, "printer"): self.api_state,
            (get, "printer/printers"): self.api_printers,
            (post, "printer/print"): self.api_print_ofp,
            (post, "printer/check"): self.api_check,
            (post, "printer/print_network"): self.api_print_network,
            (post, "printer/search"): self.api_search,
            (post, "printer/print_search"): self.api_print_search,
            (post, "printer/test"): self.api_test,
            (post, "printer/monitor"): self.api_monitor,
            (post, "printer/pro/check"): self.api_pro_check,
            (post, "printer/pro/key"): self.api_pro_key,
        }

    # --- settings and state -----------------------------------------------------------------------------------

    @property
    def cfg(self):
        return self.c.cfg.printer

    @property
    def language(self) -> str:
        return self.c.cfg.ui.language or "en"

    def network(self) -> str:
        """The ATC tab's network ("vatsim", "ivao"), or "": none (METARs only)."""
        from localtc.config import flown_network

        return flown_network(self.c.cfg)

    def _feed(self) -> int:
        return FEED_RECESSED if self.cfg.recessed else FEED_NORMAL

    def _layout(self) -> dict:
        return {"width": self.cfg.width, "font_size": self.cfg.font_size, "language": self.language,
                "feed_lines": self._feed()}

    def _note(self, text: str) -> None:
        log.info("Printer: %s", text)
        self.log.append(f"{datetime.now().strftime('%H:%M:%S')} {text}")
        del self.log[:-LOG_KEEP]

    def state(self) -> dict:
        preview = ""
        if self.ofp is not None:
            preview = ofp_mod.compose(self.ofp, self.cfg.sections, local_time=self.cfg.local_time,
                                      **{k: v for k, v in self._layout().items() if k != "feed_lines"}).plain_text()
        return {
            "network": self.network(), "ofp": ofp_mod.summary(self.ofp) if self.ofp is not None else None,
            "preview": preview, "coverage": self.coverage, "weather": self.weather, "checked_at": self.checked_at,
            "checked_network": self.checked_network, "search": self.search,
            "monitor": {"active": self.monitor is not None, "next": self.next_check,
                        "network": self.monitor_network} if self.monitor is not None else None,
            "log": self.log[-12:], "message": self.message, "sections": list(ofp_mod.SECTIONS),
            "plan_matches": self.matches_plan(),
            "pro": {"licensed": self.licensed, "machine_id": self.machine_id, "price": lic.PRICE_EUR,
                    "pay_url": lic.payment_url(), "free_uses": lic.FREE_USES, "note": self.pro_note},
        }

    def push(self) -> None:
        try:
            self.c.publish("printer", self.state())
        except Exception:  # noqa: BLE001 - the page not there: nothing lost
            log.debug("Printer push failed", exc_info=True)

    def _print(self, receipt: ReceiptBuilder | bytes, job: str, *, quiet: bool = False) -> bool:
        """To the chosen printer. ``quiet`` (the live check's): a failure noted, never raised."""
        from localtc.printer.spool import PrintError, print_raw

        data = receipt if isinstance(receipt, bytes) else bytes(receipt.raw)
        try:
            print_raw(self.cfg.printer, data, job=f"LocalTC {job}")
        except (PrintError, OSError) as exc:
            self._note(f"{job}: not printed ({exc})")
            if quiet:
                return False
            raise HttpError(400, str(exc)) from None
        self._note(f"{job}: printed on {self.cfg.printer}")
        return True

    # --- Pro ------------------------------------------------------------------------------------------------------

    def _signature_ok(self, signature: str) -> bool:
        return bool(signature) and lic.verify(self.machine_id, signature)

    async def _free_use(self, feature: str) -> None:
        """Pro, or one of the free uses of ``feature`` left (the server counts them): else an error for the page."""
        if self.licensed:
            return
        try:
            answer = await asyncio.to_thread(lic.consume, self.machine_id, feature)
        except lic.LicenseError as exc:
            raise HttpError(503, f"Couldn't check the free uses left (an internet connection is needed): {exc}") from None
        if answer.get("unlocked"):
            self.licensed = True
            return
        if not answer.get("allowed"):
            self._note(f"{feature}: the {lic.FREE_USES} free uses are used up")
            raise HttpError(PRO_WANTED, f"You've used the {lic.FREE_USES} free uses of this: unlock Pro to carry on.")
        self._note(f"{feature}: free use {answer.get('used', '?')} of {answer.get('limit', lic.FREE_USES)}")

    async def _activate(self, signature: str) -> None:
        self.licensed, self.pro_note = True, "Unlocked on this PC. Thank you!"
        self._note("Pro unlocked")
        try:
            await self.c.api_save_settings({"settings": {"printer": {"license_signature": signature}}})
        except Exception:  # noqa: BLE001 - kept for this run; the server answers again next time
            log.warning("The printer's unlock couldn't be saved", exc_info=True)

    async def api_pro_check(self, args: dict) -> dict:
        """Paid? The server's signature for this PC once PayPal's payment is confirmed (the page asks every 20 s)."""
        if not self.licensed:
            try:
                signature = await asyncio.to_thread(lic.check_unlock, self.machine_id)
            except lic.LicenseError as exc:
                self.pro_note = f"Couldn't check the unlock: {exc}"
            else:
                if signature and self._signature_ok(signature):
                    await self._activate(signature)
                else:
                    self.pro_note = "Payment not seen yet: checked again by itself for a few minutes."
        self.push()
        return self.state()

    async def api_pro_key(self, args: dict) -> dict:
        signature = str(args.get("key", "")).strip()
        if not self._signature_ok(signature):
            raise HttpError(400, "That key isn't this PC's.")
        await self._activate(signature)
        self.push()
        return self.state()

    # --- the OFP ----------------------------------------------------------------------------------------------

    async def ofp_imported(self, data: dict) -> None:
        """A new OFP (its plan saved with New Flight): kept, the live check for the old one stopped, and printed when
        auto print is on."""
        from localtc.flightplan import save_ofp

        try:
            await asyncio.to_thread(save_ofp, data)
        except OSError as exc:
            log.warning("The OFP couldn't be kept: %s", exc)
        self.ofp = data
        self.coverage, self.weather, self.checked_at = None, [], None
        self.stop_monitor("a new OFP")
        summary = ofp_mod.summary(data)
        self._note(f"OFP {summary['callsign']} {summary['origin']}-{summary['destination']} loaded")
        if self.cfg.auto_print and self.cfg.printer:
            try:
                await self._ofp_use()
            except HttpError as exc:
                self._note(f"OFP not printed: {exc}")
            else:
                await asyncio.to_thread(self._print, self._ofp_receipt(), "OFP", quiet=True)
                await self._print_notams("departure", "arrival", "alternate", quiet=True)
        self.push()

    def _ofp_id(self) -> str:
        params = ofp_mod.section(self.ofp, "params") if self.ofp is not None else None
        return str(ofp_mod.g(params, "request_id") or ofp_mod.g(params, "static_id")
                   or ofp_mod.g(params, "time_generated")) if params is not None else ""

    async def _ofp_use(self) -> None:
        """The OFP printed: one free use for each OFP (printed again, the same one)."""
        if self.licensed or (self._ofp_used and self._ofp_used == self._ofp_id()):
            return
        await self._free_use("ofp_import")
        self._ofp_used = self._ofp_id()

    def _ofp_receipt(self) -> ReceiptBuilder:
        if self.ofp is None:
            raise HttpError(409, "no OFP yet: import the plan from SimBrief with New Flight")
        return ofp_mod.compose(self.ofp, self.cfg.sections, local_time=self.cfg.local_time, **self._layout())

    async def _print_notams(self, *phases: str, quiet: bool = False) -> None:
        """With Notamo: those airports' NOTAMs in brief, a receipt of their own; nothing to say, nothing printed."""
        if not self.cfg.notamo or self.ofp is None:
            return
        receipt = notams_mod.compose(self.ofp, phases, **self._layout())
        if receipt is None:
            self._note("NOTAM: none to print")
            return
        await asyncio.to_thread(self._print, receipt, "NOTAM", quiet=quiet)

    def matches_plan(self) -> bool:
        """The OFP is the flight plan's (its id, else its airports): or there's no plan."""
        plan = getattr(self.c, "plan", None)
        if self.ofp is None or plan is None:
            return plan is None
        sid = str(ofp_mod.g(ofp_mod.section(self.ofp, "params"), "static_id")
                  or ofp_mod.g(ofp_mod.section(self.ofp, "params"), "time_generated"))
        if getattr(plan, "simbrief_id", "") and sid:
            return plan.simbrief_id == sid
        origin, dest = ofp_mod.route_codes(self.ofp)[:2]
        return (origin, dest) == ((plan.origin or "").upper(), (plan.destination or "").upper())

    def plan_changed(self) -> None:
        """A plan saved that isn't the OFP's (typed in, or another): the live check for the OFP's flight stopped."""
        if self.ofp is not None and not self.matches_plan():
            self.stop_monitor("the flight plan isn't the OFP's")
        self.push()

    def flight_started(self) -> None:
        """The flight under way with its OFP: the live check on from now, by itself, if it's on and not running yet
        (Pro). With VATSIM or IVAO chosen, what's online along the route now is printed first (print at once on)."""
        self._descent_printed = False
        self._airborne = False
        if self.licensed and self.cfg.live_updates and self.ofp is not None and self.monitor is None and self.matches_plan():
            asyncio.ensure_future(self._first_check())

    async def _first_check(self) -> None:
        try:
            await self._check(printing=bool(self.network()))
        except Exception as exc:  # noqa: BLE001 - offline: the pilot's check starts it later
            log.info("Printer: the flight's first check failed", exc_info=True)
            self._note(f"first check failed ({exc})")

    async def api_state(self, args: dict) -> dict:
        return self.state()

    async def api_printers(self, args: dict) -> dict:
        from localtc.printer.spool import PrintError, default_printer, list_printers

        try:
            printers = await asyncio.to_thread(list_printers)
            default = await asyncio.to_thread(default_printer)
        except (PrintError, OSError) as exc:
            raise HttpError(400, str(exc)) from None
        return {"printers": printers, "default": default}

    async def api_print_ofp(self, args: dict) -> dict:
        receipt = self._ofp_receipt()
        await self._ofp_use()
        await asyncio.to_thread(self._print, receipt, "OFP")
        await self._print_notams("departure", "arrival", "alternate")
        self.push()
        return self.state()

    async def api_test(self, args: dict) -> dict:
        b = ReceiptBuilder(width=self.cfg.width, font_size=self.cfg.font_size)
        b.bold_center("LocalTC")
        b.center_line("PRINTER TEST")
        b.separator()
        b.line("0123456789" * 7)
        b.line(f"{self.cfg.width} chars / {self.cfg.font_size}")
        b.finish(self._feed())
        await asyncio.to_thread(self._print, b, "test")
        self.push()
        return self.state()

    # --- the network ------------------------------------------------------------------------------------------

    def _fetch_feed(self, network: str) -> dict:
        from localtc.online import feed

        return feed(network) if network else {}

    @staticmethod
    def _metar(icao: str) -> str | None:
        from localtc.metar_data import fetch

        try:
            report = fetch(icao)
        except Exception as exc:  # noqa: BLE001 - offline or the service busy: no METAR this time
            log.info("Printer: METAR for %s not fetched: %s", icao, exc)
            return None
        return getattr(report, "raw", None) or None

    def _look(self, network: str, airports: list[tuple[str, str]]) -> tuple[list[dict], dict[str, dict]]:
        """(the controllers on the route, {icao: the ATIS or METAR}) now (blocking). The network unreachable:
        no controllers, the METARs."""
        try:
            data = self._fetch_feed(network)
        except Exception as exc:  # noqa: BLE001
            self._note(f"{network.upper()} not reachable ({exc}): METAR only")
            data = {}
        found = net.coverage(network, data, self.ofp) if network and data and self.ofp is not None else []
        weather = {}
        for icao, phase in airports:
            atis = net.atis_or_metar(network, data, icao, phase, None)
            entry = atis or net.atis_or_metar("", {}, icao, phase, self._metar(icao))
            if entry is not None:
                weather[icao] = entry
        return found, weather

    async def api_check(self, args: dict) -> dict:
        """The manual check: the controllers on the route and the departure's and arrival's ATIS or METAR. Starts the
        live check (live updates on) and prints (auto print on)."""
        if self.ofp is None:
            raise HttpError(409, "no OFP yet: import the plan from SimBrief with New Flight")
        await self._free_use("network_check")
        return await self._check(printing=True)

    async def _check(self, *, printing: bool) -> dict:
        if self.ofp is None:
            return self.state()
        network = self.network()
        origin, dest = ofp_mod.route_codes(self.ofp)[:2]
        airports = [(icao, phase) for icao, phase in ((origin, "departure"), (dest, "arrival")) if icao]
        found, weather = await asyncio.to_thread(self._look, network, airports)
        self.coverage, self.weather = found, list(weather.values())
        self.checked_at, self.checked_network = time.time(), network
        self._note(f"network checked ({network.upper() or 'none: METAR only'}): {len(found)} controllers on the route")
        if self.licensed and self.cfg.live_updates and self.monitor is None:
            self.start_monitor(found, {k: (v["source"], v["text"]) for k, v in weather.items()}, network)
        if printing and self.cfg.auto_print and self.cfg.printer:
            if self.cfg.paper_saver:  # the ATIS (or METAR) only
                if weather:
                    receipt = net.atis_update_receipt([(k, v["source"], v["text"]) for k, v in weather.items()],
                                                      datetime.now().strftime("%H:%M:%S"), **self._layout())
                    await asyncio.to_thread(self._print, receipt, "ATIS", quiet=True)
            else:
                await asyncio.to_thread(self._print, self._network_receipt(), "network", quiet=True)
        self.push()
        return self.state()

    def _network_receipt(self) -> ReceiptBuilder:
        if self.coverage is None:
            raise HttpError(409, "check the network first")
        return net.network_receipt(self.coverage, self.weather, network=self.checked_network, **self._layout())

    async def api_print_network(self, args: dict) -> dict:
        receipt = self._network_receipt()
        await asyncio.to_thread(self._print, receipt, "network")
        self.push()
        return self.state()

    async def api_search(self, args: dict) -> dict:
        """Any airport's ATIS (the ATC tab's network) or else its METAR. ``quiet``: the page's own refresh, never
        printed."""
        icao = str(args.get("icao", "")).strip().upper()
        if len(icao) != 4 or not icao.isalnum():
            raise HttpError(400, "an airport's ICAO code, four letters")
        if not args.get("quiet") or not self.search or self.search.get("icao") != icao:
            await self._free_use("metar_search")  # (the page's own refresh of the airport looked up: no new use)
        network = self.network()

        def look() -> dict | None:
            try:
                data = self._fetch_feed(network)
            except Exception:  # noqa: BLE001 - the network unreachable: the METAR
                data = {}
            return net.atis_or_metar(network, data, icao, None, None) or net.atis_or_metar("", {}, icao, None, self._metar(icao))

        entry = await asyncio.to_thread(look)
        self.search = {"icao": icao, "entry": entry, "at": time.time()}
        if entry is not None and self.cfg.auto_print and self.cfg.printer and not args.get("quiet"):
            await asyncio.to_thread(self._print, self._search_receipt(), f"{icao} {entry['source']}", quiet=True)
        self.push()
        return self.state()

    def _search_receipt(self) -> ReceiptBuilder:
        if not self.search or not self.search.get("entry"):
            raise HttpError(409, "nothing found to print")
        return net.single_receipt(self.search["entry"], datetime.now().strftime("%H:%M:%S"), **self._layout())

    async def api_print_search(self, args: dict) -> dict:
        receipt = self._search_receipt()
        await asyncio.to_thread(self._print, receipt, "ATIS/METAR")
        self.push()
        return self.state()

    # --- the arrival's weather at the descent ------------------------------------------------------------------

    def atc_said(self, instruction_id: str | None) -> None:
        """ATC's transmission: the descent given, the arrival's latest weather printed (Pro, once a flight)."""
        if instruction_id and (instruction_id.startswith(DESCENT_IDS[:2]) or instruction_id in DESCENT_IDS[2:]):
            self.descent_started()

    def airborne(self) -> None:
        """Taken off: the departure's weather is followed no longer."""
        self._airborne = True
        if self.monitor is not None:
            self.monitor.airborne = True

    def landed(self) -> None:
        """Down and rolled out: the live check has nothing left to print."""
        self.stop_monitor("landed")

    def descent_started(self) -> None:
        if not self.licensed or self._descent_printed or self.ofp is None or not self.matches_plan():
            return
        self._descent_printed = True
        asyncio.ensure_future(self._print_descent_weather())

    async def _print_descent_weather(self, wait_s: float = DESCENT_PRINT_WAIT_S) -> None:
        """The destination's ATIS (the network's first) or METAR, fresh, for the FMS's PERF page: the copilot reads it
        as the arrival briefing meanwhile."""
        await asyncio.sleep(wait_s)
        if self.cfg.printer:
            await self._print_notams("arrival", quiet=True)
        dest = ofp_mod.route_codes(self.ofp)[1] if self.ofp is not None else ""
        if not dest:
            return
        try:
            _, weather = await asyncio.to_thread(self._look, self.network(), [(dest, "arrival")])
        except Exception as exc:  # noqa: BLE001 - offline: nothing to print
            self._note(f"arrival weather not fetched ({exc})")
            return
        entry = weather.get(dest)
        if entry is None:
            self._note(f"arrival weather: nothing found for {dest}")
            return
        seen = self.monitor.last_weather.get(dest) if self.monitor is not None else None
        if not worth_printing(seen, (entry["source"], entry["text"])):
            self._note(f"descent: {dest} {entry['source']} unchanged since the last receipt, not printed again")
            return
        self._note(f"descent: {dest} {entry['source']}")
        if self.monitor is not None:
            # The live check counts it as seen: the arrival's window opening minutes later printed the same METAR again.
            self.monitor.last_weather[dest] = (entry["source"], entry["text"])
        if self.cfg.printer:
            receipt = net.atis_update_receipt([(dest, entry["source"], entry["text"])], datetime.now().strftime("%H:%M:%S"),
                                              **self._layout())
            await asyncio.to_thread(self._print, receipt, f"{dest} for the descent", quiet=True)
        self.push()

    # --- the live check ---------------------------------------------------------------------------------------

    def _windows(self) -> Windows:
        return Windows(departure=self.cfg.departure_atis, departure_cutoff_min=self.cfg.departure_cutoff_min,
                       arrival=self.cfg.arrival_atis, arrival_lead_min=self.cfg.arrival_lead_min)

    def start_monitor(self, found: list[dict], weather: dict[str, tuple[str, str]], network: str) -> None:
        if self.ofp is None:
            return
        self.monitor = Monitor(self.ofp, self._windows())
        self.monitor.airborne = self._airborne
        self.monitor.baseline(found, weather)
        self.monitor_network = network
        self.next_check = None
        if self._task is not None:
            self._task.cancel()
        self._task = asyncio.ensure_future(self._loop())
        self._note("live check started")

    def stop_monitor(self, why: str = "") -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self.monitor is not None:
            self._note(f"live check stopped{f' ({why})' if why else ''}")
        self.monitor, self.next_check = None, None

    async def api_monitor(self, args: dict) -> dict:
        if args.get("on") is False or args.get("on") in ("0", "false"):
            self.stop_monitor("by the pilot")
        elif self.monitor is None:
            if not self.licensed:
                raise HttpError(PRO_WANTED, "The live check in flight is Pro: unlock it to carry on.")
            return await self.api_check({})  # the manual check starts it
        self.push()
        return self.state()

    def network_changed(self) -> None:
        """Another network on the ATC tab with the live check on: a new baseline from it, nothing printed."""
        if self.monitor is None:
            return
        if self._task is not None:
            self._task.cancel()
        self._task = asyncio.ensure_future(self._loop(rebase=True))
        self.push()

    def _interval_s(self) -> float:
        return max(MIN_INTERVAL_MIN, self.cfg.check_interval_min) * 60.0

    async def _loop(self, *, rebase: bool = False) -> None:
        """Checks at once (the manual check's departure window may be open already), then every interval."""
        try:
            while self.monitor is not None:
                try:
                    await self._tick(rebase=rebase)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a passing failure: the next check as planned
                    log.info("Printer live check failed", exc_info=True)
                    self._note(f"live check failed ({exc}): next one as planned")
                rebase = False
                if self.monitor is None:
                    break
                self.next_check = time.time() + self._interval_s()
                self.push()
                await asyncio.sleep(self._interval_s())
                self.next_check = None
        except asyncio.CancelledError:
            pass

    async def _tick(self, *, rebase: bool = False) -> None:
        monitor = self.monitor
        if monitor is None:
            return
        now = time.time()
        if monitor.finished(now):
            self.stop_monitor("30 minutes after STA")
            self.push()
            return
        monitor.windows = self._windows()
        network = self.network()
        airports = monitor.weather_airports(now)
        found, weather = await asyncio.to_thread(self._look, network, airports)
        if self.monitor is not monitor:
            return
        self.coverage, self.checked_at, self.checked_network = found, time.time(), network
        self.weather = list(weather.values()) or self.weather
        followed = {k: (v["source"], v["text"]) for k, v in weather.items()}
        if rebase or network != self.monitor_network:
            monitor.baseline(found, followed, departure_only=False)
            self.monitor_network = network
            self._note(f"live check: now on {network.upper() or 'no network (METAR only)'}, nothing printed for it")
            return
        changes = monitor.check(found, followed, now)
        if not changes.any:
            return
        self._note(f"live check: {len(changes.added)} on, {len(changes.removed)} off, {len(changes.weather)} ATIS/METAR new")
        if not self.cfg.printer:
            self._note("changes not printed: no printer chosen")
            return
        if (changes.added or changes.removed) and self.cfg.paper_saver:
            self._note("controllers' changes not printed (paper saver)")
        elif changes.added or changes.removed:
            receipt = net.atc_update_receipt(changes.added, changes.removed, changes.freq_now, changes.freq_before,
                                             monitor.scopes, found, **self._layout())
            await asyncio.to_thread(self._print, receipt, "ATC update", quiet=True)
        if changes.weather:
            receipt = net.atis_update_receipt(changes.weather, datetime.now().strftime("%H:%M:%S"), **self._layout())
            await asyncio.to_thread(self._print, receipt, "ATIS update", quiet=True)

