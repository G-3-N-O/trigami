/* runfiles.js: files a run made and a plain Files list for the project (build 73, item 135).
   1. Under an answer: each file the run made or changed, with its full path, a Download link and (PDF and pictures only) Open.
   2. A "Files" button near the project name opens a small list of the project's files, newest first, each with Download.
   Every word from the server reaches the page through textContent. The links are plain GET links: the page's own sign-in cookie is
   sent with them. A broken request just shows a short sentence. */
(function (root) {
  "use strict";

  var OPEN_TYPES = /\.(pdf|png|jpe?g|gif|webp)$/i;

  function sizeLabel(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + " KB";
    if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(n < 10 * 1024 * 1024 ? 1 : 0) + " MB";
    return (n / (1024 * 1024 * 1024)).toFixed(1) + " GB";
  }

  /* Open (a new tab) is offered for a PDF or a picture only; the server enforces the same list. */
  function canOpen(path) { return OPEN_TYPES.test(String(path || "")); }

  /* `project` (build 76, item 142 c): the id of the project the run belonged to, so the link still works after a project switch.
     The server only accepts the id of a registered project and runs every file check against that project's folder. */
  function url(path, inline, project) {
    return "/api/files/download?path=" + encodeURIComponent(String(path || "")) + (inline ? "&inline=1" : "")
      + (project && /^[0-9a-f]{12}$/.test(String(project)) ? "&project=" + String(project) : "");
  }

  /* The full path as the person knows it: the project folder, then the file, with the folder's own kind of slash. */
  function fullPath(rootDir, path) {
    var r = String(rootDir || ""), p = String(path || "");
    if (!r) return p;
    var back = r.indexOf("\\") >= 0 && r.indexOf("/") < 0;
    var tail = back ? p.replace(/\//g, "\\") : p;
    return r.replace(/[\\/]+$/, "") + (back ? "\\" : "/") + tail;
  }

  function when(mtime) {
    var t = Number(mtime);
    if (!t) return "";
    try { return new Date(t * 1000).toLocaleString(); } catch (e) { return ""; }
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function link(text, href, open) {
    var a = el("a", "link", text);
    a.setAttribute("href", href);
    if (open) { a.setAttribute("target", "_blank"); a.setAttribute("rel", "noopener noreferrer"); }
    else a.setAttribute("download", "");
    return a;
  }

  /* `delta` (build 85, item 233): { add, rem } lines this run added and removed in the file, shown as "+10 -15" before the size. */
  function fileRow(f, rootDir, showPath, project, delta) {
    var line = el("div", "row");
    line.setAttribute("data-file", String(f.path || ""));
    var name = el("span", "", showPath ? fullPath(rootDir, f.path) : String(f.name || f.path || ""));
    name.title = fullPath(rootDir, f.path);
    line.appendChild(name);
    var dl = delta && typeof delta.add === "number" && typeof delta.rem === "number" ? " +" + delta.add + " -" + delta.rem + "," : "";
    line.appendChild(el("span", "hint", dl + " " + sizeLabel(f.size) + (f.mtime ? ", " + when(f.mtime) : "") + " "));
    line.appendChild(link("Download", url(f.path, false, project), false));
    if (canOpen(f.path)) { line.appendChild(document.createTextNode(" ")); line.appendChild(link("Open", url(f.path, true, project), true)); }
    return line;
  }

  /* The block under an answer, from the run's `files` ({root, items, more}); null when there is nothing to show. */
  function node(files, deltas) {
    if (!files || !Array.isArray(files.items) || !files.items.length) return null;
    var box = el("div", "run-files");
    box.setAttribute("data-run-files", "1");
    box.appendChild(el("p", "hint", files.items.length === 1 ? "File this task made or changed:" : "Files this task made or changed:"));
    files.items.forEach(function (f) { box.appendChild(fileRow(f, files.root, true, files.project, deltas && deltas[f.path])); });
    if (files.more > 0) box.appendChild(el("p", "hint", "and " + files.more + " more. Open the Files list to see them."));
    return box;
  }

  function paintList(panel, data, err) {
    panel.textContent = "";
    if (err) { panel.appendChild(el("p", "hint", "Could not read the files.")); return; }
    var items = (data && data.items) || [];
    var none = (data && typeof data.message === "string" && data.message) || "No files in this project yet.";
    panel.appendChild(el("p", "hint", items.length ? "Files in this project, newest first (" + fullPath(data.root, "") + "):" : none));
    items.forEach(function (f) { panel.appendChild(fileRow(f, data.root, false)); });
    if (data && data.more > 0) panel.appendChild(el("p", "hint", "Only the newest are shown."));
  }

  /* ---- build 81 (1.18.0): the live line and list while a run works ----
     `live` is the server's "files_live" event: {count, bytes, grew_bytes, recent_bytes, last_change, now, items: [{path, size, lines, grew,
     changed}], capped}. Times are epoch seconds. Everything below is plain numbers and names; words reach the page through textContent. */
  var QUIET_SECS = 180;       // "No file changes for N min" from here on
  var JUST_SECS = 10;         // a file changed this recently gets the "just changed" mark

  /* One decimal for KB and MB ("12.3 KB"), used in the live line and list. */
  function sizeLabel1(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
    return (n / (1024 * 1024 * 1024)).toFixed(1) + " GB";
  }

  /* Growth since the run started: "new" for a file that did not exist, "+12.3 KB" or "-1.0 KB", "" when it is the same size. */
  function growthLabel(item) {
    var grew = Number(item && item.grew) || 0, size = Number(item && item.size) || 0;
    if (grew === 0) return "";
    if (grew === size) return "new";
    return (grew > 0 ? "+" : "-") + sizeLabel1(Math.abs(grew));
  }

  function lineLabel(item) {
    var n = item && item.lines;
    if (typeof n !== "number" || !isFinite(n) || n < 0) return "";
    return n.toLocaleString("en-US") + (n === 1 ? " line" : " lines");
  }

  function justChanged(item, nowSec) {
    var age = Number(nowSec) - (Number(item && item.changed) || 0);
    return age >= -2 && age <= JUST_SECS;
  }

  /* Most recently changed first; ties by name. Returns a new array. */
  function sortLive(items) {
    return (Array.isArray(items) ? items.slice() : []).sort(function (a, b) {
      var d = (Number(b && b.changed) || 0) - (Number(a && a.changed) || 0);
      if (d) return d;
      var x = String(a && a.path || ""), y = String(b && b.path || "");
      return x < y ? -1 : x > y ? 1 : 0;
    });
  }

  /* Whole minutes with no file change. The clock starts at the last change on disk, or at the start of the run when nothing changed yet. */
  function quietMinutes(live, nowSec, startSec) {
    var base = Math.max(Number(live && live.last_change) || 0, Number(startSec) || 0);
    if (!base) return 0;
    var idle = Number(nowSec) - base;
    return idle >= QUIET_SECS ? Math.floor(idle / 60) : 0;
  }

  /* A phone is the width where the progress line is cramped (the same 600 px the stylesheet uses to hide the model name while a task works). */
  var PHONE_QUERY = "(max-width: 600px)";
  function isPhone() {
    try { return !!(typeof window !== "undefined" && window.matchMedia && window.matchMedia(PHONE_QUERY).matches); } catch (e) { return false; }
  }

  /* The one compact line, {text, full, quiet}. `full` is always the long wording (screen readers, the Files panel); `text` is what the page
     shows: the same as `full`, except on a phone (phone === true, or left out and the screen is 600 px wide or less), where it is shorter.
       "Files: 10 changed, 121 KB (+25 KB in the last 5 min)"   phone: "Files: 10 · 121 KB · +25 KB / 5 min"
       "Files: 10 changed, 121 KB. No file changes for 6 min"   phone: "Files: 10 · 121 KB. No changes for 6 min"   (the run is still working and nothing was written for 3 minutes or more)
       "No file changes for 6 min"                               phone: "No changes for 6 min"   (nothing has changed at all since the run began) */
  function liveLine(live, nowSec, startSec, phone, cmdRunning) {
    var count = Number(live && live.count) || 0;
    var quiet = cmdRunning ? 0 : quietMinutes(live, nowSec, startSec);   /* build 86: a command that is still running is not "no changes" (the list only updates when a step ends) */
    var small = phone === undefined ? isPhone() : !!phone;
    var size = count > 0 ? sizeLabel1(live.bytes) : "";
    var head = count > 0 ? "Files: " + count + " changed, " + size : "";
    var shortHead = count > 0 ? "Files: " + count + " · " + size : "";
    if (quiet > 0) {
      var q = { text: "", full: (head ? head + ". " : "") + "No file changes for " + quiet + " min", quiet: true };
      q.text = small ? (shortHead ? shortHead + ". " : "") + "No changes for " + quiet + " min" : q.full;
      return q;
    }
    if (!head) return { text: "", full: "", quiet: false };
    var recent = Number(live.recent_bytes) || 0;
    var full = head + (recent > 0 ? " (+" + sizeLabel1(recent) + " in the last 5 min)" : "");
    var short = shortHead + (recent > 0 ? " · +" + sizeLabel1(recent) + " / 5 min" : "");
    return { text: small ? short : full, full: full, quiet: false };
  }

  /* Build 86 (item 241 c): one plain line when an output file passes about 1 GB ("big" in the server's event: [{path, size}]); "" otherwise. */
  function bigWarning(live) {
    var big = live && Array.isArray(live.big) ? live.big : [];
    if (!big.length) return "";
    var f = big[0], more = big.length > 1 ? " and " + (big.length - 1) + " more" : "";
    return "Large file: " + String(f.path || "") + " is " + sizeLabel1(f.size) + more + ". Check that this is meant to be so big.";
  }

  function liveRow(f, nowSec) {
    var line = el("div", "row live-file");
    line.setAttribute("data-file", String(f.path || ""));
    var name = el("span", "live-file-name", String(f.path || ""));
    name.title = String(f.path || "");
    line.appendChild(name);
    var bits = [sizeLabel1(f.size)], ln = lineLabel(f), gr = f && f.data ? "" : growthLabel(f);   /* a data file's growth is not shown as progress */
    if (f && f.data) bits.push("data");
    if (ln) bits.push(ln);
    if (gr) bits.push(gr);
    line.appendChild(el("span", "hint live-file-info", " " + bits.join(", ") + " "));
    if (justChanged(f, nowSec)) line.appendChild(el("span", "chip live-just", "just changed"));
    return line;
  }

  /* Paint the live list into the shared Files panel. The repaint is skipped when nothing on it would look different, so a list the person
     is scrolling or selecting is left alone. */
  function paintLive(panel, live, nowSec, startSec) {
    var items = sortLive(live && live.items);
    var summary = liveLine(live, nowSec, startSec, false).text;
    var sig = [summary, items.map(function (f) { return [f.path, f.size, f.lines, f.grew, justChanged(f, nowSec) ? 1 : 0].join(":"); }).join("|"),
      live && live.count, live && live.capped ? 1 : 0].join("#");
    if (panel._sig === sig) return;
    panel._sig = sig;
    panel.textContent = "";
    panel.appendChild(el("p", "hint", items.length ? "Files this task is making or changing, newest first:" : "No file has been made or changed yet."));
    if (summary) panel.appendChild(el("p", "hint live-files-sum", summary));
    items.forEach(function (f) { panel.appendChild(liveRow(f, nowSec)); });
    var total = Number(live && live.count) || 0;
    if (total > items.length) panel.appendChild(el("p", "hint", "and " + (total - items.length) + " more."));
    else if (live && live.capped) panel.appendChild(el("p", "hint", "Only the most recently changed files are followed."));
  }

  /* The one Files panel (created on first use, just under the project bar). It shows either the project's files (the Files button) or,
     while a run works, the files that run is making (the live line, data-live="1"). */
  function ensurePanel(doc) {
    var panel = doc.getElementById("files-panel");
    if (!panel) {
      var btn = doc.getElementById("btn-files");
      if (!btn) return null;
      panel = el("div", "panel files-panel");
      panel.id = "files-panel";
      panel.hidden = true;
      var head = btn.parentNode;
      if (head && head.parentNode) head.parentNode.insertBefore(panel, head.nextSibling);
    }
    return panel;
  }

  function attach(doc) {
    var btn = doc.getElementById("btn-files");
    if (!btn) return;
    var panel = ensurePanel(doc);
    btn.addEventListener("click", function () {
      if (!panel.hidden) { panel.hidden = true; panel.removeAttribute("data-live"); btn.setAttribute("aria-expanded", "false"); return; }
      panel.removeAttribute("data-live"); panel._sig = "";
      panel.hidden = false; btn.setAttribute("aria-expanded", "true");
      panel.textContent = "Reading the files...";
      fetch("/api/files/list", { credentials: "same-origin" })
        .then(function (r) { if (!r.ok) throw new Error("status"); return r.json(); })
        .then(function (d) { if (!panel.hasAttribute("data-live")) paintList(panel, d, false); })
        .catch(function () { if (!panel.hasAttribute("data-live")) paintList(panel, null, true); });
    });
  }

  var api = { sizeLabel: sizeLabel, canOpen: canOpen, url: url, fullPath: fullPath, node: node, fileRow: fileRow, paintList: paintList, attach: attach,
    sizeLabel1: sizeLabel1, growthLabel: growthLabel, lineLabel: lineLabel, justChanged: justChanged, sortLive: sortLive, quietMinutes: quietMinutes,
    liveLine: liveLine, bigWarning: bigWarning, liveRow: liveRow, paintLive: paintLive, ensurePanel: ensurePanel, QUIET_SECS: QUIET_SECS, JUST_SECS: JUST_SECS };

  if (typeof window !== "undefined") {
    root.TrigamiRunFiles = api;
    if (typeof document !== "undefined") {
      if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { attach(document); });
      else attach(document);
    }
  }
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
