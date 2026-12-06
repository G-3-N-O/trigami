"use strict";
/* Tokens used in this project (build 81, version 1.18.0): a small chip on the chat screen ("Project 4.2M tokens") and a
   panel behind it that says what the tokens were used for, by model and by chat. The numbers come from the agent through
   /api/usage/projects (one number per project) and /api/usage/project (the breakdown); nothing here adds up or prices
   anything. Pure views plus a small renderer: text only through textContent, no markup strings. Tests:
   tests/js/projtokens.test.js. */
(function (root) {
  var RANGES = [["today", "Today"], ["week", "Last 7 days"], ["all", "All time"]];
  var DEFAULT_RANGE = "all";
  var POLL_MS = 30000;
  var MIN_BAR = 2;   // percent: a non-zero row never draws as nothing
  var NOTE_LATE = "Summaries, skill drafts, Wisdom reviews and job planning are counted from 1.18.0 on; earlier ones were not recorded.";
  var CTX_LINE = "What fills this chat's context right now: click the Context meter.";

  function num(n) { n = Number(n); return isFinite(n) && n > 0 ? n : 0; }

  /* 0-999 exact, 1.0k-9.9k one decimal, 10k-999k whole k, then 1.0M and 1.0B (a value that rounds up to the next unit moves up). */
  function fmtCompact(n) {
    n = num(n);
    if (n < 1000) return String(Math.round(n));
    if (n < 9950) return (n / 1e3).toFixed(1) + "k";
    if (n < 999500) return Math.round(n / 1e3) + "k";
    if (n < 999950000) return (n / 1e6).toFixed(1) + "M";
    return (n / 1e9).toFixed(1) + "B";
  }
  function fmtFull(n) { return Math.round(num(n)).toLocaleString("en-US"); }
  function fmtPct(p) {
    p = num(p);
    if (p > 0 && p < 0.05) return "<0.1%";
    return (p >= 10 ? Math.round(p) : Math.round(p * 10) / 10) + "%";
  }
  function barWidth(pct) {
    var p = num(pct);
    if (p <= 0) return 0;
    return Math.min(100, Math.max(MIN_BAR, p));
  }
  function word(n) { return Number(n) === 1 ? "token" : "tokens"; }
  /* total: a number, or null/undefined while it is not known yet. */
  function known(total) { return total != null && total !== "" && isFinite(Number(total)); }
  function chipText(total) { return known(total) ? "Project " + fmtCompact(total) + " " + word(total) : "Project tokens"; }
  function chipTip(total) {
    if (!known(total)) return "Tokens used in this project so far. Click for the breakdown.";
    return fmtFull(total) + " " + word(total) + " used in this project so far, across all its chats and jobs. Click for the breakdown.";
  }
  function chipLabel(total) { return chipTip(total).replace(/ Click for the breakdown\.$/, ""); }
  /* the muted chip on a project card */
  function cardText(total) { return fmtCompact(total) + " " + word(total); }
  function cardTip(total) { return fmtFull(total) + " " + word(total) + " used in this project so far."; }

  function usdText(x) {
    x = Number(x);
    if (!isFinite(x) || x <= 0) return "";
    return x < 0.01 ? "<$0.01" : "$" + x.toFixed(x >= 100 ? 0 : 2);
  }

  function loadingView() { return { state: "loading" }; }
  function errorView(msg) { return { state: "error", message: String(msg || "") }; }

  /* resp: the /api/usage/project answer. range: "today" | "week" | "all". */
  function panelView(resp, range) {
    if (!resp || typeof resp !== "object" || !resp.ranges || typeof resp.ranges !== "object") return null;
    var key = resp.ranges[range] ? range : (resp.ranges[DEFAULT_RANGE] ? DEFAULT_RANGE : null);
    var R = key ? resp.ranges[key] : null;
    if (!R || typeof R !== "object") return null;
    var name = (resp.project && resp.project.name) || "this project";
    var tabs = RANGES.map(function (r) { return { key: r[0], label: (resp.ranges[r[0]] && resp.ranges[r[0]].label) || r[1], on: r[0] === key }; });
    var tokens = num(R.tokens);
    var calls = num(R.calls);
    var used = (R.used_for || []).map(function (u) {
      var pct = Number(u.pct);
      if (!isFinite(pct)) pct = tokens > 0 ? num(u.tokens) * 100 / tokens : 0;
      return { key: String(u.key || ""), label: String(u.label || u.key || ""), tip: String(u.tip || ""), tokens: num(u.tokens), tokensText: fmtCompact(u.tokens),
               full: fmtFull(u.tokens), calls: num(u.calls), pct: pct, pctText: fmtPct(pct), width: barWidth(pct) };
    });
    var models = (R.by_model || []).map(function (m) {
      var usd = usdText(m.usd);
      return { model: String(m.model || "Unknown"), where: m.local ? "Local" : String(m.provider || "Cloud"), local: !!m.local, tokens: num(m.tokens),
               tokensText: fmtCompact(m.tokens), full: fmtFull(m.tokens), calls: num(m.calls),
               usdText: !m.local && usd ? "about " + usd + " (estimate)" : "" };
    });
    var top = (R.top || []).slice(0, 5).map(function (t) {
      var title = t.kind === "run" ? "Run " + String(t.id || "").slice(0, 6) : String(t.title || "Chat");
      return { id: String(t.id || ""), kind: t.kind === "run" ? "run" : "chat", title: title, tokensText: fmtCompact(t.tokens), full: fmtFull(t.tokens) };
    });
    var usdTotal = num(R.usd_total);
    return {
      state: "ok", range: key, tabs: tabs, project: name, projectId: (resp.project && resp.project.id) || "",
      headline: "Tokens for " + name, total: tokens, totalText: fmtCompact(tokens) + " " + word(tokens), totalFull: fmtFull(tokens),
      grid: [
        { key: "read", label: "Read", value: fmtCompact(R.read), full: fmtFull(R.read), sub: "of which cached " + fmtCompact(R.cached), subFull: fmtFull(R.cached) },
        { key: "written", label: "Written", value: fmtCompact(R.written), full: fmtFull(R.written), sub: "", subFull: "" },
        { key: "calls", label: "Model calls", value: fmtCompact(calls), full: fmtFull(calls), sub: "", subFull: "" },
        { key: "runs", label: "Runs", value: fmtCompact(R.runs), full: fmtFull(R.runs), sub: "", subFull: "" }
      ],
      estimated: !!R.estimated, empty: tokens === 0 && calls === 0 && !used.length,
      used: used, models: models,
      usdLine: usdTotal > 0 ? "Paid models in this range: about " + usdText(usdTotal) + " (estimate)." + (resp.prices_updated ? " Prices from the table dated " + resp.prices_updated + "." : "") : "",
      top: top, noteLate: NOTE_LATE, ctxLine: CTX_LINE
    };
  }

  function el(doc, tag, cls, text) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function section(doc, title) {
    var s = el(doc, "section", "ptok-sec");
    s.appendChild(el(doc, "h4", "ptok-h", title));
    return s;
  }

  /* Rebuild the panel body from a view (panelView, loadingView or errorView). hs: { onRange(key), onOpenUsage() }. */
  function render(panel, v, doc, hs) {
    doc = doc || (typeof document !== "undefined" ? document : null);
    hs = hs || {};
    panel.textContent = "";
    if (!v || v.state === "loading") { panel.appendChild(el(doc, "p", "ctx-empty ptok-loading", "Loading...")); return panel; }
    if (v.state === "error") {
      panel.appendChild(el(doc, "p", "ctx-empty ptok-error", "Could not load the numbers."));
      if (v.message) panel.appendChild(el(doc, "p", "ctx-hint ptok-error-msg", v.message));
      return panel;
    }
    var head = el(doc, "div", "ctx-head");
    head.appendChild(el(doc, "strong", "ptok-title", v.headline));
    var tot = el(doc, "span", "ctx-total ptok-total", v.totalText);
    tot.setAttribute("title", v.totalFull + " tokens");
    head.appendChild(tot);
    panel.appendChild(head);

    var tabs = el(doc, "div", "ptok-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Time range");
    v.tabs.forEach(function (t) {
      var b = el(doc, "button", "ptok-tab", t.label);
      b.setAttribute("type", "button");
      b.setAttribute("role", "tab");
      b.setAttribute("data-range", t.key);
      b.setAttribute("aria-selected", t.on ? "true" : "false");
      if (hs.onRange) b.addEventListener("click", function () { hs.onRange(t.key); });
      tabs.appendChild(b);
    });
    panel.appendChild(tabs);

    if (v.empty) {
      panel.appendChild(el(doc, "p", "ctx-empty ptok-none", "Nothing recorded for this project yet."));
    } else {
      var grid = el(doc, "div", "ptok-grid");
      v.grid.forEach(function (g) {
        var cell = el(doc, "div", "ptok-stat");
        cell.setAttribute("data-stat", g.key);
        var n = el(doc, "span", "ptok-num", g.value);
        n.setAttribute("title", g.full);
        cell.appendChild(n);
        cell.appendChild(el(doc, "span", "ptok-lab", g.label));
        if (g.sub) {
          var sub = el(doc, "span", "ptok-sub", g.sub);
          sub.setAttribute("title", g.subFull);
          cell.appendChild(sub);
        }
        grid.appendChild(cell);
      });
      panel.appendChild(grid);
      if (v.estimated) panel.appendChild(el(doc, "p", "ctx-hint ptok-est", "Some counts are estimated from text length."));

      var useSec = section(doc, "What they were used for");
      var ul = el(doc, "ul", "ptok-rows ptok-use");
      v.used.forEach(function (u) {
        var li = el(doc, "li", "ptok-row ptok-userow");
        li.setAttribute("data-use", u.key);
        var name = el(doc, "span", "ptok-name", u.label);
        if (u.tip) name.setAttribute("title", u.tip);
        li.appendChild(name);
        var tk = el(doc, "span", "ptok-tok", u.tokensText);
        tk.setAttribute("title", u.full + " tokens");
        li.appendChild(tk);
        li.appendChild(el(doc, "span", "ptok-pct", u.pctText));
        var track = el(doc, "span", "ptok-bar");
        track.setAttribute("aria-hidden", "true");
        var fill = el(doc, "span", "ptok-fill");
        fill.setAttribute("data-width", String(Math.round(u.width * 10) / 10));
        if (!fill.style) fill.style = {};
        fill.style.width = u.width + "%";
        track.appendChild(fill);
        li.appendChild(track);
        ul.appendChild(li);
      });
      useSec.appendChild(ul);
      panel.appendChild(useSec);

      if (v.models.length) {
        var mSec = section(doc, "By model");
        var ml = el(doc, "ul", "ptok-rows ptok-models");
        v.models.forEach(function (m) {
          var li = el(doc, "li", "ptok-row ptok-modelrow");
          li.appendChild(el(doc, "span", "ptok-name", m.model));
          var tk = el(doc, "span", "ptok-tok", m.tokensText);
          tk.setAttribute("title", m.full + " tokens");
          li.appendChild(tk);
          li.appendChild(el(doc, "span", "ptok-where" + (m.local ? " local" : ""), m.where));
          if (m.usdText) li.appendChild(el(doc, "span", "ptok-usd", m.usdText));
          ml.appendChild(li);
        });
        mSec.appendChild(ml);
        panel.appendChild(mSec);
      }
      if (v.usdLine) panel.appendChild(el(doc, "p", "ctx-hint ptok-usdline", v.usdLine));

      if (v.top.length) {
        var tSec = section(doc, "Top chats");
        var tl = el(doc, "ul", "ptok-rows ptok-top");
        v.top.forEach(function (t) {
          var li = el(doc, "li", "ptok-row ptok-toprow");
          li.setAttribute("data-kind", t.kind);
          li.appendChild(el(doc, "span", "ptok-name", t.title));
          var tk = el(doc, "span", "ptok-tok", t.tokensText);
          tk.setAttribute("title", t.full + " tokens");
          li.appendChild(tk);
          tl.appendChild(li);
        });
        tSec.appendChild(tl);
        panel.appendChild(tSec);
      }
    }
    panel.appendChild(el(doc, "p", "ctx-hint ptok-late", v.noteLate));
    panel.appendChild(el(doc, "p", "ctx-hint ptok-ctxline", v.ctxLine));
    var foot = el(doc, "div", "ctx-foot");
    var btn = el(doc, "button", "btn small ptok-open", "Open full usage");
    btn.setAttribute("type", "button");
    btn.setAttribute("data-action", "open-usage");
    if (hs.onOpenUsage) btn.addEventListener("click", function () { hs.onOpenUsage(); });
    foot.appendChild(btn);
    panel.appendChild(foot);
    return panel;
  }

  function paintChip(chip, project, total) {
    chip.hidden = !project;
    if (!project) return;
    chip.textContent = chipText(total);
    chip.setAttribute("title", chipTip(total));
    chip.setAttribute("aria-label", chipLabel(total));
  }

  /* The page side. opts: { chips: [button elements], api(method, path) -> Promise, getProject() -> {id, name} | null,
     isRunning(), isVisible(), openUsage(), closeOther(), every(fn, ms) }.
     Returns { refresh, sync, toggle, close, isOpen, total, panel }. */
  function mount(opts, doc) {
    doc = doc || document;
    var chips = opts.chips || [];
    var panel = null, open = false, range = DEFAULT_RANGE;
    var total = null, totalFor = "", inFlight = false, again = false;
    var resp = null, respFor = "", state = "loading", errMsg = "", panelSeq = 0, opener = null;

    function keyOf(p) { return p ? (p.id ? "id:" + p.id : "name:" + p.name) : ""; }  /* build 82: totals go by project id */
    function project() { return (opts.getProject && opts.getProject()) || null; }
    function paint() { var p = project(); chips.forEach(function (c) { paintChip(c, p, p && totalFor === keyOf(p) ? total : null); }); }

    /* the number on the chip: skipped while another fetch is on its way; a failure keeps the last number */
    function refresh() {
      var p = project();
      paint();
      if (inFlight) { again = true; return Promise.resolve(); }  /* review fix: a project switch during a fetch refreshes once it lands */
      if (!p) return Promise.resolve();
      inFlight = true;
      var want = keyOf(p);
      return Promise.resolve().then(function () { return opts.api("GET", "/api/usage/projects"); }).then(function (r) {
        var t = r && r.totals && typeof r.totals === "object" ? r.totals : null;
        if (!t) return;
        var cur = project();
        if (!cur || keyOf(cur) !== want) return;
        total = num(p.id ? t[p.id] : t[p.name]);
        totalFor = want;
      }).catch(function () {}).then(function () { inFlight = false; paint(); if (again) { again = false; return refresh(); } });
    }

    function build() {
      panel = el(doc, "div", "ctx-panel ptok-panel");
      panel.id = "ptok-panel";
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-label", "Project tokens");
      panel.setAttribute("tabindex", "-1");
      panel.hidden = true;
      doc.body.appendChild(panel);
    }
    function draw() {
      if (!panel) return;
      panel.hidden = !open;
      if (!open) return;
      var v = state === "ok" ? panelView(resp, range) : (state === "error" ? errorView(errMsg) : loadingView());
      if (state === "ok" && !v) v = errorView("The answer had no numbers in it.");
      render(panel, v, doc, { onRange: function (k) { range = k; draw(); }, onOpenUsage: function () { close(); if (opts.openUsage) opts.openUsage(); } });
    }
    function load() {
      var seq = ++panelSeq;
      var p = project();
      if (!p) { state = "error"; errMsg = "No project is open."; draw(); return; }
      Promise.resolve().then(function () { return opts.api("GET", "/api/usage/project"); }).then(function (r) {
        if (seq !== panelSeq) return;
        resp = r; respFor = keyOf(p); state = "ok"; draw();
        var t = r && r.tokens;   // the panel's all-time total also fixes the chip
        if (r && r.ranges && r.ranges.all && isFinite(Number(r.ranges.all.tokens))) { total = num(r.ranges.all.tokens); totalFor = keyOf(p); paint(); }
        else if (isFinite(Number(t))) { total = num(t); totalFor = keyOf(p); paint(); }
      }, function (e) {
        if (seq !== panelSeq) return;
        if (state !== "ok") { state = "error"; errMsg = (e && e.message) || ""; draw(); }   // a failed reload keeps what is shown
      });
    }
    function openPanel(from) {
      if (!project()) return;
      if (opts.closeOther) opts.closeOther();
      if (!panel) build();
      open = true; opener = from || null;
      if (state !== "ok" || respFor !== keyOf(project())) { state = "loading"; resp = null; }
      draw(); load();
      if (panel.focus) panel.focus();
    }
    function close(refocus) {
      var was = open;
      open = false; panelSeq++;
      draw();
      if (was && refocus && opener && opener.focus) opener.focus();
    }
    function toggle(from) { if (open) close(); else openPanel(from); }

    /* the project changed (or the first state arrived): repaint, refetch, and drop a panel that belongs to the old one */
    var lastKey = null;
    function sync() {
      var p = project(), key = p ? p.id + "|" + p.name : "";
      if (key === lastKey) return;
      lastKey = key;
      if (open) { state = "loading"; resp = null; draw(); load(); }
      refresh();
    }

    if (doc.addEventListener) {
      doc.addEventListener("click", function (e) {
        var t = e.target, onChip = null, inPanel = false, onCtx = false;
        while (t && t !== doc) {
          if (t.getAttribute && t.getAttribute("data-ptok-chip") === "1") onChip = t;
          if (t.getAttribute && t.getAttribute("data-meter") === "context") onCtx = true;
          if (t === panel) inPanel = true;
          t = t.parentNode;
        }
        if (onChip) toggle(onChip);
        else if (open && (onCtx || !inPanel)) close();
      });
      doc.addEventListener("keydown", function (e) {
        if (e.key === "Escape" && open) close(true);
      });
    }
    var every = opts.every || (typeof setInterval !== "undefined" ? function (fn, ms) { return setInterval(fn, ms); } : null);
    /* while a task runs and the page is showing: a fresh number every 30 seconds; never while idle */
    if (every) every(function () {
      if (opts.isRunning && opts.isRunning() && (!opts.isVisible || opts.isVisible())) { refresh(); if (open) load(); }
    }, POLL_MS);
    paint();
    return { refresh: refresh, sync: sync, toggle: toggle, close: close, isOpen: function () { return open; }, total: function () { return total; },
             panel: function () { return panel; }, setRange: function (k) { range = k; draw(); }, getRange: function () { return range; } };
  }

  var api = { mount: mount, panelView: panelView, render: render, loadingView: loadingView, errorView: errorView, fmtCompact: fmtCompact, fmtFull: fmtFull,
              fmtPct: fmtPct, barWidth: barWidth, chipText: chipText, chipTip: chipTip, cardText: cardText, cardTip: cardTip, usdText: usdText,
              RANGES: RANGES, POLL_MS: POLL_MS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiProjTokens = api;
})(typeof window !== "undefined" ? window : this);
