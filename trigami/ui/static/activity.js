"use strict";
/* Live work and chat helpers (build 36): pure logic plus small DOM builders, no network, no markup strings
   (text only through textContent, attributes through setAttribute).
   - hideEnvelopes(): a constrained model's reply text IS a JSON envelope ({"tool":..,"args":..}); the tool card
     already shows it, so it never prints as prose. Real prose around it is kept.
   - describe(): one plain-language line per tool step (the Simple view), built from templates, no model calls.
   - renderChecklist(): the compact plan checklist for the fixed top of the Advanced panel.
   - createPrefs(): the per-viewer settings (Simple or Detailed, follow new steps), remembered in localStorage. */
(function (root) {
  var KEY_MODE = "trigami.live.mode";
  var KEY_FOLLOW = "trigami.live.follow";
  var WARN_RE = /history is within \d+% of the model's input budget/i;

  /* ---------------- envelope detection ---------------- */
  var ENV_START = /\{\s*"(?:tool|tool_calls)"\s*:/;

  /* End index (exclusive) of the JSON object that starts at text[start], string-aware; -1 when it is not finished yet. */
  function objectEnd(text, start) {
    var depth = 0, inStr = false, esc = false;
    for (var i = start; i < text.length; i++) {
      var c = text.charAt(i);
      if (inStr) {
        if (esc) esc = false;
        else if (c === "\\") esc = true;
        else if (c === '"') inStr = false;
      } else if (c === '"') inStr = true;
      else if (c === "{") depth++;
      else if (c === "}") { depth--; if (depth === 0) return i + 1; }
    }
    return -1;
  }

  function isEnvelope(obj) {
    if (!obj || typeof obj !== "object") return false;
    if (typeof obj.tool === "string") return true;
    return Array.isArray(obj.tool_calls);
  }

  function countOf(s, ch) { var n = 0; for (var i = 0; i < s.length; i++) if (s.charAt(i) === ch) n++; return n; }

  /* The text a reader should see: { text, hidden }. hidden is true when something envelope-shaped was removed
     (including a half-streamed envelope or the tail of one). */
  function hideEnvelopes(text, envelope) {
    text = String(text == null ? "" : text);
    // The backend marks it (a delta of a constrained reply: true; a model event: "call", "final" or "" with the text
    // already reduced to prose): trust that and skip the guessing below, which is only for events without the field.
    if (envelope === true) return { text: "", hidden: true };
    if (typeof envelope === "string") return { text: text.trim(), hidden: envelope === "call" };
    var out = "", hidden = false, i = 0, guard = 0;
    while (i < text.length && guard++ < 50) {
      var rest = text.slice(i), m = ENV_START.exec(rest);
      if (!m) { out += rest; i = text.length; break; }
      var start = i + m.index;
      out += text.slice(i, start);
      var end = objectEnd(text, start);
      if (end < 0) { hidden = true; i = text.length; break; }       // still streaming in
      var chunk = text.slice(start, end), obj = null;
      try { obj = JSON.parse(chunk); } catch (e) { obj = null; }
      if (isEnvelope(obj)) hidden = true; else out += chunk;
      i = end;
    }
    if (hidden) {
      out = out.replace(/```[a-zA-Z]*\s*```/g, "").replace(/```[a-zA-Z]*\s*$/, "");
      return { text: out.trim(), hidden: true };
    }
    var t = out.trim();
    // the first characters of an envelope still arriving: wait, do not flash a brace
    var compact = t.replace(/\s+/g, "");
    if (compact && compact.charAt(0) === "{" && compact.length <= 14 && ('{"tool"'.indexOf(compact) === 0 || '{"tool_calls"'.indexOf(compact) === 0)) return { text: "", hidden: true };
    // only the tail of an envelope: it closes braces it never opened, ending the way a JSON string does
    if (t && /"\s*\}\s*\}\s*\]?\s*\}?\s*$/.test(t) && countOf(t, "}") > countOf(t, "{")) {
      var nl = t.lastIndexOf("\n");
      return { text: nl >= 0 ? t.slice(0, nl).trim() : "", hidden: true };
    }
    return { text: t, hidden: false };
  }

  /* The context warning and the raw bookkeeping lines are never shown. */
  function isBudgetWarning(msg) { return WARN_RE.test(String(msg || "")); }

  /* ---------------- plain-language lines ---------------- */
  function clip(s, n) { s = String(s == null ? "" : s).replace(/\s+/g, " ").trim(); return s.length > n ? s.slice(0, n - 1).trimEnd() + "…" : s; }

  function formatSize(bytes) {
    var n = Number(bytes);
    if (!isFinite(n) || n < 0) return "";
    if (n < 1024) return n + (n === 1 ? " byte" : " bytes");
    if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
    var mb = n / (1024 * 1024);
    return (mb < 10 ? mb.toFixed(1) : String(Math.round(mb))) + " MB";
  }

  function textOf(v) {
    if (v == null) return "";
    if (typeof v === "string") return v;
    try { return JSON.stringify(v); } catch (e) { return String(v); }
  }
  function byteLen(s) {
    if (typeof Buffer !== "undefined") return Buffer.byteLength(s, "utf8");
    if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(s).length;
    return s.length;
  }
  function baseName(p) { p = String(p || "").replace(/\\/g, "/"); var parts = p.split("/").filter(Boolean); return parts.length ? parts[parts.length - 1] : p; }
  function hostOf(u) {
    var m = /^[a-z][a-z0-9+.-]*:\/\/([^\/?#:]+)/i.exec(String(u || ""));
    return m ? m[1].replace(/^www\./i, "") : clip(u, 40);
  }
  function pageTitle(out) {
    var m = /<title[^>]*>([^<]{1,200})<\/title>/i.exec(out) || /^\s*title:\s*(.{1,160})$/im.exec(out);
    return m ? clip(m[1], 80) : "";
  }
  function listOf(names) {
    if (names.length <= 4) return names.join(", ");
    return names.slice(0, 4).join(", ") + " and " + (names.length - 4) + " more";
  }
  function sizeInOutput(out, re) {
    var m = re.exec(out);
    if (!m) return "";
    var v = Number(m[1]), unit = m[2].toUpperCase();
    if (!isFinite(v)) return "";
    return (v < 10 && unit === "MB" ? v.toFixed(1) : String(Math.round(v))) + " " + unit;
  }

  var TEST_RE = /(^|[\s;&|(])(pytest|py\.test|tox|nose2|jest|vitest|mocha|ctest)(\s|$)|\bunittest\b|\b(cargo|go|dotnet) test\b|\b(npm|yarn|pnpm)( run)? test\b|\bnode\s+--test\b/i;
  var BUILD_RE = /\b(pyinstaller|nuitka|msbuild)\b|\bdotnet\s+(build|publish)\b|\b(npm|yarn|pnpm)\s+(run\s+)?build\b|\bcargo\s+build\b|\bgo\s+build\b|\bcmake\s+--build\b|\bgradle\w*\s+build\b/i;
  var PIP_RE = /(?:^|[\s;&|(])(?:pip3?|python[\d.]*\s+-m\s+pip|py\s+-m\s+pip|uv\s+pip)\s+install\b/i;

  function pipPackages(cmd) {
    var after = cmd.slice(cmd.search(/\binstall\b/i) + 7).split(/&&|\|\||;|\||>|2>/)[0];
    var toks = after.trim().split(/\s+/).filter(Boolean), names = [], req = false;
    for (var i = 0; i < toks.length; i++) {
      var t = toks[i];
      if (/^(-r|--requirement|-c|--constraint|-e|--editable|-i|--index-url|--extra-index-url|-f|--find-links|--target|-t)$/.test(t)) { if (/^(-r|--requirement)$/.test(t)) req = true; i++; continue; }
      if (t.charAt(0) === "-") continue;
      t = t.replace(/^["']|["']$/g, "").replace(/\[.*?\]/g, "").split(/[=<>!~;]/)[0];
      if (t) names.push(t);
    }
    return { names: names, req: req };
  }

  function testSummary(out) {
    var failed = 0, passed = 0, m;
    /* The runner's summary is the LAST count in the output: an earlier "400 failed" can be a web status in a test's own message. */
    function last(re) { var hit, got = 0; while ((hit = re.exec(out))) got = Number(hit[1]); return got; }
    out = String(out || "");
    failed = last(/(?:^|[^\w.])(\d+)\s+failed/gi);
    passed = last(/(?:^|[^\w.])(\d+)\s+passed/gi);
    if (!failed && !passed) {
      if ((m = /FAILED\s*\((?:failures=(\d+))?(?:,?\s*errors=(\d+))?/i.exec(out))) failed = Number(m[1] || 0) + Number(m[2] || 0) || 1;
      else if ((m = /\bRan\s+(\d+)\s+tests?\b/i.exec(out)) && /\bOK\b/.test(out)) passed = Number(m[1]);
    }
    if (failed) return failed + " failed";
    if (passed) return passed + " passed";
    return "";
  }

  /* the first line only: what a file or a program says further down is not our own refusal */
  function isOutside(out) { out = /^[^\n]*/.exec(String(out == null ? "" : out))[0]; return /outside (of )?(the )?(project|workspace|allowed)|not (inside|within) (the )?(project|allowed)|escapes the|path traversal|protected (path|place)/i.test(out); }

  /* Build 85 (item 233): lines added and removed by an edit_file result ("Edited a.py: lines 4-9 (+6 -3)") or by a write_file that replaced
     an existing file ("wrote 812 bytes to a.py (+10 -15)"). Returns { add, rem } or null (a new file, an append, an older result, a refusal). */
  function editSizes(out) {
    var m = /^(?:Edited [^\n]*|wrote \d+ bytes to [^\n]*?) \(\+(\d+) -(\d+)\)/.exec(String(out || ""));
    return m ? { add: Number(m[1]), rem: Number(m[2]) } : null;
  }
  function sizesText(s) { return "+" + s.add + " -" + s.rem; }

  /* Build 125: the machine a remote_* call went to, as the call itself names it (args: the object, or its JSON text). Only a name that can be a
     saved machine counts; "" for this computer, for a machine Trigami does not know and for anything else, and the words then stay "another computer". */
  function machineOf(args, out) {
    if (typeof args === "string") args = argsOf(args);
    var host = args && typeof args.host === "string" ? args.host : "";
    if (!/^[a-z0-9][a-z0-9-]{0,39}$/.test(host) || host === "localhost" || host === "local") return "";
    return /^[^\n]*\bunknown machine; use one of/.test(textOf(out)) ? "" : host;
  }
  function onMachine(words, args, out) { return words.replace("another computer", machineOf(args, out) || "another computer"); }
  var REMOTE_LINES = {   /* done, doing, want; remoteLine adds the file, the machine and the first words of a command */
    "remote_run": ["Ran a command", "Running a command", "run a command"],
    "remote_read_file": ["Read", "Reading", "read"],
    "remote_write_file": ["Wrote", "Writing", "write"],
    "remote_edit_file": ["Edited", "Editing", "edit"],
    "remote_list_dir": ["Listed a folder", "Listing a folder", "list a folder"],
    "remote_search": ["Searched files", "Searching files", "search files"],
    "remote_job_start": ["Started a job", "Starting a job", "start a job"],
    "remote_job_check": ["Checked a job", "Checking a job", "check a job"],
    "remote_job_stop": ["Stopped a job", "Stopping a job", "stop a job"]
  };
  function remoteLine(name, a, out) {
    var w = REMOTE_LINES[name], sz = name === "remote_edit_file" ? editSizes(out) : null;
    var rest = (/_file$/.test(name) ? " " + (baseName(a.path) || "a file") : "") + " on " + (machineOf(a, out) || "another computer");
    if (typeof a.command === "string" && a.command.trim()) rest += ": " + clip(a.command.trim().split(/\s+/).slice(0, 5).join(" "), 60);
    return { done: w[0] + rest + (sz ? " " + sizesText(sz) : ""), doing: w[1] + rest, want: w[2] + rest };
  }

  /* What the step did, once as a past-tense line and once as a present-tense one. Pure: (name, args, output) -> { done, doing, want }. */
  function template(name, a, out) {
    var path = a.path || a.file || a.filename || "";
    switch (name) {
      case "write_file": {
        var file = baseName(path) || "a file", append = a.append === true || a.mode === "append" || a.mode === "a";
        var sz = append ? null : editSizes(out);
        if (sz) return { done: "Edited " + file + " " + sizesText(sz), doing: "Writing " + file, want: isOutside(out) ? "write outside the project" : "write " + file };
        var size = "";
        var m = /wrote (\d+) bytes/i.exec(out);
        if (m) size = formatSize(Number(m[1]));
        else if (typeof a.content === "string") size = formatSize(byteLen(a.content));
        return { done: append ? "Added to " + file : "Wrote " + file + (size ? " (" + size + ")" : ""), doing: (append ? "Adding to " : "Writing ") + file,
          want: append ? "add to " + file : (isOutside(out) ? "write outside the project" : "write " + file) };
      }
      case "edit_file": {
        var ef = baseName(path) || "a file", em = /^Edited .*?: ([^\n(]*)/.exec(out), esz = editSizes(out);
        return { done: "Edited " + ef + (esz ? " " + sizesText(esz) : em && em[1].trim() ? " (" + em[1].trim() + ")" : ""), doing: "Editing " + ef,
          want: isOutside(out) ? "edit outside the project" : "edit " + ef };
      }
      case "read_file": {
        var rf = baseName(path) || "a file";
        return { done: "Read " + rf, doing: "Reading " + rf, want: isOutside(out) ? "read outside the project" : "read " + rf };
      }
      case "web_search": {
        var q = clip(a.query || a.q || a.text, 70), so = String(out || ""), n = (so.match(/^\d+\. /gm) || []).length;
        var tail = out == null || out === "" ? "" : (n ? " - " + n + " result" + (n === 1 ? "" : "s") : " - nothing useful");
        return { done: "Searched the web: " + q + tail, doing: "Searching the web for " + q, want: "search the web" };
      }
      case "fetch_url": {
        var host = hostOf(a.url), title = pageTitle(out);
        return { done: "Read a web page: " + (title || host), doing: "Reading a web page: " + host, want: "reach " + host };
      }
      case "view_page": {
        var w = Number(a.width || a.viewport_width || a.w);
        if (!(w > 0)) { var wm = /(\d{3,4})\s*(?:px)?\s*(?:wide|x\s*\d{3,4})/i.exec(out); if (wm) w = Number(wm[1]); }
        return { done: "Looked at the page" + (w > 0 ? " (" + w + " wide)" : ""), doing: "Looking at the page", want: "look at a page" };
      }
      case "view_document": {
        var dn = String(a.path || a.file || "").split(/[\\/]/).pop();
        return { done: "Looked at the pages of " + (dn || "a document"), doing: "Looking at the pages of " + (dn || "a document"), want: "look at a document" };
      }
      case "browse": {
        var act = String(a.action || a.op || a.command || "").toLowerCase();
        var host2 = hostOf(a.url || a.page || "");
        /* Full level (build 36). What was typed is never shown in the line. */
        if (act === "click") return { done: "Clicked on a page", doing: "Clicking on a page", want: "click on a page" };
        if (act === "fill") return { done: "Filled in a form field", doing: "Filling in a form field", want: "fill in a form field" };
        if (act === "submit") return { done: "Sent a form", doing: "Sending a form", want: "send a form" };
        if (act === "download") return { done: "Downloaded a file" + (host2 ? " from " + host2 : ""), doing: "Downloading a file", want: "download a file" };
        if (a.query || /search/.test(act)) {
          var eng = String(a.engine || a.provider || "");
          if (!eng) { var h = hostOf(a.url || "").toLowerCase(); eng = /bing/.test(h) ? "Bing" : /duckduckgo/.test(h) ? "DuckDuckGo" : /google/.test(h) ? "Google" : ""; }
          eng = eng ? eng.charAt(0).toUpperCase() + eng.slice(1) : "";
          var qq = clip(a.query || a.q || a.text, 70);
          return { done: "Searched " + (eng || "the web") + " for " + qq, doing: "Searching " + (eng || "the web") + " for " + qq, want: "search the web" };
        }
        if (/read|text|extract|get/.test(act) && !/open|goto|navigate/.test(act)) {
          var t2 = pageTitle(out) || host2;
          return { done: "Read " + (t2 || "the page"), doing: "Reading " + (t2 || "the page"), want: "read a page" };
        }
        return { done: "Opened " + (host2 || "a page"), doing: "Opening " + (host2 || "a page"), want: "open " + (host2 || "a page") };
      }
      case "shell": case "run": case "run_command": case "powershell": case "bash": {
        var cmd = String(a.command || a.cmd || a.script || "");
        if (PIP_RE.test(cmd)) {
          var p = pipPackages(cmd);
          var what = p.names.length ? listOf(p.names) : (p.req ? "the project's requirements" : "packages");
          return { done: "Installed " + what, doing: "Installing " + what, want: "install " + what };
        }
        if (TEST_RE.test(cmd)) {
          var sum = testSummary(out);
          return { done: "Ran the tests" + (sum ? ": " + sum : ""), doing: "Running the tests", want: "run the tests" };
        }
        if (BUILD_RE.test(cmd)) {
          var exe = /\b(pyinstaller|nuitka)\b/i.test(cmd);
          if (exe) {
            var sz = sizeInOutput(out, /\.exe\b[^\n]*?(\d+(?:\.\d+)?)\s*(MB|KB|GB)\b/i) || sizeInOutput(out, /(\d+(?:\.\d+)?)\s*(MB|KB|GB)\b/i);
            return { done: "Built the exe" + (sz ? " (" + sz + ")" : ""), doing: "Building the exe", want: "build the exe" };
          }
          return { done: "Built the project", doing: "Building the project", want: "build the project" };
        }
        var words = clip(cmd.split(/\s+/).slice(0, 5).join(" "), 60);
        return { done: "Ran a command: " + words, doing: "Running a command: " + words,
          want: isOutside(out) ? "write outside the project" : /network|internet|connect/i.test(out) ? "use the network" : "run a command: " + words };
      }
      default: {
        if (Object.prototype.hasOwnProperty.call(REMOTE_LINES, name)) return remoteLine(name, a, out);
        var nice = String(name || "a tool").replace(/_/g, " ");
        return { done: "Used " + nice, doing: "Using " + nice, want: "use " + nice };
      }
    }
  }

  /* Build 74 (item 145): the short reason a step was refused, from the refusal text: its first sentence, in plain words, at most
     about 120 characters. "" when the text says nothing more than "denied". */
  var GENERIC_REASON = /^(denied|blocked|refused|rejected|error|failed|waiting_approval)\.?$/i;
  function reasonOf(out) {
    var t = String(out == null ? "" : out).trim().replace(/^(error|denied|blocked|refused):\s*/i, "");
    t = t.replace(/^braveheart does not unlock[^:\n]*?(?:\.\.\.|:|\u2014| - )\s*/i, "");
    var first = t.split("\n")[0].trim();
    var m = /^(.+?[.!?])(?:\s|$)/.exec(first);
    if (m) first = m[1];
    first = clip(first.replace(/[.!?]+$/, ""), 120);
    return GENERIC_REASON.test(first) ? "" : first;
  }
  function blockedLine(want, out) {
    var why = isOutside(out) ? "" : reasonOf(out);
    return "Blocked: wanted to " + want + (why ? " (" + why + ")" : "");
  }

  /* Build 125: a tool of this computer that was refused because the project is on another machine (executor.refusal): it did not run. */
  function notHere(status, out) { return String(status || "").toLowerCase() === "held" && /^Not run: this project works on /.test(textOf(out)); }

  /* rec: { name, args, output, status }. Returns { text, tone } where tone is ok, run, wait, bad or warn. */
  function describe(rec) {
    rec = rec || {};
    var name = String(rec.name || "");
    var a = rec.args && typeof rec.args === "object" ? rec.args : {};
    var out = textOf(rec.output);
    var st = String(rec.status || "").toLowerCase();
    var t = template(name, a, out);
    if (/approv|confirm|ask/.test(st)) return { text: "Needs your approval: " + t.want, tone: "wait" };
    if (/den|declin|block|refus|reject|cancel/.test(st)) return { text: blockedLine(t.want, out), tone: "bad" };
    if (notHere(st, out)) return { text: "Not run: wanted to " + t.want + " (" + clip(out.split("\n")[0].replace(/^Not run: /, "").replace(/\.$/, ""), 120) + ")", tone: "warn" };
    if (st === "invalid") return { text: "Skipped: the request for " + (name || "a tool") + " was not valid", tone: "warn" };
    if (/start|run|pend|wait|progress|call/.test(st) && !/done/.test(st)) return { text: t.doing, tone: "run" };
    var failedOut = /^error:/i.test(out.trim()) || /error|fail|timeout|time out/.test(st);
    if (failedOut) {
      if (isOutside(out)) return { text: "Blocked: wanted to " + t.want, tone: "bad" };
      var why = clip(out.trim().replace(/^error:\s*/i, "").split("\n")[0], 100);
      return { text: "Could not " + t.want + (why ? ": " + why : ""), tone: "bad" };
    }
    if (name === "shell" || name === "run_command" || name === "bash" || name === "powershell" || name === "run") {
      var ec = /^exit code (-?\d+)/.exec(out.trim());
      if (ec && ec[1] !== "0" && !TEST_RE.test(String(a.command || a.cmd || ""))) {
        if (/^(Built|Installed)/.test(t.done)) return { text: "Could not " + t.want + " (exit code " + ec[1] + ")", tone: "bad" };
        return { text: "Failed: " + t.done + " (exit code " + ec[1] + ")", tone: "bad" };
      }
    }
    return { text: t.done, tone: /^Ran the tests: [1-9]\d* failed/i.test(t.done) ? "bad" : "ok" };
  }

  /* ---------------- fixed top: the plan checklist ---------------- */
  var LONG_PLAN = 6;

  /* plan: { steps: [{text, done}], done, total }. One line per step, the current step highlighted. A long plan
     folds to the current step with a toggle (state.open). Returns the host. */
  function renderChecklist(host, plan, doc, state) {
    state = state || {};
    while (host.firstChild) host.removeChild(host.firstChild);
    if (!plan || !plan.total) return host;
    function el(tag, cls, text) { var n = doc.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
    var cur = -1;
    var act = Number(plan.active);   /* build 88: the open step the work is on, when the server named one; the boxes stay as the model set them */
    if (act >= 0 && act < plan.steps.length && !plan.steps[act].done) cur = act;
    else for (var i = 0; i < plan.steps.length; i++) if (!plan.steps[i].done) { cur = i; break; }
    var head = el("div", "plan-head");
    head.appendChild(el("span", null, "Plan"));
    head.appendChild(el("span", "plan-count", plan.done + "/" + plan.total));
    var long = plan.steps.length > LONG_PLAN;
    if (long) {
      var open = state.open === true;
      var b = el("button", "plan-fold", open ? "Show less" : "Show all");
      b.setAttribute("type", "button");
      b.setAttribute("aria-expanded", open ? "true" : "false");
      b.addEventListener("click", function () { state.open = !(state.open === true); if (state.rerender) state.rerender(); });
      head.appendChild(b);
    }
    host.appendChild(head);
    var ol = el("ol", "plan-compact");
    plan.steps.forEach(function (s, idx) {
      if (long && state.open !== true && idx !== cur && !(cur < 0 && idx === plan.steps.length - 1)) return;
      var li = el("li", (s.done ? "done" : "") + (idx === cur ? " current" : ""), s.text);
      li.setAttribute("title", s.text);
      if (idx === cur) li.setAttribute("aria-current", "step");
      ol.appendChild(li);
    });
    host.appendChild(ol);
    return host;
  }

  /* ---------------- Simple log: one line per step, grouped under the plan step ---------------- */
  /* host holds .sgroup elements. addLine(groupKey, groupTitle, rec) returns the line element; update(line, rec) repaints it. */
  function createSimpleLog(host, doc, opts) {
    opts = opts || {};
    var lastKey = null, lastGroup = null;
    var slips = {};   // build 74 (item 146): path -> [{ line, rec }] failed or refused writes not yet followed by a good write to the same path
    function el(tag, cls, text) { var n = doc.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
    function paint(line, rec) {
      var d = describe(rec);
      var wp = rec && (rec.name === "write_file" || rec.name === "edit_file") && rec.args && typeof rec.args === "object" ? String(rec.args.path || "") : "";
      if (wp) {
        if (d.tone === "bad") {
          if (rec.recovered) d = { text: d.text, tone: "amber" };
          else {
            var list = slips[wp] = slips[wp] || [];
            if (!list.some(function (x) { return x.line === line; })) list.push({ line: line, rec: rec });
          }
        } else if (d.tone === "ok" && slips[wp]) {
          // a later good write to the same path in this run: the earlier slips were recovered from, so they read amber, not red
          var done = slips[wp]; delete slips[wp];
          done.forEach(function (x) { x.rec.recovered = true; paint(x.line, x.rec); if (opts.onRecovered) opts.onRecovered(x.rec); });
        }
      }
      line.className = "sline " + d.tone;
      line.textContent = "";
      line.appendChild(el("span", "sdot"));
      line.appendChild(el("span", "stext", d.text));
      line.setAttribute("title", d.text);
      return line;
    }
    return {
      addLine: function (key, title, rec) {
        if (lastGroup === null || key !== lastKey) {
          lastGroup = el("div", "sgroup");
          if (title) lastGroup.appendChild(el("div", "sgroup-h", title));
          host.appendChild(lastGroup);
          lastKey = key;
        }
        var line = el("div", "sline");
        lastGroup.appendChild(line);
        return paint(line, rec);
      },
      update: paint,
      addNote: function (text, warn, tone) {
        var n = el("div", "snote" + (warn ? " warn" : "") + (tone === "amber" ? " amber" : ""), text);
        host.appendChild(n);
        lastGroup = null; lastKey = null;
        return n;
      },
      newRun: function () { slips = {}; }   // a slip is only recovered by a write in the same run
    };
  }

  /* ---------------- folded detail lines ---------------- */
  /* The constrain and gate events used to be rows of their own; they become one small line on the step card they belong to. */
  function foldDetail(kind, d) {
    d = d && typeof d === "object" ? d : {};
    if (kind === "constrain") return "Held to the tool format" + (d.step != null ? " (step " + d.step + ")" : "");
    if (kind === "gate") {
      var bits = [];
      Object.keys(d).forEach(function (k) {
        var v = d[k];
        if (v == null || v === "") return;
        bits.push(k.replace(/_/g, " ") + " " + (typeof v === "object" ? JSON.stringify(v) : String(v)));
      });
      return "Gate: " + clip(bits.join(", "), 240);
    }
    return "";
  }

  /* ---------------- plain words for tool names, verdicts, approvals and failures (build 67, U4) ----------------
     ONE lookup table. The raw name is never lost: callers put it in a tooltip (title) and show it in the Detailed view. */
  var TOOL_WORDS = {
    "shell": "Ran a command", "read_file": "Read a file", "write_file": "Changed a file", "edit_file": "Changed a file",
    "fetch_url": "Opened a web page", "web_search": "Searched the web", "view_page": "Looked at a page", "view_document": "Looked at a document", "make_spreadsheet": "Made a spreadsheet", "make_document": "Made a document", "make_slides": "Made a slide deck","browse": "Browsed a web page",
    "look": "Looked at a picture", "plan": "Updated the plan",
    "remember": "Saved a note to Memory", "forget": "Removed a note from Memory", "recall": "Looked something up in Memory",
    "remember_picture": "Saved a picture to Memory", "decide": "Wrote down a decision", "save_lesson": "Saved a lesson",
    "memory_add": "Saved a note to Memory", "memory_edit": "Edited a note in Memory", "memory_delete": "Removed a note from Memory",
    "ask_advisor": "Asked the advisor", "ask_for_help": "Asked the fallback model", "model_fallback": "Asked the fallback model",
    "skill_view": "Read a skill", "skill_propose": "Suggested a skill", "install_tools": "Installed tools",
    "remote_run": "Ran a command on another computer", "remote_read_file": "Read a file on another computer",
    "remote_write_file": "Changed a file on another computer", "remote_edit_file": "Changed a file on another computer", "remote_list_dir": "Listed a folder on another computer",
    "remote_job_start": "Started a job on another computer", "remote_job_check": "Checked a job on another computer",
    "remote_job_stop": "Stopped a job on another computer", "remote_search": "Searched files on another computer",
    "gate": "Checked the finished work", "goldfish_review": "Checked the answer against your request",
    "reference_pictures": "Used your reference pictures", "worker_task": "Did a task for another AI tool",
    "worker_task_end": "Finished a task for another AI tool", "worker_refused": "Refused a request from another AI tool"
  };
  var WANTED_WORDS = {
    "shell": "Wanted to run a command", "write_file": "Wanted to change a file", "edit_file": "Wanted to change a file", "read_file": "Wanted to read a file",
    "fetch_url": "Wanted to open a web page", "web_search": "Wanted to search the web", "browse": "Wanted to browse a web page",
    "remote_run": "Wanted to run a command on another computer", "remote_write_file": "Wanted to change a file on another computer",
    "remote_edit_file": "Wanted to change a file on another computer"
  };
  function humanize(name) {
    var t = String(name == null ? "" : name).replace(/__/g, " ").replace(/_/g, " ").trim();
    return t ? t.charAt(0).toUpperCase() + t.slice(1) : "Action";
  }
  /* "Ran a command", "Changed a file", ... A tool from a tool server or an extension has no entry: its own name, spaced out. */
  function plainTool(name, refused, args, out) {   /* args and out: of the call, when known, so a remote step can name its machine */
    name = String(name == null ? "" : name);
    if (refused && Object.prototype.hasOwnProperty.call(WANTED_WORDS, name)) return onMachine(WANTED_WORDS[name], args, out);
    return Object.prototype.hasOwnProperty.call(TOOL_WORDS, name) ? onMachine(TOOL_WORDS[name], args, out) : humanize(name);
  }

  /* The verdict a "gate" row carries (the verification gate: trigami/gate.py, agent.py): [what was checked, outcome, chip color]. */
  var GATE_WORDS = {
    "final_held": ["Checked the finished work", "Answer held back", "bad"],
    "hold_skipped": ["Checked the finished work", "Answer accepted", "muted"],
    "review_pass": ["Checked the finished work", "Passed", "ok"],
    "review_fail": ["Checked the finished work", "Sent back for fixes", "bad"],
    "review_none": ["Checked the finished work", "No verdict", "muted"],
    "review_skipped": ["Checked the finished work", "Skipped (small change)", "muted"],
    "goldfish_pass": ["Checked the answer against your request", "Passed", "ok"],
    "goldfish_gaps": ["Checked the answer against your request", "Found missing pieces", "bad"],
    "end_tests_failed": ["Checked the finished work", "The tests fail", "bad"],
    "end_page_check_failed": ["Checked the finished work", "A page check failed", "bad"],
    "end_tests_weakened": ["Checked the finished work", "Tests were weakened", "bad"],
    "end_test_changes": ["Checked the finished work", "Tests were changed", "muted"],
    "end_tests_other_folders": ["Checked the finished work", "Tests failed in other folders", "muted"],
    "report_step_ok": ["Checked a plan step", "Finished (the answer is the work)", "ok"],
    "done_ok": ["Checked a plan step", "Finished", "ok"],
    "done_refused": ["Checked a plan step", "Not finished yet", "bad"],
    "plan_retired": ["Changed the plan", "Steps dropped", "muted"],
    "plan_set_refused": ["Changed the plan", "Blocked", "bad"]
  };

  /* One Activity row in plain words: { label, verdict, cls, rawTool, rawVerdict }. e is an audit entry. */
  function plainRow(e) {
    e = e && typeof e === "object" ? e : {};
    var tool = String(e.tool || "action"), raw = String(e.verdict || "");
    var out = { label: plainTool(tool, false, e.args, e.reason), verdict: "", cls: "muted", rawTool: tool, rawVerdict: raw };
    var low = raw.toLowerCase();
    if (tool === "gate" && Object.prototype.hasOwnProperty.call(GATE_WORDS, low)) {
      var g = GATE_WORDS[low];
      out.label = g[0]; out.verdict = g[1]; out.cls = g[2];
      return out;
    }
    var wanted = Object.prototype.hasOwnProperty.call(WANTED_WORDS, tool) ? plainTool(tool, true, e.args, e.reason) : "";   /* a refused action did not happen: "Wanted to ...", not "Ran ..." */
    if (/den|block|refus/.test(low)) { out.verdict = "Blocked"; out.cls = "bad"; if (wanted) out.label = wanted; }
    else if (e.confirmed === true) { out.verdict = "You said yes"; out.cls = "ok"; }
    else if (e.confirmed === false && /confirm/.test(low)) { out.verdict = "You said no"; out.cls = "bad"; if (wanted) out.label = wanted; }
    else if (e.auto_allowed) { out.verdict = "Allowed by your rules"; out.cls = "ok"; }
    else if (/allow|ok|permit/.test(low)) { out.verdict = "Allowed"; out.cls = "ok"; }
    else if (/confirm/.test(low)) { out.verdict = "Asked you"; }
    else if (low) { out.verdict = humanize(low); }
    else { out.verdict = "Recorded"; }
    return out;
  }

  /* The approval card: title and the two button words per tool kind. Same choices as before; only the words. */
  var APPROVAL_WORDS = {
    "shell": ["Run this command?", "Run it", "Don't run"],
    "remote_run": ["Run this command on another computer?", "Run it", "Don't run"],
    "remote_job_start": ["Start this command on another computer?", "Start it", "Don't start"],
    "remote_job_check": ["Check a job on another computer?", "Check it", "Don't check"],
    "remote_job_stop": ["Stop a job on another computer?", "Stop it", "Keep it running"],
    "remote_read_file": ["Read this file on another computer?", "Read it", "Don't read"],
    "remote_write_file": ["Change a file on another computer?", "Change it", "Don't change"],
    "remote_edit_file": ["Change a file on another computer?", "Change it", "Don't change"],
    "remote_list_dir": ["Look inside a folder on another computer?", "Look", "Don't look"],
    "remote_search": ["Search files on another computer?", "Search", "Don't search"],
    "write_file": ["Change this file?", "Change it", "Don't change"],
    "edit_file": ["Change this file?", "Change it", "Don't change"],
    "read_file": ["Read this file?", "Read it", "Don't read"],
    "fetch_url": ["Open this web address?", "Open it", "Don't open"],
    "web_search": ["Search the web for this?", "Search", "Don't search"],
    "browse": ["Open this page in a browser?", "Open it", "Don't open"],
    "view_page": ["Look at this page?", "Look", "Don't look"],
    "view_document": ["Look at this document?", "Look", "Don't look"],
    "make_spreadsheet": ["Make this spreadsheet?", "Make it", "Don't make"],
    "make_document": ["Make this document?", "Make it", "Don't make"],
    "make_slides": ["Make this slide deck?", "Make it", "Don't make"],
    "remember": ["Save this to Memory?", "Save it", "Don't save"],
    "forget": ["Remove this from Memory?", "Remove it", "Keep it"],
    "recall": ["Look this up in Memory?", "Look it up", "Don't look"],
    "remember_picture": ["Save this picture to Memory?", "Save it", "Don't save"],
    "decide": ["Write down this decision?", "Write it down", "Don't write"],
    "save_lesson": ["Save this lesson?", "Save it", "Don't save"],
    "skill_propose": ["Suggest this skill?", "Suggest it", "Don't suggest"],
    "install_tools": ["Install these tools?", "Install", "Don't install"]
  };
  /* c is the confirm payload ({ tool, server }). Always returns title, yes and no. */
  /* Build 78: the browse card's words follow what the browse step does (open, press, send, fill in, ...), not just the tool name. */
  var BROWSE_WORDS = {
    "open": ["Open this page in a browser?", "Open it", "Don't open"],
    "link": ["Open this page in a browser?", "Open it", "Don't open"],
    "click": ["Press this on the page?", "Press it", "Don't press"],
    "submit": ["Send this form?", "Send it", "Don't send"],
    "fill": ["Fill in this field?", "Fill it in", "Don't fill in"],
    "search": ["Search the web for this?", "Search", "Don't search"],
    "download": ["Download this file?", "Download", "Don't download"],
    "login": ["Sign in with a saved login?", "Allow", "Don't allow"]
  };
  function browseWords(c) {
    var a = null;
    try {
      if (String(c.reason || "").indexOf("sign-in or password form") >= 0) a = ["Send this sign-in form?", "Send it", "Don't send"];
      else {
        var args = JSON.parse(String(c.args_text || ""));
        var act = args && typeof args === "object" ? String(args.action || "") : "";
        if (Object.prototype.hasOwnProperty.call(BROWSE_WORDS, act)) a = BROWSE_WORDS[act];
      }
    } catch (e) { a = null; }
    return a || APPROVAL_WORDS.browse;
  }
  function approvalWords(c) {
    c = c && typeof c === "object" ? c : {};
    var tool = String(c.tool || "");
    if (tool === "browse") { var b = browseWords(c); return { title: b[0], yes: b[1], no: b[2] }; }
    if (Object.prototype.hasOwnProperty.call(APPROVAL_WORDS, tool)) { var a = APPROVAL_WORDS[tool]; return { title: onMachine(a[0], c.args_text), yes: a[1], no: a[2] }; }
    if (c.server) return { title: "Use this tool?", yes: "Use it", no: "Don't use" };
    return { title: "Allow this action?", yes: "Allow", no: "Don't allow" };
  }

  /* The shell command inside the card's arguments text ({"command": "python invoice.py"}). Returns { command, rest } where rest
     lists every OTHER field as "name: value" (a working folder, a timeout), so nothing the person is deciding on is hidden.
     null when the text is not a JSON object with a text command (the card then keeps showing the arguments as they are). */
  /* Review M2: text the person is deciding on is shown with every hidden or reordering character replaced by a visible marker like
     [U+202E] (bidi overrides and isolates, zero-width characters, every control character but newline and tab), and long runs of blank
     lines or spaces collapsed to a marker, so nothing dangerous can hide or sit far below what is visible. Returns { text, hidden }:
     hidden is true when a character was replaced (the card then says so). */
  var HIDDEN_RE = /[\u0000-\u0008\u000B-\u001F\u007F-\u009F\u00AD\u034F\u061C\u115F\u1160\u180E\u200B-\u200F\u2028-\u202E\u2060-\u2064\u2066-\u2069\u3164\uFEFF\uFFA0\uFFF9-\uFFFB]|\uDB40[\uDC00-\uDC7F]/g;  // build 67 review: also tag characters (U+E0000 to U+E007F, as surrogate pairs), U+034F, Hangul fillers, U+FFF9 to U+FFFB
  function visibleText(s) {
    var hidden = false;
    var t = String(s == null ? "" : s).replace(HIDDEN_RE, function (ch) {
      hidden = true;
      var hex = (ch.codePointAt ? ch.codePointAt(0) : ch.charCodeAt(0)).toString(16).toUpperCase();
      while (hex.length < 4) hex = "0" + hex;
      return "[U+" + hex + "]";
    });
    t = t.replace(/\n(?:\s*\n){4,}/g, function (m) { var n = m.split("\n").length - 1; return "\n[... " + (n - 1) + " blank lines]\n"; });
    t = t.replace(/[ \u00A0\u2000-\u200A\u3000]{41,}/g, function (m) { return "[... " + m.length + " spaces]"; });
    return { text: t, hidden: hidden };
  }
  function argsOf(argsText) {
    var o;
    try { o = JSON.parse(String(argsText == null ? "" : argsText)); } catch (e) { return null; }
    return o && typeof o === "object" && !Array.isArray(o) ? o : null;
  }
  function otherFields(o, shown) {   /* every field the card does not show in a box of its own, as "name: value" */
    var out = { rest: [], hidden: false };
    Object.keys(o).forEach(function (k) {
      if (shown.indexOf(k) >= 0) return;
      var v = o[k];
      var line = visibleText(k.replace(/_/g, " ") + ": " + (typeof v === "string" ? v : JSON.stringify(v)));
      if (line.hidden) out.hidden = true;
      out.rest.push(line.text);
    });
    return out;
  }
  function commandOf(argsText) {
    var o = argsOf(argsText);
    if (!o || typeof o.command !== "string" || !o.command) return null;
    var cmd = visibleText(o.command), other = otherFields(o, ["command"]);
    return { command: cmd.text, rest: other.rest, hidden: cmd.hidden || other.hidden };
  }
  /* Build 125: the same for an edit of a file on another machine: { before, after, rest, hidden }, or null. The card shows the text that goes and
     the text that comes instead, line by line, not the JSON around them. A Windows line ending is no hidden character. */
  function editOf(argsText) {
    var o = argsOf(argsText);
    if (!o || typeof o.old_text !== "string" || typeof o.new_text !== "string") return null;
    var a = visibleText(o.old_text.replace(/\r\n/g, "\n")), b = visibleText(o.new_text.replace(/\r\n/g, "\n")), other = otherFields(o, ["old_text", "new_text"]);
    return { before: a.text, after: b.text, rest: other.rest, hidden: a.hidden || b.hidden || other.hidden };
  }

  /* Why the card is asking, in one plain sentence, from the rule id. Only shell.not_allowlisted is reworded; every other rule keeps
     the sentence the server wrote (its own reason), so no specific warning is lost. reason is the server's text. */
  function approvalReason(rule, reason, command) {
    if (String(rule || "") === "shell.not_allowlisted") {
      var m = /^'(.+)' is not on the allowlist$/.exec(String(reason || "").trim());
      var prog = m ? m[1] : String(command || "").trim().split(/\s+/)[0];
      if (prog) return "Asking because " + prog + " is not on your list of commands that run without asking.";
      return "Asking because this command is not on your list of commands that run without asking.";
    }
    return String(reason || "This action needs your approval.");
  }
  function rememberWords(rule) {
    return String(rule || "") === "shell.not_allowlisted" ? "Don't ask again about commands like this in this chat" : "Don't ask again about this kind of action in this chat";
  }

  /* A failed run, said once: status is the run's end status, model its name. */
  function failedSentence(status, model) {
    var st = String(status || "").toLowerCase(), who = model ? " (" + model + ")" : "";
    if (/provider/.test(st)) return "Stopped because the model" + who + " did not answer.";
    if (/parse/.test(st)) return "Stopped because the model" + who + " kept giving replies Trigami could not read.";
    if (/context|overflow/.test(st)) return "Stopped because the conversation no longer fits the model's memory. Start a new chat for the next part.";
    if (/tests_failed/.test(st)) return "Stopped because the project's tests do not pass.";
    if (/tests_weakened/.test(st)) return "Stopped because the changes weakened existing tests to get them passing, which is not a fix.";
    if (/stall|loop/.test(st)) return "Stopped because the model kept going in circles.";
    if (/budget/.test(st)) return "Stopped because it reached the step limit.";
    if (/error/.test(st)) return "Stopped because something went wrong.";
    return "Stopped before the task was finished" + (st && st !== "failed" ? " (" + st.replace(/_/g, " ") + ")" : "") + ".";
  }

  /* ---------------- the finish check (build 74) ----------------
     Event kind "finish_check", data: { status: "checked"|"skipped", skipped, total, with_evidence, not_verified, fix_round,
     test_quality, second_look, requirements: [{ n, text, evidence, verified }] }. Never red: tone is ok, amber or muted. */
  function finishCheckSummary(d) {
    d = d && typeof d === "object" ? d : {};
    if (String(d.status || "") === "skipped") {
      var why = clip(d.skipped, 160);
      return { text: "Finish check skipped" + (why ? ": " + why : ""), tone: "muted" };
    }
    var total = Number(d.total) || 0, nv = Number(d.not_verified) || 0;
    var have = d.with_evidence != null && isFinite(Number(d.with_evidence)) ? Number(d.with_evidence) : Math.max(0, total - nv);
    if (!total) return { text: "Finish check: no requirements were listed.", tone: "muted" };
    if (nv > 0) return { text: "Finish check: " + have + " of " + total + " requirements have evidence; " + nv + " not verified", tone: "amber" };
    return { text: total === 1 ? "Finish check: the 1 requirement has evidence." : "Finish check: all " + total + " requirements have evidence.", tone: "ok" };
  }

  /* The Detailed view row: a folded card whose summary is the line above and whose body is the numbered requirement list. */
  function renderFinishCheck(doc, d) {
    d = d && typeof d === "object" ? d : {};
    function el(tag, cls, text) { var n = doc.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
    var sum = finishCheckSummary(d);
    var card = el("details", "card finish-check " + sum.tone);
    var head = el("summary", null);
    head.appendChild(el("span", "dot " + (sum.tone === "ok" ? "ok" : sum.tone === "amber" ? "amber" : "")));
    head.appendChild(el("strong", null, sum.text));
    card.appendChild(head);
    var body = el("div", "card-body");
    var reqs = Array.isArray(d.requirements) ? d.requirements : [];
    if (reqs.length) {
      var ol = el("ol", "fc-list");
      reqs.forEach(function (r, i) {
        r = r && typeof r === "object" ? r : {};
        var li = el("li", r.verified ? "verified" : "unverified");
        li.appendChild(el("span", "fc-text", String(r.text == null ? "" : r.text)));
        var ev = r.verified ? clip(r.evidence, 300) : "";
        li.appendChild(el("span", "fc-ev", " \u2014 " + (r.verified ? (ev || "verified") : "not verified")));
        ol.appendChild(li);
      });
      body.appendChild(ol);
    }
    if (d.test_quality) body.appendChild(el("p", "fc-note", String(d.test_quality)));
    var sl = String(d.second_look || "");
    if (sl && sl !== "off") body.appendChild(el("p", "fc-note", "Second look: " + (sl === "used" ? "done by another model" : sl.replace(/^skipped:\s*/i, "skipped, ") )));
    card.appendChild(body);
    return card;
  }

  /* ---------------- remembered choices ---------------- */
  /* store: window.localStorage or anything with getItem/setItem. Every access is wrapped: private mode must not break the page. */
  function createPrefs(store) {
    function get(k) { try { return store ? store.getItem(k) : null; } catch (e) { return null; } }
    function set(k, v) { try { if (store) store.setItem(k, v); } catch (e) { /* not remembered */ } }
    return {
      mode: function () { return get(KEY_MODE) === "detailed" ? "detailed" : "simple"; },
      setMode: function (m) { set(KEY_MODE, m === "detailed" ? "detailed" : "simple"); },
      follow: function () { return get(KEY_FOLLOW) !== "0"; },
      setFollow: function (on) { set(KEY_FOLLOW, on ? "1" : "0"); }
    };
  }

  // Derive all dashboard numbers from the same redacted rows shown below them.
  function activityGroup(e) {
    var row = plainRow(e);
    if (row.cls === "bad") return "attention";
    if (e && e.confirmed === true) return "approved";
    return row.cls === "ok" ? "allowed" : "other";
  }
  function runSnapshot(v) {
    var lost = v.lost, active = v.running && !lost, waiting = v.waiting && !lost;
    var label = lost ? "Disconnected" : waiting ? "Answer needed" : active ? (v.thinking ? "Thinking" : "Working") : "Idle";
    var elapsed = active && v.started > 0 ? Math.floor(Math.max(0, v.now - v.started) / 1000) : null;
    var rate = active && v.speed && v.speed.rate;
    return {
      state: label, tone: lost ? "lost" : waiting ? "wait" : active ? "active" : "idle",
      model: lost ? "Live data unavailable" : v.model || "No model selected",
      step: active && v.step > 0 ? String(v.step) + (v.limit > 0 ? " / " + v.limit : "") : "—",
      elapsed: elapsed == null ? "—" : Math.floor(elapsed / 60) + ":" + String(elapsed % 60).padStart(2, "0"),
      speed: rate > 0 && isFinite(rate) ? (v.speed.exact ? "" : "≈") + Number(rate.toFixed(1)) + " tok/s" : "—",
      speedLabel: active && v.speed && !v.speed.live ? "Last reply" : "Generation",
      context: active && v.context ? Math.round(v.context.pct) + "%" : "—"
    };
  }

  var api = {
    activityGroup: activityGroup, runSnapshot: runSnapshot,
    hideEnvelopes: hideEnvelopes, isBudgetWarning: isBudgetWarning, describe: describe, notHere: notHere, formatSize: formatSize,
    renderChecklist: renderChecklist, createSimpleLog: createSimpleLog, foldDetail: foldDetail, createPrefs: createPrefs,
    plainTool: plainTool, machineOf: machineOf, plainRow: plainRow, editSizes: editSizes, approvalWords: approvalWords, commandOf: commandOf, editOf: editOf, visibleText: visibleText, approvalReason: approvalReason,
    rememberWords: rememberWords, failedSentence: failedSentence, reasonOf: reasonOf, finishCheckSummary: finishCheckSummary, renderFinishCheck: renderFinishCheck, TOOL_WORDS: TOOL_WORDS, GATE_WORDS: GATE_WORDS, APPROVAL_WORDS: APPROVAL_WORDS,
    KEY_MODE: KEY_MODE, KEY_FOLLOW: KEY_FOLLOW, LONG_PLAN: LONG_PLAN
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiActivity = api;
})(typeof window !== "undefined" ? window : this);
