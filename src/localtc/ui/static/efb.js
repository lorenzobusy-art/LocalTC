/* The EFB tab (ui/efb_api.py): the briefing, the plan with its fuel and weights, the airport and its gates, the
   charts (ChartFox), the checklists, the scratchpad, Airport Ops, the documents, the achievements, and the cockpit
   printer (ui/printer_api.py). The same as the companion's EFB; what changes in flight arrives as the "efb" event. */

const Efb = {
  section: "briefing", state: {}, briefIcao: "", airportIcao: "", chartIcao: "", gateMap: null, chartfoxPoll: null,
  SECTIONS: [["briefing", "Briefing"], ["plan", "Plan & fuel"], ["airport", "Airport & gates"], ["charts", "Charts"],
    ["checklists", "Checklists"], ["scratchpad", "Scratchpad"], ["ops", "Airport Ops"], ["lookup", "Airport Lookup"],
    ["docs", "Documents"], ["achievements", "Achievements"], ["printer", "Printer"],
    ["tablet", "Tablet"]],

  init() {
    $("#efb-nav").innerHTML = this.SECTIONS.map(([id, label]) =>
      `<button class="btn small" data-efb="${id}" aria-pressed="${id === this.section}">${label}</button>`).join("");
    $$("#efb-nav [data-efb]").forEach((b) => (b.onclick = () => this.show(b.dataset.efb)));
  },
  show(section = this.section) {
    if (!$("#efb-nav").children.length) this.init();
    this.section = section;
    $$("#efb-nav [data-efb]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.efb === section)));
    const body = $("#efb-body");
    // Airport Lookup (app.js's Lookup): its own page, kept as it is between visits, in place of the body
    $("#efb-lookup").hidden = section !== "lookup";
    body.hidden = section === "lookup";
    if (section === "lookup") { Lookup.show(); return; }
    body.innerHTML = `<div class="muted pad">Loading ...</div>`;
    const render = this[`render_${section}`];
    Promise.resolve(render.call(this, body)).catch((e) => { body.innerHTML = `<div class="pad error">${esc(e.message || e)}</div>`; });
  },
  /** The "efb" event: the live parts, redrawn where they're showing. */
  update(state) {
    this.state = state || {};
    MapView.operations(this.state.atc);
    MapView.drawNotams();
    const n = this.state.achievements?.new || [];
    if (n.length && n[n.length - 1].id !== this.lastNew) { this.lastNew = n[n.length - 1].id; toast(`Achievement: ${n[n.length - 1].title}`); }
    if (!$("#page-efb").classList.contains("active")) return;
    if (["checklists", "scratchpad", "ops"].includes(this.section)) this.show(this.section);
  },
  airports() {
    const p = S.state?.plan || {};
    return [...new Set([p.origin, p.destination, p.alternate, S.flight?.origin, S.flight?.destination].filter(Boolean))];
  },
  picker(current, onPick) {
    const list = this.airports();
    return `<div class="row efbpick">${list.map((a) => `<button class="btn small" data-pick="${esc(a)}" aria-pressed="${a === current}">${esc(a)}</button>`).join("")}
      <input type="text" class="efbicao" maxlength="4" placeholder="ICAO" value="${list.includes(current) ? "" : esc(current || "")}"><button class="btn small" data-go>Show</button></div>`;
  },
  bindPicker(root, onPick) {
    $$("[data-pick]", root).forEach((b) => (b.onclick = () => onPick(b.dataset.pick)));
    const input = $(".efbicao", root);
    const go = () => input.value.trim() && onPick(input.value.trim().toUpperCase());
    $("[data-go]", root).onclick = go;
    input.onkeydown = (e) => { if (e.key === "Enter") go(); };
  },
  age(meta) {
    if (!meta) return "";
    if (!meta.available) return `<span class="muted">unavailable${meta.why ? `: ${esc(meta.why)}` : ""}</span>`;
    const mins = meta.got ? Math.round((Date.now() / 1000 - meta.got) / 60) : null;
    return `<span class="muted">${esc(meta.source || "")}${mins != null ? `, ${mins} min old` : ""}${meta.stale ? " (stale)" : ""}</span>`;
  },

  /* --- briefing --- */
  async render_briefing(body) {
    const icao = this.briefIcao || this.airports()[0] || "";
    if (!icao) { body.innerHTML = `${this.picker("", null)}<div class="muted pad">Load a flight plan, or type an airport.</div>`; this.bindPicker(body, (a) => { this.briefIcao = a; this.show(); }); return; }
    const b = await api(`efb/briefing?icao=${encodeURIComponent(icao)}`);
    body.innerHTML = `${this.picker(icao)}
      <div class="efbgrid">
        <div class="panel efbcard"><h3>METAR</h3><pre class="raw">${esc(b.metar || "Not known yet (fetched once the flight starts)")}</pre></div>
        <div class="panel efbcard"><h3>TAF ${this.age(b.taf)}</h3><pre class="raw">${esc(b.taf?.raw || "None")}</pre></div>
        ${b.atis ? `<div class="panel efbcard"><h3>ATIS ${esc(b.atis.letter)} <span class="muted">${esc(b.atis.source)}</span></h3>
          <div>Runway ${esc(b.atis.runway)} · ${esc(b.atis.approach)} approach</div>
          ${b.atis.text ? `<div class="small efb-atis-text">${esc(b.atis.text)}</div>`
            : (b.atis.notices || []).map((n) => `<div class="small">• ${esc(n)}</div>`).join("")}</div>` : ""}
      </div>`;
    this.bindPicker(body, (a) => { this.briefIcao = a; this.show(); });
  },

  /* --- plan, fuel and weights, alternates --- */
  async render_plan(body) {
    const p = S.state?.plan;
    const form = (k, label, v, w = "") => `<label class="efbfield ${w}"><span>${label}</span><input data-plan="${k}" value="${esc(v ?? "")}"></label>`;
    body.innerHTML = `<div class="panel efbcard"><h3>Flight plan</h3>
        <div class="efbform">${form("callsign", "Callsign", p?.callsign)}${form("origin", "From", p?.origin)}${form("destination", "To", p?.destination)}
        ${form("alternate", "Alternate", p?.alternate)}${form("cruise", "Cruise", p?.cruise_ft ? (p.cruise_ft >= 18000 ? `FL${p.cruise_ft / 100}` : p.cruise_ft) : "")}
        ${form("aircraft", "Type", p?.aircraft)}${form("route", "Route", p?.route, "wide")}</div>
        <div class="row"><button class="btn small primary" id="efb-save">Save plan</button>
        <button class="btn small" id="efb-simbrief">Import SimBrief…</button>
        <button class="btn small" id="efb-sbout" ${p ? "" : "disabled"}>Open in SimBrief</button>
        <span class="muted small">${p ? esc(`${p.source === "simbrief" ? "From SimBrief" : "Typed"} · ${p.fixes?.length || 0} fixes`) : "No plan yet"}</span></div></div>
      <div class="panel efbcard"><h3>Fuel &amp; weights</h3>
        <div class="row"><label class="efbfield"><span>Passengers</span><input id="efb-pax" type="number" min="0"></label>
        <label class="efbfield"><span>Cargo kg</span><input id="efb-cargo" type="number" min="0" value="0"></label>
        <label class="efbfield"><span>Extra fuel kg</span><input id="efb-extra" type="number" min="0" value="0"></label>
        <button class="btn small" id="efb-calc">Work out</button></div><div id="efb-perf" class="muted">…</div></div>
      <div class="panel efbcard"><h3>Alternates near ${esc(p?.destination || "the destination")}</h3><div id="efb-alts" class="muted">…</div></div>`;
    $("#efb-save").onclick = async () => {
      const v = Object.fromEntries($$("[data-plan]", body).map((i) => [i.dataset.plan, i.value.trim()]));
      try { const r = await api("flight/plan", v); S.state.plan = r.plan; toast(`Plan saved: ${r.summary}`); this.show(); } catch (e) { fail(e); }
    };
    $("#efb-simbrief").onclick = () => $("#btn-newflight")?.click();
    $("#efb-sbout").onclick = async () => { try { const r = await api("efb/simbrief_link"); api("open", { what: "url", url: r.url }); } catch (e) { fail(e); } };
    const perf = async () => {
      const q = new URLSearchParams({ pax: $("#efb-pax").value, cargo_kg: $("#efb-cargo").value, extra_kg: $("#efb-extra").value });
      try {
        const r = await api(`efb/perf?${q}`);
        if (!r.known) { $("#efb-perf").textContent = r.why; return; }
        if (!$("#efb-pax").value) $("#efb-pax").value = r.weights.payload.pax;
        const kg = (x) => `${x.kg.toLocaleString()} kg <span class="muted">(${x.lb.toLocaleString()} lb)</span>`;
        const lim = (x, name) => `<tr class="${x.ok ? "" : "bad"}"><td>${name}</td><td>${kg(x)}</td><td class="muted">max ${x.limit_kg.toLocaleString()}</td></tr>`;
        const f = r.fuel, w = r.weights;
        $("#efb-perf").innerHTML = `<div class="small muted">${esc(r.name)} · ${r.distance_nm} nm · ${esc(r.note)}</div>
          <table class="efbtable"><tr><td>Trip</td><td>${kg(f.trip)}</td><td class="muted">${f.trip_min ? `${f.trip_min} min` : ""}</td></tr>
          <tr><td>Contingency</td><td>${kg(f.contingency)}</td><td></td></tr><tr><td>Alternate</td><td>${kg(f.alternate)}</td><td></td></tr>
          <tr><td>Final reserve</td><td>${kg(f.final_reserve)}</td><td></td></tr><tr><td>Taxi</td><td>${kg(f.taxi)}</td><td></td></tr>
          <tr><td>Extra</td><td>${kg(f.extra)}</td><td></td></tr><tr class="total"><td>Block</td><td>${kg(f.block)}</td><td></td></tr></table>
          <table class="efbtable"><tr><td>Payload</td><td>${kg(w.payload)}</td><td class="muted">${w.payload.pax}/${w.payload.seats} seats</td></tr>
          ${lim(w.zfw, "Zero fuel")}${lim(w.tow, "Takeoff")}${lim(w.lw, "Landing")}${lim(w.fuel, "Fuel")}</table>
          ${w.ok ? "" : `<div class="error">Over a limit: take payload or fuel off.</div>`}`;
      } catch (e) { $("#efb-perf").textContent = e.message; }
    };
    $("#efb-calc").onclick = perf;
    perf();
    if (p?.destination) api(`efb/alternates?icao=${encodeURIComponent(p.destination)}`).then((r) => {
      $("#efb-alts").innerHTML = r.alternates.length ? `<table class="efbtable">${r.alternates.map((a) =>
        `<tr><td><b>${esc(a.icao)}</b> ${esc(a.name)}</td><td>${a.nm} nm</td><td class="muted">${(a.longest_ft || 0).toLocaleString()} ft</td></tr>`).join("")}</table>
        <div class="muted small">Runways of ${r.min_runway_ft.toLocaleString()} ft or more, among the airports LocalTC knows.</div>`
        : `<span class="muted">None known yet with a long enough runway.</span>`;
    }).catch((e) => ($("#efb-alts").textContent = e.message));
  },

  /* --- the airport, its runways and gates --- */
  async render_airport(body) {
    const icao = this.airportIcao || S.flight?.destination || this.airports()[0] || "";
    if (!icao) { body.innerHTML = `${this.picker("")}<div class="muted pad">Pick an airport.</div>`; this.bindPicker(body, (a) => { this.airportIcao = a; this.show(); }); return; }
    const a = await api(`efb/airport?icao=${encodeURIComponent(icao)}`);
    const procs = Object.entries(a.procedures || {}).map(([k, v]) => `${k.toUpperCase()} ${esc(v)}`).join(" · ");
    body.innerHTML = `${this.picker(icao)}
      <div class="efbgrid"><div class="panel efbcard"><h3>${esc(a.icao)} ${esc(a.name || "")}</h3>
        <div class="muted small">Elevation ${a.elev_ft} ft${procs ? ` · ${procs}` : ""}</div>
        <table class="efbtable">${(a.runways || []).map((r) => `<tr><td><b>${esc(r.name)}</b></td><td>${r.length_ft.toLocaleString()} × ${r.width_ft} ft</td>
          <td>${String(r.heading_mag).padStart(3, "0")}°</td><td class="small">${esc((r.ils || []).join(", "))}</td>
          <td class="small muted">${esc(Object.entries(r.approaches || {}).map(([e, l]) => `${e}: ${l.join(", ")}`).join("; "))}</td></tr>`).join("")}</table></div>
        <div class="panel efbcard"><h3>Frequencies</h3>${(a.all_frequencies || []).map((f) => `<div class="small">${esc(f.label)} <b>${mhz(f.mhz)}</b> <span class="muted">${esc(f.name || "")}</span></div>`).join("")}</div>
        <div class="panel efbcard wide"><h3>Gates</h3>${a.gates ? `<div class="row small"><span class="gk free">free</span><span class="gk taken">occupied</span><span class="gk mine">yours</span><span class="gk small">too small</span>
          <span class="muted">Click a gate to ask Airport Ops for it (the arrival only; ATC sends you there).</span></div>
          ${a.gates && a.origin === a.icao ? this.deiceRow(a.deice) : ""}<div id="efb-gatemap" class="gatemap"></div>`
          : `<div class="muted">Start a flight to see the gates.</div>`}</div></div>`;
    this.bindPicker(body, (x) => { this.airportIcao = x; this.show(); });
    this.pinning = false;
    if (a.gates) this.drawGates(a.gates, a.origin === a.icao ? a.deice : null, a.icao);
    $("#efb-deice-pin")?.addEventListener("click", () => {
      this.pinning = !this.pinning;
      $("#efb-deice-pin").classList.toggle("on", this.pinning);
      $("#efb-gatemap").classList.toggle("pinning", this.pinning);
      if (this.pinning) toast("Click the map where you want to be de-iced.");
    });
    $("#efb-deice-clear")?.addEventListener("click", async () => {
      try { await api("efb/deice", { icao: a.icao, clear: true }); toast("De-icing pin removed."); this.show("airport"); } catch (e) { fail(e); }
    });
  },
  /* A de-icing spot pinned on the map: ground taxis you there first, the ramp crew (GSX, or their own trucks) de-ices
     you there, then ask ground for taxi to the runway. */
  deiceRow(d) {
    const stage = {
      set: "Pinned: ask ground for taxi, they'll send you there first.",
      taxi: "Ground's sent you there.",
      there: "At the spot: being de-iced.",
      done: "De-iced: ask ground for taxi to the runway.",
    }[d?.stage] || "";
    return `<div class="row small deicerow"><button id="efb-deice-pin" class="small">${d ? "Move the de-icing pin" : "Pin a de-icing spot"}</button>
      ${d ? `<button id="efb-deice-clear" class="small">Remove the de-icing pin</button><span class="muted">${stage}</span>`
        : `<span class="muted">Where you want to be de-iced before the runway: a pad, an apron, a stand.</span>`}</div>`;
  },
  async pinDeice(icao, lat, lon) {
    this.pinning = false;
    const why = {
      set: "De-icing spot pinned. Ask ground for taxi: they'll send you there first.",
      moved: "De-icing spot moved. Ask ground for taxi again for the way there.",
      no_flight: "Start a flight first.",
      not_origin: "De-icing is before the departure: pin it at the airport you're leaving.",
      airborne: "De-icing is before takeoff only.",
      on_runway: "Not on a runway: pin it on a taxiway, an apron or a stand.",
      too_far: "Too far from a taxiway or stand: pin it on one.",
    };
    try { const r = await api("efb/deice", { icao, lat, lon }); toast(why[r.why] || r.why, !r.ok); this.show("airport"); } catch (e) { fail(e); }
  },
  drawGates(g, deice = null, icao = "") {
    if (this.gateMap) { this.gateMap.remove(); this.gateMap = null; }
    const stands = g.stands || [];
    if (!stands.length) { $("#efb-gatemap").innerHTML = `<div class="muted">No stands in the sim's data.</div>`; return; }
    const map = L.map("efb-gatemap", { zoomControl: true, attributionControl: false });
    this.gateMap = map;
    if (S.state.map_tiles !== false) L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19 }).addTo(map);
    const pts = [];
    for (const s of stands) {
      const mine = s.index === g.assigned;
      const color = mine ? "#8a6cf0" : s.occupied || s.taken ? "#e2574c" : !s.fits ? "#7d858e" : "#2fb67c";
      pts.push([s.lat, s.lon]);
      L.circleMarker([s.lat, s.lon], { radius: mine ? 7 : 5, color: "#000", weight: 1, fillColor: color, fillOpacity: 0.95, bubblingMouseEvents: false }).addTo(map)
        .bindTooltip(`<b>${esc(s.name)}</b>${s.airline ? ` · ${esc(s.airline)}` : ""}${s.international ? " · international" : ""}<br>${mine ? "yours" : s.occupied ? "occupied" : s.fits ? "free" : "too small for your aircraft"}`)
        .on("click", () => (this.pinning ? this.pinDeice(icao, s.lat, s.lon) : this.requestGate(s)));
    }
    if (deice) {
      L.marker([deice.lat, deice.lon], { icon: L.divIcon({ className: "deicepin", html: "❄", iconSize: [24, 24] }) }).addTo(map)
        .bindTooltip(deice.stage === "done" ? "De-iced" : "De-icing here");
    }
    map.on("click", (e) => { if (this.pinning) this.pinDeice(icao, e.latlng.lat, e.latlng.lng); });
    map.fitBounds(pts, { padding: [20, 20] });
  },
  async requestGate(s) {
    if (!confirm(`Ask Airport Ops for ${s.name}?`)) return;
    try { const r = await api("efb/gate", { gate: s.label }); toast(r.why, !r.ok); this.show("airport"); } catch (e) { fail(e); }
  },

  /* --- charts (ChartFox) --- */
  async render_charts(body) {
    const icao = this.chartIcao || this.airports()[0] || "";
    const credit = (c) => `<div class="small muted chartcredit"><a href="${esc(c.url)}" data-ext>${esc(c.text)}</a> · <a href="${esc(c.privacy)}" data-ext>ChartFox privacy</a> · ${esc(c.disclaimer)}</div>`;
    if (!icao) { body.innerHTML = `${this.picker("")}<div class="muted pad">Pick an airport.</div>`; this.bindPicker(body, (a) => { this.chartIcao = a; this.show(); }); return; }
    const r = await api(`efb/charts?icao=${encodeURIComponent(icao)}`);
    if (!r.connected) {
      body.innerHTML = `<div class="panel efbcard"><h3>Charts from ChartFox</h3>
        <p>Sign in with your free ChartFox account to see the charts for every airport here, the right one first for each phase of the flight, with your position on the georeferenced ones.</p>
        <button class="btn primary" id="cf-connect">Connect ChartFox</button> <span class="muted small" id="cf-wait"></span>${credit(r.credit)}</div>`;
      $("#cf-connect").onclick = () => this.connectChartFox();
      this.bindExt(body);
      return;
    }
    const groups = Object.entries(r.groups || {}).filter(([, l]) => l.length);
    body.innerHTML = `${this.picker(icao)}<div class="chartsplit"><div class="panel chartlist">${groups.map(([kind, list]) =>
      `<div class="chartgroup"><h4>${esc(kind)}</h4>${list.map((c) => `<div class="chartrow ${r.first.includes(c.id) ? "first" : ""}" data-chart="${esc(c.id)}">${esc(c.name)}${c.has_georef ? ` <span class="tag">GEO</span>` : ""}</div>`).join("")}</div>`).join("")
      || `<div class="muted pad">No charts for ${esc(icao)}.</div>`}
      <div class="row"><button class="btn small" id="cf-off">Disconnect ChartFox</button></div></div>
      <div class="panel chartview" id="chartview"><div class="muted pad">Pick a chart.</div></div></div>${credit(r.credit)}`;
    this.bindPicker(body, (a) => { this.chartIcao = a; this.show(); });
    this.bindExt(body);
    $$("[data-chart]", body).forEach((el) => (el.onclick = () => this.viewChart(el.dataset.chart)));
    $("#cf-off").onclick = async () => { await api("efb/chartfox/disconnect", {}); this.show(); };
    if (r.first[0]) this.viewChart(r.first[0]);
  },
  async viewChart(id) {
    const view = $("#chartview");
    view.innerHTML = `<div class="muted pad">Loading ...</div>`;
    const height = Math.max(400, view.clientHeight || 700);
    try {
      const c = await api(`efb/chart?id=${encodeURIComponent(id)}&height=${height}`);
      const isPdf = /\.pdf(\?|$)/i.test(c.view_url);
      view.innerHTML = `<div class="charthead"><b>${esc(c.name)}</b> <span class="muted">${esc(c.code || "")}</span></div>
        <div class="chartimg" style="height:${height}px">${isPdf ? `<iframe src="${esc(c.view_url)}" title="${esc(c.name)}"></iframe>`
          : `<img src="${esc(c.view_url)}" alt="${esc(c.name)}" style="height:${height}px">`}
        ${c.own ? `<div class="chartown" style="left:${c.own[0]}px;top:${c.own[1]}px" title="You are here">✈</div>` : ""}</div>`;
    } catch (e) { view.innerHTML = `<div class="pad error">${esc(e.message)}</div>`; }
  },
  async connectChartFox() {
    try {
      const r = await api("efb/chartfox/connect", {});
      api("open", { what: "url", url: r.url });
      $("#cf-wait").textContent = "Sign in with ChartFox in your browser ...";
      clearInterval(this.chartfoxPoll);
      let tries = 0;
      this.chartfoxPoll = setInterval(async () => {
        if (++tries > 150) { clearInterval(this.chartfoxPoll); $("#cf-wait").textContent = "Timed out: try again."; return; }
        try { const c = await api("efb/chartfox/collect", {}); if (c.connected) { clearInterval(this.chartfoxPoll); toast("ChartFox connected"); this.show("charts"); } } catch (e) { clearInterval(this.chartfoxPoll); fail(e); }
      }, 2000);
    } catch (e) { fail(e); }
  },
  bindExt(root) {
    $$("[data-ext]", root).forEach((a) => (a.onclick = (e) => { e.preventDefault(); api("open", { what: "url", url: a.href }); }));
  },

  /* --- checklists --- */
  async render_checklists(body) {
    const r = await api("efb/checklists");
    const cur = r.current;
    const ICON = { ok: "✔", wrong: "✖", read: "•", skipped: "↷", "": "" };
    body.innerHTML = `${!r.copilot ? `<div class="pad muted">${esc(r.why)}</div>` : ""}
      ${cur && cur.lines ? `<div class="panel efbcard"><h3>${esc(cur.name)} checklist <span class="tag">${esc(cur.status)}</span></h3>
        <div class="muted small">${esc(cur.source || "")} · read ${esc(r.mode || "")}</div>
        ${cur.lines.map((l, i) => `<div class="clline ${l.result} ${i === cur.index && !["completed", "stopped"].includes(cur.status) ? "now" : ""}">
          <span class="clmark">${ICON[l.result] ?? ""}</span><span class="clch">${esc(l.challenge)}</span><span class="clre">${esc(l.response)}</span>
          ${l.why ? `<span class="muted small">${esc(l.why)}</span>` : ""}</div>`).join("")}
        <div class="row"><button class="btn small primary" data-cl="check">Checked</button><button class="btn small" data-cl="skip">Skip</button>
        <button class="btn small" data-cl="pause">Hold</button><button class="btn small" data-cl="resume">Resume</button><button class="btn small" data-cl="stop">Stop</button></div></div>` : ""}
      <div class="panel efbcard"><h3>${r.book ? esc(r.book.name) : "Checklists"}</h3>
        ${r.book ? `<div class="muted small">${esc(r.book.source)}</div>${r.book.checklists.map((c) =>
          `<div class="clrow"><button class="btn small" data-run="${esc(c.id)}">Run</button> <b>${esc(c.name)}</b> <span class="muted small">${c.lines.length} items · ${esc(c.phase.replace(/_/g, " "))}</span></div>`).join("")}`
        : `<div class="muted">${r.copilot ? "No checklists for this aircraft: the copilot doesn't make any up." : "Start a flight with the copilot on."}</div>`}</div>`;
    $$("[data-cl]", body).forEach((b) => (b.onclick = () => api("efb/checklist", { action: b.dataset.cl }).catch(fail)));
    $$("[data-run]", body).forEach((b) => (b.onclick = () => api("efb/checklist", { action: "run", id: b.dataset.run }).catch(fail)));
  },

  /* --- scratchpad --- */
  async render_scratchpad(body) {
    const r = await api("efb/scratchpad");
    const KINDS = ["note", "clearance", "atis", "frequency", "squawk", "weather", "time"];
    const notes = r.notes.slice().sort((a, b) => (b.pinned - a.pinned) || (b.t - a.t));
    body.innerHTML = `<div class="panel efbcard"><h3>Scratchpad</h3>
        <textarea id="sp-text" rows="3" placeholder="Write a note: a clearance, the ATIS, a frequency ... (also on the phone)"></textarea>
        <div class="row"><select id="sp-kind"><option value="">auto</option>${KINDS.map((k) => `<option>${k}</option>`).join("")}</select>
        <label class="small"><input type="checkbox" id="sp-pin"> pin</label><button class="btn small primary" id="sp-add">Add</button></div></div>
      ${notes.map((n) => `<div class="panel spnote ${n.pinned ? "pinned" : ""}"><div class="sphead"><span class="tag">${esc(n.kind)}</span>
        <span class="muted small">${new Date(n.t * 1000).toLocaleTimeString()} · ${esc((n.phase || "").replace(/_/g, " ").toLowerCase())} · ${esc(n.source)}</span>
        <button class="btn small" data-pin="${n.id}">${n.pinned ? "Unpin" : "Pin"}</button><button class="btn small" data-del="${n.id}">Delete</button></div>
        <div class="sptext">${esc(n.text)}</div>
        ${Object.keys(n.picked || {}).length ? `<div class="sppicked">${Object.entries(n.picked).map(([k, v]) =>
          `<span class="tag ${n.checked?.[k] || ""}" title="${esc(n.checked?.[k] === "differs" ? "Not what ATC gave" : n.checked?.[k] === "same" ? "As ATC gave it" : "Your note: ATC hasn't given this")}">${esc(k)} ${esc(v)}</span>`).join("")}
          <span class="muted small">your note, not the sim's</span></div>` : ""}</div>`).join("")}`;
    $("#sp-add").onclick = async () => {
      const text = $("#sp-text").value.trim();
      if (!text) return;
      try { await api("efb/scratchpad", { op: "add", text, kind: $("#sp-kind").value, pinned: $("#sp-pin").checked }); this.show(); } catch (e) { fail(e); }
    };
    $$("[data-pin]", body).forEach((b) => (b.onclick = () => api("efb/scratchpad", { op: "edit", id: b.dataset.pin, pinned: b.textContent === "Pin" }).then(() => this.show()).catch(fail)));
    $$("[data-del]", body).forEach((b) => (b.onclick = () => api("efb/scratchpad", { op: "delete", id: b.dataset.del }).then(() => this.show()).catch(fail)));
  },

  /* The turnaround's timeline (turnaround_plan): what's left, when it'll be done and why */
  turnaround_card(t) {
    const names = { parked: "Parked, doors available", deboarding: "Deboarding", cleaning: "Cabin cleaning", catering: "Catering", fueling: "Fueling",
      baggage: "Baggage and cargo", crew: "Crew arrival", boarding: "Boarding", doors: "Doors closed", clearance: "Pushback clearance",
      deicing: "De-icing", ready: "Ready for departure" };
    const states = { pending: "Not started", in_progress: "Under way", done: "Done" };
    const verdict = { on_time: "On time", tight: "Tight", late: "Late", unheld: "No schedule to keep" }[t.status] || "";
    return `<div class="panel efbcard"><h3>Turnaround</h3>
      <div class="opsrow"><b>${verdict}</b><span class="muted small" translate="no">${esc(t.off_block || "")} → ${esc(t.forecast || "")}</span><span class="muted small">${esc(t.profile_label || "")}</span></div>
      ${t.milestones.filter((m) => m.state !== "skipped").map((m) => `<div class="opsrow" title="${esc(m.reason || m.why || "")}"><span>${names[m.id] || esc(m.id)}</span>
        <span class="tag ${m.late ? "late" : m.state.replace("_", "-")}">${m.late ? "Late" : states[m.state] || ""}</span><span class="muted small" translate="no">${esc(m.state === "done" ? "" : m.eta || "")}</span></div>`).join("")}</div>`;
  },

  /* --- Airport Ops, and ATC's conditions and hold --- */
  render_ops(body) {
    const o = this.state.ops, atc = this.state.atc;
    const svc = o ? Object.entries(o.services || {}) : [];
    const conds = (atc?.conditions || []).filter((c) => c.state === "active");
    const hold = atc?.hold && ["cleared", "entering", "holding", "leaving"].includes(atc.hold.state) ? atc.hold : null;
    body.innerHTML = `<div class="efbgrid">
      <div class="panel efbcard"><h3>Airport Ops ${o?.icao ? `· ${esc(o.icao)}` : ""}</h3>${o ? `
        ${svc.map(([k, v]) => `<div class="opsrow"><span>${esc(k)}</span><span class="tag ${v.state.replace(/ /g, "-")}">${esc(v.state)}</span><span class="muted small">${esc(v.source || "")}</span></div>`).join("")}
        ${o.gsx ? "" : `<div class="muted small">GSX isn't running: boarding, catering and cleaning aren't tracked (the fuel is, from the sim).</div>`}
        ${o.deice?.required ? `<div class="opsrow deice">De-icing: number ${o.deice.position}, about ${o.deice.wait_min} min (${esc(o.deice.why)}) <span class="tag">${esc(o.deice.state)}</span></div>` : ""}
        ${(o.closures || []).map((c) => `<div class="small">⚠ ${esc(c)}</div>`).join("")}` : `<div class="muted">Start a flight.</div>`}</div>
      ${o?.turnaround ? this.turnaround_card(o.turnaround) : ""}
      <div class="panel efbcard"><h3>Messages</h3>${(o?.messages || []).slice().reverse().map((m) =>
        `<div class="opsmsg"><span class="muted small">${new Date(m.t * 1000).toLocaleTimeString()}</span> ${esc(m.text)}</div>`).join("") || `<div class="muted">None yet.</div>`}
        <div class="row"><select id="ops-kind"><option>maintenance</option><option>dispatch</option><option>other</option></select>
        <input id="ops-note" type="text" maxlength="500" placeholder="A note to Ops"><button class="btn small" id="ops-send">Send</button></div></div>
      <div class="panel efbcard"><h3>ATC</h3>
        ${hold ? `<div class="opsrow"><b>Holding at ${esc(hold.fix)}</b> · ${hold.reason === "arrival traffic" ? `number ${hold.position} · ` : ""}${esc(hold.reason)}${hold.efc ? ` · EFC ${esc(hold.efc)}Z` : ""} · ${esc(hold.state)}${hold.laps ? ` · ${hold.laps} laps` : ""}</div>` : ""}
        ${conds.map((c) => `<div class="opsrow"><span class="tag">${esc(c.kind.replace(/_/g, " "))}</span> ${esc(c.traffic || "")} ${c.runway ? `runway ${esc(c.runway)}` : ""}</div>`).join("")}
        ${(atc?.routing || []).filter((a) => a.state === "active").map((a) => `<div class="opsrow"><span class="tag">${esc(a.kind)}</span> ${esc(a.fix || "")} ${esc(a.reason || "")}</div>`).join("")}
        ${!hold && !conds.length ? `<div class="muted">No conditions, holds or reroutes.</div>` : ""}
        ${atc?.minimum_altitude_ft ? `<div class="small muted">Minimum altitude here: ${Number(atc.minimum_altitude_ft).toLocaleString()} ft</div>` : ""}</div></div>`;
    const send = $("#ops-send");
    if (send) send.onclick = async () => {
      const text = $("#ops-note").value.trim();
      if (!text) return;
      try { await api("efb/ops_note", { text, kind: $("#ops-kind").value }); $("#ops-note").value = ""; } catch (e) { fail(e); }
    };
  },

  /* --- the tablet server (ui/tablet.py): this app and other pages of the PC on a tablet on the local network --- */
  async render_tablet(body) {
    this.tabletDraw(body, await api("tablet"));
  },
  tabletDraw(body, st) {
    const status = st.running ? `<b style="color:var(--green)">Running</b>` : st.on ? `<b class="error">Not running</b>` : `<b class="muted">Off</b>`;
    const row = (p = {}) => `<div class="row tb-link">
      <input type="text" data-tb="icon" maxlength="64" size="3" value="${esc(p.icon || "")}" placeholder="Icon" title="An emoji">
      <input type="text" data-tb="name" maxlength="24" size="14" value="${esc(p.name || "")}" placeholder="Name">
      <input type="text" data-tb="address" size="34" value="${esc(p.address || "")}" placeholder="Address: localhost:8083 or a website" spellcheck="false">
      <input type="number" data-tb="port" min="1024" max="65535" value="${esc(p.port || "")}" placeholder="Port" title="The port on the network (empty: picked by itself)">
      <span class="small muted">${p.busy ? "Port taken" : p.answering === false ? "Not answering" : p.answering ? "Answering" : ""}</span>
      <button class="btn small" data-tb-remove>Remove</button></div>`;
    body.innerHTML = `<div class="efbgrid">
      <div class="panel efbcard wide"><h3>What it does</h3>
        <div class="small">Shows this app, and other web pages of this PC (an aircraft's tablet, your flight bag), on a tablet or phone on your home network: one full-screen page with a bar at the bottom to go from one to the next. Turn it on, then open the link below in the tablet's browser.</div>
        <div class="small muted">Anyone on your network can open it and use LocalTC from there. Turn it on only on a network you trust. Windows may ask to let LocalTC through its firewall: allow it on private networks.</div></div>
      <div class="panel efbcard wide"><h3>Server</h3>
        <div class="row">${status}<label class="check-row small"><input type="checkbox" id="tb-on" ${st.on ? "checked" : ""}> Tablet server on</label></div>
        ${st.error ? `<div class="small error" translate="no">${esc(st.error)}</div>` : ""}
        ${st.on ? `<div class="row"><span class="small">Open on the tablet:</span> <a translate="no" href="${esc(st.url)}" target="_blank" rel="noopener">${esc(st.url)}</a>
          <button class="btn small" id="tb-copy">Copy</button></div>` : ""}</div>
      <div class="panel efbcard wide"><h3>Aircraft profiles</h3>
        <div class="small muted">The links below kept under a name, such as your aircraft's: click a profile to put them back.</div>
        <div class="row">${st.profiles.map((n) => `<button class="btn small${n === st.profile ? " primary" : ""}" data-tb-profile="${esc(n)}" translate="no">${esc(n)}</button>`).join("")}</div>
        <div class="row"><input type="text" id="tb-profile-name" maxlength="24" size="14" value="${esc(st.profile || "")}" placeholder="Profile name">
        <button class="btn small" id="tb-profile-save">Save as profile</button>
        <button class="btn small" id="tb-profile-delete"${st.profile ? "" : " disabled"}>Delete profile</button></div></div>
      <div class="panel efbcard wide"><h3>Links</h3>
        <div class="small muted">localtc (this app) is always the last one in the bar.</div>
        <div id="tb-links">${st.pages.map(row).join("")}</div>
        <div class="row"><button class="btn small" id="tb-add">Add a link</button>
        <button class="btn small primary" id="tb-save">Save links</button></div></div></div>`;
    const send = async (args, ok) => {
      try { this.tabletDraw(body, await api("tablet", args)); if (ok) toast(ok); } catch (e) { fail(e); }
    };
    const bind = (el) => ($("[data-tb-remove]", el).onclick = () => el.remove());
    $$(".tb-link", body).forEach(bind);
    $("#tb-add").onclick = () => { $("#tb-links").insertAdjacentHTML("beforeend", row()); bind($("#tb-links").lastElementChild); };
    const links = () => $$(".tb-link", body).map((el) => Object.fromEntries($$("[data-tb]", el).map((i) => [i.dataset.tb, i.value.trim()])))
      .filter((p) => p.name || p.address);
    $("#tb-save").onclick = () => send({ pages: links() }, "Saved");
    $("#tb-on").onchange = () => send({ on: $("#tb-on").checked, pages: links() });
    $$("[data-tb-profile]", body).forEach((el) => (el.onclick = () => send({ profile_load: el.dataset.tbProfile }, "Profile loaded")));
    $("#tb-profile-save").onclick = () => send({ pages: links(), profile_save: $("#tb-profile-name").value.trim() }, "Saved");
    $("#tb-profile-delete").onclick = () => send({ profile_delete: st.profile }, "Profile deleted");
    const copy = $("#tb-copy");
    if (copy) copy.onclick = () => navigator.clipboard.writeText(st.url).then(() => toast("Copied"), fail);
  },

  /* --- the cockpit printer (ui/printer_api.py): the OFP, the network's controllers on the route, the ATIS or METAR --- */
  printer: null, printerCfg: null, printerTimer: null, printerSearchTimer: null, proTimer: null,
  /** The "printer" event: the page's state, redrawn where it's showing (its settings' inputs left alone). */
  printerUpdate(state) {
    this.printer = state;
    if ($("#page-efb").classList.contains("active") && this.section === "printer") this.printerParts();
  },
  async render_printer(body) {
    const [state, settings] = await Promise.all([api("printer"), api("settings")]);
    this.printer = state;
    this.printerCfg = settings.settings.printer;
    const c = this.printerCfg;
    const check = (k, label) => `<label class="check-row small"><input type="checkbox" data-pset="${k}" ${c[k] ? "checked" : ""}> ${label}</label>`;
    const num = (k, label, min, max) => `<label class="efbfield"><span>${label}</span><input type="number" data-pset="${k}" min="${min}" max="${max}" value="${esc(c[k])}"></label>`;
    const names = { general: "SID/STAR, route, levels, times", fuel_weights: "Fuel and weights", alternate: "Alternate",
      weather_notam: "Weather and NOTAMs", metar_orig: "Departure METAR", metar_dest: "Arrival METAR",
      metar_altn: "Alternate METAR", airac_check: "AIRAC check" };
    const pro = state.pro || {};
    // Pro, as the SimBrief OFP Print app: the same PC code, server and price (an unlock bought there counts here).
    const proCard = pro.licensed ? "" : `<div class="panel efbcard wide" id="pr-pro"><h3>Cockpit printer Pro (€${esc(pro.price)}, once)</h3>
      <div class="small">Free: ${pro.free_uses} uses each of the OFP printed, the network check and the ATIS/METAR lookup. Pro: those without a limit, the live check in flight (only what changes along the route printed: a controller on or off, a new ATIS) and the arrival's latest weather printed at the descent. One payment, for this PC for good.</div>
      <div class="row"><span class="small">Your PC's code:</span> <b translate="no" id="pr-pro-id">${esc(pro.machine_id)}</b>
        <button class="btn small" id="pr-pro-copy">Copy</button></div>
      <div class="small muted">Before paying, paste your PC's code into the PayPal payment's note: it ties the purchase to this computer.</div>
      <div class="row"><a class="btn small primary" id="pr-pro-pay" href="${esc(pro.pay_url)}" target="_blank" rel="noopener">Pay €${esc(pro.price)} with PayPal</a>
        <button class="btn small" id="pr-pro-check">I've paid: check</button></div>
      <div class="row"><input type="text" id="pr-pro-key" placeholder="Or a key you were sent" spellcheck="false">
        <button class="btn small" id="pr-pro-activate">Activate</button></div>
      <div class="small" id="pr-pro-note"></div></div>`;
    body.innerHTML = `<div class="efbgrid">${proCard}
      <div class="panel efbcard"><h3>OFP</h3><div id="pr-ofp"></div>
        <div class="row"><button class="btn small" id="pr-newflight">New Flight…</button>
        <button class="btn small" id="pr-print-ofp">Print OFP</button></div>
        <div class="small muted">Sections printed</div>
        ${state.sections.map((k) => `<label class="check-row small"><input type="checkbox" data-psection="${k}" ${c.sections[k] ? "checked" : ""}> ${names[k] || k}</label>`).join("")}</div>
      <div class="panel efbcard"><h3>Online network</h3><div id="pr-net"></div>
        <div class="row"><button class="btn small primary" id="pr-check">Check network</button>
        <button class="btn small" id="pr-print-net">Print</button><button class="btn small" id="pr-stop">Stop live check</button></div>
        <div id="pr-monitor" class="small muted"></div></div>
      <div class="panel efbcard"><h3>ATIS / METAR lookup</h3>
        <div class="row"><input type="text" id="pr-icao" maxlength="4" placeholder="ICAO" value="${esc(state.search?.icao || "")}">
        <button class="btn small" id="pr-search">Look up</button><button class="btn small" id="pr-print-search">Print</button></div>
        <div id="pr-search-out"></div></div>
      <div class="panel efbcard wide"><h3>Preview</h3><pre class="raw" id="pr-preview" translate="no"></pre></div>
      <div class="panel efbcard"><h3>Printer</h3>
        <div class="row"><select id="pr-printer"><option value="">${esc(c.printer || "None chosen")}</option></select>
        <button class="btn small" id="pr-list">Find printers</button><button class="btn small" id="pr-test">Test print</button></div>
        <div class="efbform">${num("width", "Characters a line", 16, 64)}
        <label class="efbfield"><span>Font</span><select data-pset="font_size">${[["small", "Small"], ["normal", "Normal"], ["large", "Large"]].map(([v, l]) =>
          `<option value="${v}" ${c.font_size === v ? "selected" : ""}>${l}</option>`).join("")}</select></label></div>
        ${check("recessed", "Printer set into the panel (more paper before the cut)")}${check("auto_print", "Print at once (OFP imported, network checked, airport looked up)")}
        ${check("local_time", "Local times on the OFP")}
        ${check("notamo", "I use Notamo: print the route's NOTAMs in brief (before the flight, the arrival's at the descent)")}</div>
      <div class="panel efbcard"><h3>Live check in flight</h3>
        ${check("live_updates", pro.licensed ? "After the first check, print only what changes" : "After the first check, print only what changes (Pro)")}
        ${check("paper_saver", "Paper saver: print only the ATIS updates, not the controllers'")}
        <div class="efbform">${num("check_interval_min", "Every (minutes)", 5, 60)}</div>
        ${check("departure_atis", "Follow the departure")}<div class="efbform">${num("departure_cutoff_min", "Until STD + (minutes, 45 at most)", 0, 45)}</div>
        ${check("arrival_atis", "Follow the arrival")}<div class="efbform">${num("arrival_lead_min", "From STA − (minutes)", 0, 240)}</div>
        <div class="small muted">The network is the ATC tab's: VATSIM or IVAO hybrid. With Only LocalTC, METARs only.</div></div>
      <div class="panel efbcard"><h3>Printer log</h3><div id="pr-log" class="small" translate="no"></div></div></div>`;
    const save = async (key, value) => {
      try { await api("settings", { settings: { printer: { [key]: value } } }); this.printerCfg[key] = value; this.printerParts(); } catch (e) { fail(e); }
    };
    $$("[data-pset]", body).forEach((el) => (el.onchange = () => {
      const k = el.dataset.pset;
      save(k, el.type === "checkbox" ? el.checked : el.type === "number" ? Number(el.value) : el.value);
    }));
    $$("[data-psection]", body).forEach((el) => (el.onchange = () => save("sections", { ...this.printerCfg.sections, [el.dataset.psection]: el.checked })));
    $("#pr-printer").onchange = () => save("printer", $("#pr-printer").value);
    $("#pr-list").onclick = async () => {
      try {
        const r = await api("printer/printers");
        const chosen = this.printerCfg.printer;
        $("#pr-printer").innerHTML = `<option value="">None chosen</option>` + r.printers.map((n) =>
          `<option value="${esc(n)}" ${n === chosen ? "selected" : ""}>${esc(n)}${n === r.default ? " (default)" : ""}</option>`).join("");
        if (!r.printers.length) toast("No printers found on this PC");
      } catch (e) { fail(e); }
    };
    const showPro = () => $("#pr-pro")?.scrollIntoView({ behavior: "smooth", block: "start" });
    const act = (id, path, args = {}, ok = "") => ($(id).onclick = async () => {
      $(id).disabled = true;
      try { this.printerUpdate(await api(path, args)); if (ok) toast(ok); } catch (e) { fail(e); if (/Pro/.test(e?.message || "")) showPro(); } finally { $(id).disabled = false; }
    });
    if ($("#pr-pro")) {
      const proCheck = async () => {
        try {
          const st = await api("printer/pro/check", {});
          if (st.pro?.licensed) { clearInterval(this.proTimer); toast("Pro unlocked on this PC. Thank you!"); this.render_printer(body); return; }
          this.printerUpdate(st);
        } catch (e) { fail(e); }
      };
      $("#pr-pro-copy").onclick = async () => {
        try { await navigator.clipboard.writeText(pro.machine_id); toast("Copied"); } catch (_) { /* shown: copied by hand */ }
      };
      $("#pr-pro-check").onclick = proCheck;
      $("#pr-pro-pay").addEventListener("click", () => {  // checked by itself every 20 s for 5 minutes after paying
        clearInterval(this.proTimer);
        let tries = 0;
        this.proTimer = setInterval(() => { if (++tries > 15 || this.section !== "printer") clearInterval(this.proTimer); else proCheck(); }, 20000);
      });
      $("#pr-pro-activate").onclick = async () => {
        try { await api("printer/pro/key", { key: $("#pr-pro-key").value.trim() }); toast("Pro unlocked on this PC. Thank you!"); this.render_printer(body); }
        catch (e) { fail(e); }
      };
    }
    $$('[data-pset="live_updates"]', body).forEach((el) => el.addEventListener("click", (e) => {
      if (!pro.licensed && el.checked) { e.preventDefault(); showPro(); }  // Pro: the unlock shown instead
    }));
    $("#pr-newflight").onclick = () => $("#btn-newflight")?.click();  // the plan and its OFP: imported there, once
    act("#pr-print-ofp", "printer/print", {}, "Sent to the printer");
    act("#pr-check", "printer/check");
    act("#pr-print-net", "printer/print_network", {}, "Sent to the printer");
    act("#pr-stop", "printer/monitor", { on: false });
    act("#pr-print-search", "printer/print_search", {}, "Sent to the printer");
    act("#pr-test", "printer/test", {}, "Sent to the printer");
    const search = async (quiet) => {
      const icao = $("#pr-icao")?.value.trim().toUpperCase();
      if (!icao || icao.length !== 4) return;
      try { this.printerUpdate(await api("printer/search", { icao, quiet })); } catch (e) { if (!quiet) fail(e); }
    };
    $("#pr-search").onclick = () => search(false);
    $("#pr-icao").onkeydown = (e) => { if (e.key === "Enter") search(false); };
    clearInterval(this.printerSearchTimer);  // the airport looked up, again every 2 minutes while the page shows
    this.printerSearchTimer = setInterval(() => {
      if (this.section !== "printer" || !$("#page-efb").classList.contains("active")) return clearInterval(this.printerSearchTimer);
      if (this.printer?.search) search(true);
    }, 120000);
    clearInterval(this.printerTimer);
    this.printerTimer = setInterval(() => {
      if (this.section !== "printer" || !$("#pr-monitor")) return clearInterval(this.printerTimer);
      this.printerMonitor();
    }, 1000);
    this.printerParts();
  },
  printerMonitor() {
    const m = this.printer?.monitor;
    const el = $("#pr-monitor");
    if (!el) return;
    if (!m) { el.textContent = this.printerCfg?.live_updates ? "Live check: starts with the first network check" : "Live check off"; return; }
    const left = m.next ? Math.max(0, Math.round(m.next - Date.now() / 1000)) : null;
    el.textContent = left == null ? "Live check: checking now" : `Live check: next in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
  },
  printerParts() {
    const s = this.printer;
    if (!s || !$("#pr-ofp")) return;
    const time = (t) => (t ? `${new Date(t * 1000).toISOString().slice(11, 16)}Z` : "--:--");
    const o = s.ofp;
    $("#pr-ofp").innerHTML = o ? `<div translate="no"><b>${esc(o.callsign)}</b> ${esc(o.origin)} → ${esc(o.destination)}${o.alternate ? ` (${esc(o.alternate)})` : ""} · ${esc(o.aircraft)} ${esc(o.registration)}</div>
      <div class="small muted" translate="no">STD ${time(o.std)} · STA ${time(o.sta)} · FIR ${esc((o.firs || []).join(" "))} · AIRAC ${esc(o.airac || "-")}</div>`
      : `<div class="muted">No OFP yet: it comes with the SimBrief plan you import with New Flight.</div>`;
    if (o && !s.plan_matches) $("#pr-ofp").innerHTML += `<div class="small error">The flight plan isn't this OFP's: import its SimBrief plan with New Flight.</div>`;
    const name = { vatsim: "VATSIM", ivao: "IVAO" }[s.network];
    const entries = (s.coverage || []).map((c) => `<div translate="no">[${esc(c.scope || "-")}] <b>${esc(c.callsign)}</b> ${esc(c.frequency || "-")}</div>`).join("");
    const weather = (s.weather || []).map((w) => `<div class="small"><b translate="no">${esc(w.callsign)}</b> · ${esc(w.source)}</div><pre class="raw" translate="no">${esc(w.text)}</pre>`).join("");
    $("#pr-net").innerHTML = `<div class="small">${name ? `Network: <b>${name}</b> (the ATC tab's)` : "No network on the ATC tab (Only LocalTC): METAR only"}</div>
      ${s.coverage == null ? `<div class="muted small">Not checked yet.</div>` : entries || `<div class="muted small">No controllers on the route.</div>`}
      ${weather}${s.checked_at ? `<div class="small muted">Checked at ${new Date(s.checked_at * 1000).toLocaleTimeString()}</div>` : ""}`;
    const found = s.search?.entry;
    $("#pr-search-out").innerHTML = s.search ? (found ? `<div class="small"><b translate="no">${esc(s.search.icao)}</b> · ${esc(found.source)} · ${new Date(s.search.at * 1000).toLocaleTimeString()}</div>
      <pre class="raw" translate="no">${esc(found.text)}</pre>` : `<div class="muted small">Nothing found for ${esc(s.search.icao)}.</div>`) : "";
    $("#pr-preview").textContent = s.preview || "";
    $("#pr-log").innerHTML = (s.log || []).slice().reverse().map((l) => `<div>${esc(l)}</div>`).join("") || `<span class="muted">Nothing printed yet.</span>`;
    $("#pr-stop").disabled = !s.monitor;
    if ($("#pr-pro-note")) $("#pr-pro-note").textContent = s.pro?.note || "";
    this.printerMonitor();
  },

  /* --- documents --- */
  async render_docs(body) {
    const r = await api("efb/docs");
    body.innerHTML = `<div class="panel efbcard"><h3>Documents</h3>
      <div class="muted small">PDFs, pictures and text files in ${esc(r.folder || "the EFB's documents folder")}.</div>
      ${r.docs.map((d) => `<div class="docrow"><a href="/api/efb/doc?name=${encodeURIComponent(d.name)}" target="_blank">${esc(d.name)}</a>
        <span class="muted small">${(d.size / 1024).toFixed(0)} KB</span></div>`).join("") || `<div class="muted">None yet.</div>`}
      <div class="row"><button class="btn small" id="docs-open" ${r.folder ? "" : "disabled"}>Open the folder</button></div></div>`;
    $("#docs-open").onclick = () => api("efb/docs/open", {}).catch(fail);
  },

  /* --- achievements --- */
  async render_achievements(body) {
    const r = await api("efb/achievements");
    const best = r.bests?.smoothest_landing;
    body.innerHTML = `<div class="panel efbcard"><h3>Achievements · ${r.earned}/${r.total}</h3>
      ${best ? `<div class="small">Smoothest landing: <b>${best.fpm} fpm</b> at ${esc(best.airport)}</div>` : ""}
      <div class="achgrid">${r.achievements.map((a) => `<div class="ach ${a.earned ? "got" : ""}"><b>${esc(a.title)}</b>
        <div class="small">${esc(a.description)}</div>
        ${a.earned ? `<div class="small muted">${esc(a.detail || "")} · ${new Date(a.at * 1000).toLocaleDateString()}</div>`
          : a.progress ? `<div class="bar"><i style="width:${(100 * a.progress[0]) / a.progress[1]}%"></i></div><div class="small muted">${a.progress[0]}/${a.progress[1]}</div>` : ""}</div>`).join("")}</div>
      <div class="muted small">A flight that breaks a rule (an incursion, a takeoff or landing without a clearance, a low altitude alert) earns no flight-quality achievements.</div></div>`;
  },

};
