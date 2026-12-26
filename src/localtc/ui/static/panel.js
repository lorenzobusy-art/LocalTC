/* The sim's toolbar panel (panel.html): the radio log and the radios, from /api/panel each second. Plain old script:
   the sim's own browser (Coherent) is no modern one, so no modules, no arrow functions, no fetch. */
"use strict";

var PanelWords = {};  // English -> the pilot's language (i18n/<code>.json)
var panelLast = -1;  // the last radio line's number (the app's "seq"); -1: none yet
var panelLang = "";
var panelLines = 0;
var panelSize = "";  // the window's size the text was last fitted to ("640x400")

/* The text follows the toolbar window's size: 17px at 520 px wide (the size it was made for), larger or smaller with
   the window, by its height too when it's wide and short. The log starts below the bar, whatever its height. */
var PANEL_BASE_W = 520;
var PANEL_BASE_H = 300;
var PANEL_BASE_PX = 17;

function panelFit() {
  var w = window.innerWidth || document.documentElement.clientWidth || 0;
  var h = window.innerHeight || document.documentElement.clientHeight || 0;
  if (!w || !h) return;
  var size = w + "x" + h;
  if (size !== panelSize) {
    panelSize = size;
    var scale = Math.min(w / PANEL_BASE_W, h / PANEL_BASE_H);
    scale = Math.max(0.6, Math.min(3, scale));
    document.body.style.fontSize = Math.round(PANEL_BASE_PX * scale * 10) / 10 + "px";
  }
  var top = document.getElementById("top");
  var log = document.getElementById("log");
  if (top && log) {
    var below = top.offsetHeight + "px";
    if (log.style.top !== below) log.style.top = below;
  }
}

// The Live Map, as in the app's window (its page with that one view, from this same app), in a tab of its own: loaded
// the first time it's shown, kept while the panel's open.
function panelTab(which) {
  var map = document.getElementById("map"), log = document.getElementById("log");
  document.getElementById("tab-radio").classList.toggle("on", which !== "map");
  document.getElementById("tab-map").classList.toggle("on", which === "map");
  map.style.display = which === "map" ? "block" : "none";
  log.style.display = which === "map" ? "none" : "block";
  if (which === "map" && !map.firstChild) {
    var frame = document.createElement("iframe");
    frame.src = "/?view=map&follow=1";
    map.appendChild(frame);
  }
}

function panelSay(english) {
  return PanelWords[english] || english;
}

function panelGet(path, done, failed) {
  var xhr = new XMLHttpRequest();
  xhr.open("GET", path, true);
  xhr.timeout = 3000;
  xhr.onload = function () {
    if (xhr.status === 200) {
      try { done(JSON.parse(xhr.responseText)); } catch (e) { failed(); }
    } else { failed(); }
  };
  xhr.onerror = failed;
  xhr.ontimeout = failed;
  xhr.send();
}

function panelLanguage(code) {
  if (!code || code === panelLang) return;
  panelLang = code;
  if (code === "en") { PanelWords = {}; panelStatic(); return; }
  panelGet("i18n/" + code + ".json", function (words) { PanelWords = words || {}; panelStatic(); }, function () {});
}

function panelStatic() {
  document.getElementById("tab-radio").textContent = panelSay("Radio");
  document.getElementById("tab-map").textContent = panelSay("Live Map");
  var empty = document.getElementById("empty");
  if (empty) empty.textContent = panelSay(panelLines ? "" : "Waiting for LocalTC on this PC...");
}

function panelWho(line) {
  if (line.kind === "atc") return line.station || "ATC";
  if (line.kind === "chatter") return line.station || "";
  if (line.kind === "pilot") return panelSay("You");
  if (line.kind === "copilot") return panelSay("Copilot");
  if (line.kind === "crew" || line.kind === "intercom") return panelSay("Copilot");
  if (line.kind === "cabin" || line.kind === "ramp") return line.who || "";
  return "";
}

function panelAdd(line) {
  if (line.kind === "readback") return;
  var log = document.getElementById("log");
  var empty = document.getElementById("empty");
  if (empty) empty.parentNode.removeChild(empty);
  var row = document.createElement("div");
  row.className = "line " + (line.kind || "");
  row.setAttribute("translate", "no");
  var who = panelWho(line);
  if (who) {
    var b = document.createElement("span");
    b.className = "who";
    b.textContent = who + ":";
    row.appendChild(b);
  }
  row.appendChild(document.createTextNode(line.summary || line.text || ""));
  var atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  log.appendChild(row);
  panelLines += 1;
  while (log.childNodes.length > 120) log.removeChild(log.firstChild);
  if (atBottom) log.scrollTop = log.scrollHeight;
}

function panelMhz(v) {
  return typeof v === "number" ? v.toFixed(3) : "---.---";
}

function panelPoll() {
  panelGet("/api/panel?after=" + panelLast, function (data) {
    panelLanguage(data.language);
    document.getElementById("com1").textContent = panelMhz(data.com1);
    document.getElementById("com2").textContent = panelMhz(data.com2);
    document.getElementById("state").textContent = data.flying ? "" : panelSay("No flight running");
    var lines = data.radio || [];
    for (var i = 0; i < lines.length; i++) panelAdd(lines[i]);
    if (typeof data.seq === "number") panelLast = data.seq;
    panelFit();  // (also each second: a resize event may not reach a page in the sim's iframe)
    setTimeout(panelPoll, 1000);
  }, function () {
    document.getElementById("state").textContent = panelSay("LocalTC isn't running");
    setTimeout(panelPoll, 3000);
  });
}

window.addEventListener("resize", panelFit);
panelFit();
panelPoll();
