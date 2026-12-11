/* The tablet's remote (ui/tablet.py): asks LocalTC once a second, sends what's pressed. */
"use strict";

const $ = (id) => document.getElementById(id);
let state = null;
let lastLine = -1;
let held = null;  // the transmit button down: its "still held" timer

async function api(name, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-LocalTC-Remote": "1" }, body: JSON.stringify(body),
  };
  const response = await fetch("api/" + name, { cache: "no-store", signal: AbortSignal.timeout(15000), ...options });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Errore " + response.status);
  return data;
}

let noticeUntil = 0;
function notice(text, bad) {
  noticeUntil = Date.now() + 5000;
  $("status").textContent = text;
  $("status").className = bad ? "bad" : "";
}

async function send(name, body) {
  try {
    const answer = await api(name, body);
    refresh();
    return answer;
  } catch (e) {
    notice(e.message, true);
    return null;
  }
}

const mhz = (v) => (typeof v === "number" ? v.toFixed(3) : "---.---");

function chips(box, key, items, label) {
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.textContent = "";
  for (const item of items) {
    const b = document.createElement("button");
    const [small, text, press] = label(item);
    if (small) b.appendChild(Object.assign(document.createElement("small"), { textContent: small }));
    b.appendChild(document.createTextNode(text));
    b.onclick = press;
    box.appendChild(b);
  }
}

function render(s) {
  const f = s.flight || {};
  const flying = s.flying;
  if (Date.now() > noticeUntil) {
    const route = f.origin || f.destination ? `${f.origin || "----"} → ${f.destination || "----"}` : "";
    $("status").textContent = flying ? [f.callsign, route, f.phase_label].filter(Boolean).join(" · ") : s.detail || "Nessun volo";
    $("status").className = s.status === "error" ? "bad" : "";
  }
  $("flight").disabled = false;
  $("flight").textContent = flying ? "Ferma volo" : "Avvia volo";
  for (const n of [1, 2]) {
    $("com" + n).querySelector("span").textContent = mhz(s["com" + n]);
    $("com" + n).classList.toggle("on", (s.tx === 2 ? 2 : 1) === n);
    $("com" + n).disabled = !flying;
  }
  let next = "—";
  if (f.pending && (f.pending.required || []).length) next = "Readback: " + Object.values(f.pending.expected).join(", ");
  else if (f.expected) next = `Contatta ${f.expected.station} ${mhz(f.expected.mhz)}`;
  else if (f.tuned) next = "Con " + f.tuned.station;
  $("next").textContent = next;
  $("info").textContent = [
    f.squawk && "Squawk " + f.squawk, f.altitude_ft && f.altitude_ft + " ft",
    (f.approach && "Appr " + f.approach) || (f.runway && "Pista " + f.runway), f.atis && "ATIS " + f.atis,
    f.taxi && "Taxi " + f.taxi, f.ete && `${f.ete.nm} nm, ${f.ete.min} min`,
  ].filter(Boolean).join("  ·  ");
  $("readback").disabled = !flying || !f.readback;
  $("readback").classList.toggle("alert", !!f.readback);
  $("tune").disabled = !flying;
  $("ptt").disabled = !flying || !s.voice;
  $("send-atc").disabled = !flying;
  $("send-crew").disabled = !flying || !s.crew;
  $("copilot").disabled = $("mute").disabled = false;
  $("copilot").classList.toggle("on", s.copilot);
  $("mute").classList.toggle("on", !s.muted);
  $("mute").textContent = s.muted ? "Audio ATC: muto" : "Audio ATC";

  const freqs = flying ? (s.airport && s.airport.frequencies) || [] : [];
  chips($("freqs"), JSON.stringify(freqs), freqs, (q) => [q.label, mhz(q.mhz),
    () => send("radio/tune", { mhz: q.mhz, radio: state.tx === 2 ? 2 : 1 })]);
  const d = (flying && f.directs) || {};
  const fixes = d.pending && !(d.fixes || []).includes(d.pending) ? [d.pending, ...(d.fixes || [])] : d.fixes || [];
  chips($("directs"), fixes.join() + "|" + d.pending, fixes, (fix) => {
    const back = fix === d.pending;
    const callsign = f.callsign_radio || f.callsign || "";
    const text = back ? [`Direct ${fix}`, callsign].filter(Boolean).join(", ")
      : (callsign ? callsign + ", " : "") + "request direct to " + fix;
    return [back ? "" : "DCT", back ? fix + " ✓" : fix, () => send("radio/say", { text })];
  });
}

const WHO = { atc: "ATC", pilot: "Tu", copilot: "Copilota", crew: "Copilota", intercom: "Copilota" };

function addLine(line) {
  if (line.kind === "readback") return;
  const log = $("log");
  const row = document.createElement("div");
  row.className = "line " + (line.kind || "");
  const who = line.station || WHO[line.kind] || line.who || "";
  if (who) row.appendChild(Object.assign(document.createElement("span"), { className: "who", textContent: who + ":" }));
  row.appendChild(document.createTextNode(line.summary || line.text || ""));
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  log.appendChild(row);
  while (log.childNodes.length > 120) log.removeChild(log.firstChild);
  if (atBottom) log.scrollTop = log.scrollHeight;
}

async function refresh() {
  state = await api("state");
  render(state);
}

async function poll() {
  let wait = 1000;
  try {
    await refresh();
    const radio = await api("panel?after=" + lastLine);
    if (radio.seq < lastLine) lastLine = -1;  // LocalTC restarted: its lines are numbered from the start again
    else {
      radio.radio.forEach(addLine);
      lastLine = radio.seq;
    }
  } catch (e) {
    $("status").textContent = "LocalTC non risponde";
    $("status").className = "bad";
    document.querySelectorAll("button").forEach((b) => (b.disabled = true));
    delete $("freqs").dataset.key;  // drawn again, enabled, once it answers
    delete $("directs").dataset.key;
    wait = 3000;
  }
  setTimeout(poll, wait);
}

$("flight").onclick = () => {
  if (state.flying && !confirm("Fermare il volo?")) return;
  $("flight").disabled = true;
  send(state.flying ? "flight/stop" : "flight/start", {});
};
for (const n of [1, 2]) $("com" + n).onclick = () => send("radio/select", { radio: n });
$("readback").onclick = () => send("radio/silent_readback", {});
$("tune").onclick = async () => {
  const r = await send("radio/copilot_tune", { mode: "swap" });
  if (r) notice(r.done ? "Copilota: " + r.done : "Nessuna nuova frequenza da impostare");
};
$("copilot").onclick = () => send("radio/copilot", { on: !state.copilot });
$("mute").onclick = () => send("radio/mute", { muted: !state.muted });

function release() {
  if (!held) return;
  clearInterval(held);
  held = null;
  $("ptt").classList.remove("down");
  send("radio/ptt", { down: false });
}
$("ptt").onpointerdown = (e) => {
  if (held || $("ptt").disabled) return;
  e.preventDefault();
  $("ptt").setPointerCapture(e.pointerId);
  $("ptt").classList.add("down");
  held = setInterval(() => send("radio/ptt", { down: true }), 1000);
  send("radio/ptt", { down: true });
};
$("ptt").onpointerup = $("ptt").onpointercancel = $("ptt").onlostpointercapture = release;
$("ptt").oncontextmenu = (e) => e.preventDefault();  // a long press on a tablet
document.addEventListener("visibilitychange", () => document.hidden && release());

async function say(name) {
  const text = $("text").value.trim();
  if (text && (await send(name, { text }))) $("text").value = "";
}
$("say").onsubmit = (e) => { e.preventDefault(); say("radio/say"); };
$("send-crew").onclick = () => say("radio/crew");

poll();
