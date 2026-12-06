"use strict";
/* Build 69 (package A6): diagnostics. A plug-in script, loaded before app.js; it adds itself to the registries on window.Trigami.
     1. Settings > Advanced: the "Detailed logging" switch and the "Save a problem report" button (the file list is shown first;
        nothing is sent anywhere; the zip is saved from the page where the person chooses).
     2. Item 75: what a run is doing while it waits ("Waiting on the engine, 34 s"): the `diag_wait` SSE event, shown in the status line.
     3. Item 68: when the Chat page opens, one request that warms a model on the person's own hardware (wake.js calls TrigamiWarmUp).
   Text only through textContent (ctx.h). Tests: tests/js/diag.test.js. */
(function (root) {
  var SHOW_AFTER_S = 5, CAP_S = 1200, TICK_MS = 1000, WARM_GAP_MS = 600000;
  var TOOL_STALE_S = 120;   /* build 86 (item 240): a running command is re-announced about every 30 s; 2 minutes of silence means the label is stale */

  /* ---------- plain words ---------- */
  var TOOL_WORDS = { shell: "Running a command", read_file: "Reading a file", write_file: "Writing a file", list_dir: "Looking at a folder",
    web_search: "Searching the web", fetch_url: "Reading a web page" };
  function whatText(phase, tool) {
    switch (phase) {
      case "reading": return "Reading the earlier conversation";
      case "engine": return "Waiting on the engine";
      case "loading": return "Loading the model";
      case "waking": return "Waiting for the engine to start";
      case "writing": return "Writing the answer";
      case "tool": return TOOL_WORDS[tool] || "Working on a step";
      default: return "";
    }
  }
  /* the line for the status slot; "" when there is nothing to show yet (a quick step is not worth a flicker) */
  function waitText(phase, tool, secs) {
    var what = whatText(phase, tool);
    var s = Math.max(0, Math.floor(Number(secs) || 0));
    if (!what || s < SHOW_AFTER_S || s > CAP_S) return "";
    return what + ", " + (s >= 120 ? Math.floor(s / 60) + " min" : s + " s");
  }
  function sizeText(n) {
    n = Number(n) || 0;
    return n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : n >= 1024 ? Math.round(n / 1024) + " KB" : n + " bytes";
  }

  /* ---------- the live wait (item 75) ---------- */
  var live = { phase: "", tool: "", since: 0, run: "", seen: 0 };
  var timer = null;
  function nowMs() { return Date.now(); }
  function current() {
    if (!live.phase) return "";
    if (live.phase === "tool" && live.seen && nowMs() - live.seen > TOOL_STALE_S * 1000) return "";
    return waitText(live.phase, live.tool, (nowMs() - live.since) / 1000);
  }
  function commandRunning() { return live.phase === "tool" && !(live.seen && nowMs() - live.seen > TOOL_STALE_S * 1000); }
  function clearWait() { live = { phase: "", tool: "", since: 0, run: "", seen: 0 }; paint(); }
  function paint() {
    if (typeof document === "undefined") return;
    var el = document.getElementById("status-extra");
    if (!el) return;
    var t = current();
    if (t || el.getAttribute("data-diag") === "1") {   /* only touch the slot while this script owns what it says */
      el.textContent = t; el.hidden = !t; el.setAttribute("data-diag", t ? "1" : "0");
    }
    if (!live.phase) stop();
  }
  function stop() { if (timer !== null) { clearInterval(timer); timer = null; } }
  function onWait(d) {
    if (!d || typeof d !== "object") return;
    if (!d.phase) { if (!d.run || d.run === live.run || !live.run) { live.phase = ""; live.run = ""; paint(); } return; }
    live = { phase: String(d.phase), tool: String(d.tool || ""), since: nowMs() - Math.max(0, Number(d.elapsed) || 0) * 1000, run: String(d.run || ""), seen: nowMs() };
    paint();
    if (timer === null && typeof setInterval === "function") timer = setInterval(paint, TICK_MS);
  }

  /* ---------- the page registrations ---------- */
  function fileRow(h, f, rid, ctx, viewBox) {
    var open = h("button", { type: "button", cls: "btn small", text: "Look", on: { click: function () {
      ctx.api("GET", "/api/diag/report/view?id=" + encodeURIComponent(rid) + "&name=" + encodeURIComponent(f.name)).then(function (r) {
        viewBox.textContent = ""; viewBox.appendChild(h("h4", { text: f.name })); viewBox.appendChild(h("pre", { cls: "diag-view", text: String(r.text || "") })); viewBox.hidden = false;
      }).catch(function (e) { ctx.toast((e && e.message) || "Could not show that file", true); });
    } } });
    return h("div", { cls: "setting-row" }, h("span", { cls: "lab" }, h("strong", { text: f.name }), h("span", { cls: "hint", text: " " + sizeText(f.bytes) + ". " + (f.what || "") })), open);
  }

  function saveZip(rid, ctx) {
    var tok = (document.querySelector('meta[name="sh-token"]') || {}).content || "";
    return fetch("/api/diag/report/file?id=" + encodeURIComponent(rid), { credentials: "same-origin", headers: { "X-Trigami-Token": tok } }).then(function (res) {
      if (!res.ok) throw new Error("That report is no longer ready. Prepare it again.");
      return res.blob();
    }).then(function (blob) {
      var url = URL.createObjectURL(blob), a = document.createElement("a");
      a.href = url; a.download = "trigami-problem-report.zip";
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      ctx.toast("Report saved. Nothing was sent anywhere.");
    });
  }

  function renderSection(body, ctx) {
    var h = ctx.h;
    var box = h("section", { cls: "panel", attrs: { "data-setting": "advanced.detailed_logging" } }, h("div", { cls: "panel-head" }, h("h2", { text: "Detailed logging and problem report" })));
    var cb = h("input", { type: "checkbox" });
    var status = h("p", { cls: "hint" });
    box.appendChild(h("div", { cls: "setting-row" }, h("span", { cls: "lab", text: "Detailed logging" }),
      h("label", { cls: "switch" }, cb, h("span", { cls: "track" }), h("span", { cls: "sr-only", text: "Detailed logging" }))));
    box.appendChild(h("p", { cls: "hint", text: "Off by default. When on, Trigami writes more detail to a file on this computer: each model call and how long it took, each tool or command it ran, and errors. It never writes your Memory notes, passwords, keys or tokens. The file is small and old parts are dropped." }));
    box.appendChild(status);
    function show(s) { cb.checked = !!s.detailed_logging; status.textContent = s.detailed_logging ? "On. The log holds " + sizeText(s.log_bytes) + "." : (s.log_bytes ? "Off. An older log of " + sizeText(s.log_bytes) + " is kept." : "Off."); }
    ctx.api("GET", "/api/diag/state").then(show).catch(function () { status.textContent = ""; });
    cb.addEventListener("change", function () {
      ctx.api("POST", "/api/diag/logging", { on: cb.checked }).then(function (s) { show(s); ctx.toast(s.detailed_logging ? "Detailed logging is on" : "Detailed logging is off"); })
        .catch(function (e) { cb.checked = !cb.checked; ctx.toast((e && e.message) || "Could not change that", true); });
    });
    var list = h("div"), view = h("div"); view.hidden = true;
    var prep = h("button", { type: "button", cls: "btn", text: "Save a problem report", on: { click: function () {
      prep.disabled = true;
      ctx.api("POST", "/api/diag/report/prepare", {}).then(function (r) {
        list.textContent = ""; view.hidden = true;
        list.appendChild(h("p", { text: "This is what the report contains. Nothing has been sent, and nothing leaves this computer unless you send the file yourself." }));
        (r.files || []).forEach(function (f) { list.appendChild(fileRow(h, f, r.id, ctx, view)); });
        list.appendChild(h("p", { cls: "hint", text: "Passwords, keys and tokens are removed. Memory notes, chats, lessons, skills and your files are never included. Total " + sizeText(r.total_bytes) + "." }));
        var save = h("button", { type: "button", cls: "btn primary", text: "Save the file", on: { click: function () {
          save.disabled = true;
          saveZip(r.id, ctx).catch(function (e) { ctx.toast((e && e.message) || "Could not save the report", true); }).then(function () { save.disabled = false; });
        } } });
        var cancel = h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { list.textContent = ""; view.hidden = true; } } });
        list.appendChild(h("div", { cls: "row" }, save, cancel));
      }).catch(function (e) { ctx.toast((e && e.message) || "Could not make the report", true); }).then(function () { prep.disabled = false; });
    } } });
    box.appendChild(h("div", { cls: "row" }, prep));
    box.appendChild(list); box.appendChild(view);
    body.appendChild(box);
  }

  /* ---------- the warm-up (item 68) ---------- */
  var lastWarm = -1e15;
  function warmUp() {
    if (typeof fetch !== "function" || typeof document === "undefined") return false;
    var t = nowMs();
    if (t - lastWarm < WARM_GAP_MS) return false;   /* the server also allows one per idle period; this keeps the page quiet */
    lastWarm = t;
    var tok = (document.querySelector('meta[name="sh-token"]') || {}).content || "";
    try {
      fetch("/api/diag/warm", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-Trigami-Token": tok }, body: "{}" })
        .catch(function () { /* a warm-up is a convenience */ });
    } catch (e) { return false; }
    return true;
  }

  var api = { whatText: whatText, waitText: waitText, sizeText: sizeText, onWait: onWait, clearWait: clearWait, commandRunning: commandRunning, current: current, warmUp: warmUp,
    _state: function () { return live; }, _reset: function () { live = { phase: "", tool: "", since: 0, run: "", seen: 0 }; lastWarm = -1e15; stop(); } };

  if (typeof window !== "undefined") {
    var T = root.Trigami = root.Trigami || {};
    ["settingsSections", "cardFooter", "composerMenu", "statusLine"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    if (!T.sse || typeof T.sse !== "object") T.sse = {};
    T.settingsSections.push({ tab: "advanced", id: "diag", render: renderSection });
    T.statusLine.push(function () { return current(); });
    T.sse.diag_wait = function (d) { onWait(d); };
    root.TrigamiWarmUp = warmUp;
    root.TrigamiDiag = api;
  }
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
