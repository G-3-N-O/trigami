/* Trigami GUI: the Usage card on the Activity screen and the price editor in Settings > Advanced (ARCHITECTURE 1.20).
   Loaded before app.js, which calls TrigamiUsage.init(helpers). Same rules as app.js: text only through textContent
   (the h() helper), charts through createElementNS with attributes (no style attributes, no markup strings). Every
   figure comes from /api/usage; the page does no money math of its own. Nothing here talks to any other host. */
(function () {
  "use strict";
  var C = null;
  var NS = "http://www.w3.org/2000/svg";
  var UI = { period: "week", slice: "model" };

  function h() { return C.h.apply(null, arguments); }
  function tok(n) {
    n = Number(n) || 0;
    if (n >= 1e9) return (n / 1e9).toFixed(1) + "B";
    if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (n >= 1e4) return Math.round(n / 1e3) + "k";
    if (n >= 1e3) return (n / 1e3).toFixed(1) + "k";
    return String(Math.round(n));
  }
  function usd(x) { x = Number(x) || 0; return (x < 0 ? "-$" : "$") + Math.abs(x).toFixed(Math.abs(x) >= 100 ? 0 : 2); }
  function pct(x) { return x == null ? "-" : Math.round(x * 100) + "%"; }

  function svg(tag, attrs) {
    var n = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, String(attrs[k])); });
    return n;
  }

  /* one bar per day: local tokens (teal) with cloud tokens stacked on top (coral) */
  function chart(series) {
    var W = 560, H = 120, pad = 18;
    var s = svg("svg", { viewBox: "0 0 " + W + " " + H, "class": "usage-chart", role: "img", focusable: "false",
      "aria-label": "Tokens per day, local and cloud" });
    var max = 1;
    series.forEach(function (d) { max = Math.max(max, d.local_tokens + d.cloud_tokens); });
    var slot = (W - 2 * pad) / Math.max(series.length, 1), bw = Math.max(4, Math.min(40, slot * 0.6));
    series.forEach(function (d, i) {
      var x = pad + i * slot + (slot - bw) / 2;
      var hl = (H - 2 * pad) * d.local_tokens / max, hc = (H - 2 * pad) * d.cloud_tokens / max;
      var tip = svg("title"); tip.textContent = d.date + ": " + tok(d.local_tokens) + " local, " + tok(d.cloud_tokens) + " cloud";
      var g = svg("g"); g.appendChild(tip);
      g.appendChild(svg("rect", { x: x, y: H - pad - hl, width: bw, height: Math.max(hl, d.local_tokens ? 1 : 0), "class": "usage-bar-local" }));
      g.appendChild(svg("rect", { x: x, y: H - pad - hl - hc, width: bw, height: Math.max(hc, d.cloud_tokens ? 1 : 0), "class": "usage-bar-cloud" }));
      var lab = svg("text", { x: x + bw / 2, y: H - 4, "text-anchor": "middle", "class": "usage-axis" });
      lab.textContent = series.length > 12 ? (i % 5 === 0 ? d.date.slice(8) : "") : d.date.slice(5);
      g.appendChild(lab);
      s.appendChild(g);
    });
    return s;
  }

  function stat(label, value, sub) {
    return h("div", { cls: "usage-stat" }, h("div", { cls: "usage-num", text: value }), h("div", { cls: "usage-lab", text: label }),
      sub ? h("div", { cls: "hint", text: sub }) : null);
  }

  function tabs(label, options, current, onPick) {
    var bar = h("div", { cls: "tabs usage-tabs", attrs: { role: "tablist", "aria-label": label } });
    options.forEach(function (o) {
      var b = h("button", { type: "button", cls: "tab", text: o[1], attrs: { role: "tab", "aria-selected": o[0] === current ? "true" : "false" } });
      b.addEventListener("click", function () { onPick(o[0]); });
      bar.appendChild(b);
    });
    return bar;
  }

  function download(name, text) {
    var url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
    var a = h("a", { href: url, download: name });
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  /* the Usage card: the one-line headline always; the numbers behind "Details" (and open in the Advanced view) */
  function card() {
    var box = h("div", { cls: "panel usage-card" });
    var more = C.moreFold("Details", true);
    if (UI.reveal) { more.open = true; UI.reveal = false; }   /* build 81: opened from the project tokens panel */
    var body = h("div");
    var head = h("p", { cls: "usage-headline", text: "Loading..." });
    box.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Savings and usage" })));
    box.appendChild(head);
    var apiLine = h("p", { cls: "hint usage-api-spend" });
    box.appendChild(apiLine);
    var runsBox = h("div", { cls: "usage-runs" });   /* build 69 (item 7c): where the time went on the newest runs, in plain words */
    box.appendChild(runsBox);
    more.appendChild(body);
    box.appendChild(more);
    function load() {
      return C.api("GET", "/api/usage?period=" + UI.period + "&slice=" + UI.slice).then(function (v) {
        head.textContent = v.headline;
        if (v.api_spend) {
          var s = v.api_spend;
          apiLine.textContent = "Claude API this month: $" + Number(s.dollars).toFixed(2) + " of $" + Number(s.cap).toFixed(2);
        }
        C.clear(runsBox);
        var rr = (v.recent_runs || []).slice(0, 6);
        if (rr.length) {
          runsBox.appendChild(h("h4", { text: "Where the time went on recent runs" }));
          rr.forEach(function (r) {
            var when = r.ts ? String(r.ts).replace("T", " ").slice(0, 16) : "";
            var what = (r.project ? r.project + ": " : "") + (r.status && r.status !== "done" ? r.status.replace(/_/g, " ") + ". " : "");
            runsBox.appendChild(h("p", { cls: "hint", text: when + "  " + what + r.text }));
          });
        }
        C.clear(body);
        var t = v.totals;
        body.appendChild(tabs("Period", [["day", "Today"], ["week", "This week"], ["month", "This month"]], UI.period, function (p) { UI.period = p; load(); }));
        var grid = h("div", { cls: "usage-grid" });
        grid.appendChild(stat("Done on this PC", tok(t.local_tokens) + " tokens", t.local_calls + " model calls"));
        grid.appendChild(stat("Went to the cloud", tok(t.cloud_tokens) + " tokens", t.cloud_calls + " calls, about " + usd(t.cloud_usd)));
        grid.appendChild(stat("Frontier tokens saved", "about " + tok(t.saved_tokens), "estimate"));
        grid.appendChild(stat("Dollars saved", "about " + usd(t.net_usd), usd(t.gross_saved_usd) + " gross, estimate vs " + v.compare_to));
        grid.appendChild(stat("Hand-off spend", usd(t.escalation_usd), "when the local model was stuck or down"));
        grid.appendChild(stat("Manager spend", usd(t.manager_usd), "Claude Code or Codex sending jobs here (estimate)"));
        grid.appendChild(stat("Jobs finished", pct(t.success_rate), t.runs + " runs, " + (t.avg_secs == null ? "-" : t.avg_secs + " s each") + ", " + t.retries + " retries"));
        grid.appendChild(stat("Electricity", usd(t.electricity_usd), "estimate"));
        body.appendChild(grid);
        var provs = Object.keys(t.by_provider || {});
        if (provs.length) body.appendChild(h("p", { cls: "hint", text: "Cloud calls by provider: " + provs.map(function (k) { return k + " " + t.by_provider[k].calls + " (" + tok(t.by_provider[k].tokens) + " tokens, " + usd(t.by_provider[k].usd) + ")"; }).join("; ") + "." }));
        var rungs = Object.keys(t.rungs || {});
        if (rungs.length) body.appendChild(h("p", { cls: "hint", text: "Stuck-ladder steps used: " + rungs.map(function (k) { return k + " x" + t.rungs[k]; }).join(", ") + "." }));
        if (t.prefill_tok_s || t.decode_tok_s) body.appendChild(h("p", { cls: "hint", text: "Local speed: " + (t.prefill_tok_s ? "reads " + t.prefill_tok_s + " tokens/s" : "") + (t.prefill_tok_s && t.decode_tok_s ? ", " : "") + (t.decode_tok_s ? "writes " + t.decode_tok_s + " tokens/s" : "") + "." }));
        if (t.estimated) body.appendChild(h("p", { cls: "hint", text: "Some counts are estimated from text length because the server did not report them." }));
        body.appendChild(chart(v.series));
        body.appendChild(h("p", { cls: "hint", text: "Teal: done on this PC. Coral: sent to the cloud." }));
        body.appendChild(tabs("Group by", [["model", "Model"], ["project", "Project"], ["caller", "Caller"], ["job", "Job"]], UI.slice, function (s) { UI.slice = s; load(); }));
        var table = h("table", { cls: "usage-table" });
        var thead = h("tr");
        v.table[0].forEach(function (c) { thead.appendChild(h("th", { text: c, scope: "col" })); });
        table.appendChild(h("thead", null, thead));
        var tb = h("tbody");
        v.table.slice(1).forEach(function (row) {
          var tr = h("tr");
          row.forEach(function (c, i) { tr.appendChild(h("td", { text: i === 2 && c !== "" ? pct(c) : String(c) })); });
          tb.appendChild(tr);
        });
        table.appendChild(tb);
        body.appendChild(h("div", { cls: "usage-scroll" }, table));
        var csv = h("button", { type: "button", cls: "btn small", text: "Export CSV", on: { click: function () {
          C.api("GET", "/api/usage/csv?period=" + UI.period + "&slice=" + UI.slice).then(function (r) { download(r.filename, r.csv); }).catch(C.fail);
        } } });
        body.appendChild(h("div", { cls: "row" }, csv, h("span", { cls: "hint", text: "Prices are dated " + v.prices_updated + ". Edit them in Settings, Advanced." })));
        body.appendChild(h("h4", { text: "How these numbers are made" }));
        var ul = h("ul");
        v.notes.forEach(function (n) { ul.appendChild(h("li", { text: n })); });
        body.appendChild(ul);
      }).catch(function (e) { head.textContent = (e && e.message) || "Could not load the usage numbers."; });
    }
    load();
    return box;
  }

  /* the price table and electricity numbers, for Settings > Advanced */
  function pricesEditor() {
    var box = h("div", { cls: "usage-prices" });
    box.appendChild(h("h4", { text: "Usage prices (estimates)" }));
    var holder = h("div"); box.appendChild(holder);
    function load() {
      return C.api("GET", "/api/usage/prices").then(function (p) {
        C.clear(holder);
        holder.appendChild(h("p", { cls: "hint", text: "Dollars per million tokens, dated " + p.updated + ". Used only for the savings estimates on the Activity screen." }));
        var inputs = [];
        var table = h("table", { cls: "usage-table" });
        table.appendChild(h("thead", null, h("tr", null, ["Model", "Input", "Output", "Cached input", "Compare with"].map(function (t) { return h("th", { text: t, scope: "col" }); }))));
        var tb = h("tbody"), cmp = p.compare_to;
        p.models.forEach(function (m) {
          var row = { m: m };
          ["in", "out", "cache"].forEach(function (k) { row[k] = h("input", { type: "number", min: "0", max: "1000", step: "0.01", value: String(m[k]), attrs: { "aria-label": m.label + " " + k } }); });
          var radio = h("input", { type: "radio", name: "usage-cmp", checked: m.id === cmp, attrs: { "aria-label": "Compare savings with " + m.label } });
          radio.addEventListener("change", function () { cmp = m.id; });
          inputs.push(row);
          tb.appendChild(h("tr", null, h("td", { text: m.label }), h("td", null, row.in), h("td", null, row.out), h("td", null, row.cache), h("td", null, radio)));
        });
        table.appendChild(tb);
        holder.appendChild(h("div", { cls: "usage-scroll" }, table));
        var watts = h("input", { type: "number", min: "0", max: "20000", step: "1", value: String(p.watts), attrs: { "aria-label": "Extra power while the model works (watts, a guess)" } });
        var kwh = h("input", { type: "number", min: "0", max: "10", step: "0.01", value: String(p.kwh_price), attrs: { "aria-label": "Electricity price per kWh in dollars (a guess)" } });
        holder.appendChild(C.field("Extra power while the model works (watts, a guess)", watts));
        holder.appendChild(C.field("Electricity price per kWh in dollars (a guess)", kwh));
        var save = h("button", { type: "button", cls: "btn primary", text: "Save prices", on: { click: function () {
          var body = { compare_to: cmp, watts: Number(watts.value), kwh_price: Number(kwh.value), updated: p.updated, models: inputs.map(function (r) {
            return { id: r.m.id, label: r.m.label, provider: r.m.provider, match: r.m.match, "in": Number(r.in.value), out: Number(r.out.value), cache: Number(r.cache.value) };
          }) };
          C.api("PUT", "/api/usage/prices", body).then(function () { C.toast("Saved"); load(); }).catch(C.fail);
        } } });
        var reset = h("button", { type: "button", cls: "btn small", text: "Back to the built-in prices", on: { click: function () {
          C.api("DELETE", "/api/usage/prices").then(function () { C.toast("Prices reset"); load(); }).catch(C.fail);
        } } });
        holder.appendChild(h("div", { cls: "row" }, save, reset));
      }).catch(function (e) { C.clear(holder); holder.appendChild(h("p", { cls: "status-bad", text: (e && e.message) || "Could not load the prices" })); });
    }
    load();
    return box;
  }

  /* build 81: the project tokens panel opens the Usage card on a chosen period and grouping ({ period: "day"|"week"|"month", slice: "model"|"project"|"caller"|"job" }); the next card() starts there */
  function setView(v) {
    v = v || {};
    if (["day", "week", "month"].indexOf(v.period) >= 0) UI.period = v.period;
    if (["model", "project", "caller", "job"].indexOf(v.slice) >= 0) UI.slice = v.slice;
    UI.reveal = true;
  }

  window.TrigamiUsage = { init: function (helpers) { C = helpers; }, setView: setView, card: function () { return card(); }, pricesEditor: function () { return pricesEditor(); } };
})();
