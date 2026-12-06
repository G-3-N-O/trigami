"use strict";
/* Tokens used in this project (trigami/ui/static/projtokens.js), build 81. Run with:
   node --test tests/js/projtokens.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const P = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "projtokens.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

const R = (over) => Object.assign({
  label: "All time", read: 3000000, cached: 2000000, written: 1213877, tokens: 4213877, calls: 120, runs: 14, estimated: false,
  used_for: [
    { key: "main", label: "Main steps", tip: "The model's work steps", tokens: 3000000, calls: 80, pct: 71.2 },
    { key: "review", label: "Reviews", tip: "Second looks", tokens: 1000000, calls: 30, pct: 23.7 },
    { key: "summary", label: "Summaries", tip: "Chat summaries", tokens: 213877, calls: 10, pct: 5.1 },
    { key: "tiny", label: "Manager", tip: "", tokens: 12, calls: 1, pct: 0.0003 }],
  by_model: [
    { model: "qwen3-coder", local: true, provider: "", tokens: 3500000, read: 0, cached: 0, written: 0, calls: 100, usd: null },
    { model: "claude-sonnet-5-5", local: false, provider: "Anthropic", tokens: 713877, read: 0, cached: 0, written: 0, calls: 20, usd: 1.234 }],
  usd_total: 1.234,
  top: [1, 2, 3, 4, 5, 6].map((i) => ({ id: "abcdef" + i, kind: i === 2 ? "run" : "chat", title: i === 3 ? "Deleted chat" : "Chat " + i, tokens: 1000 * i, runs: 1, last: "2026-11-20T10:00:00" }))
}, over || {});
const resp = (over) => Object.assign({ project: { id: "p1", name: "Demo" }, tokens: 4213877, ranges: { today: R({ label: "Today", tokens: 5000, calls: 3, runs: 1, usd_total: 0, by_model: [] }),
  week: R({ label: "Last 7 days", tokens: 900000 }), all: R() }, not_recorded_before: "1.18.0", prices_updated: "2026-11-01", updated: "2026-11-20T10:00:00" }, over || {});

function nodes(root) { const out = []; walk(root, (n) => out.push(n)); return out; }
const cls = (n, c) => new RegExp("(^|\\s)" + c + "(\\s|$)").test(n.className || "");
const byClass = (root, c) => nodes(root).filter((n) => cls(n, c));
const texts = (root) => nodes(root).filter((n) => !n.children.length && n.textContent).map((n) => n.textContent);

test("fmtCompact edges", () => {
  const want = [[0, "0"], [999, "999"], [1000, "1.0k"], [1500, "1.5k"], [9999, "10k"], [10000, "10k"], [999999, "1.0M"], [1e6, "1.0M"], [4213877, "4.2M"], [1e9, "1.0B"],
    [999999999, "1.0B"], [12345, "12k"], [999499, "999k"], [-5, "0"], [NaN, "0"], [null, "0"]];
  want.forEach(([n, s]) => assert.equal(P.fmtCompact(n), s, String(n)));
});

test("fmtFull groups digits", () => {
  assert.equal(P.fmtFull(4213877), "4,213,877");
  assert.equal(P.fmtFull(0), "0");
  assert.equal(P.fmtFull(999.6), "1,000");
});

test("fmtPct: tiny, one decimal below 10, whole from 10", () => {
  assert.equal(P.fmtPct(0), "0%");
  assert.equal(P.fmtPct(0.01), "<0.1%");
  assert.equal(P.fmtPct(0.05), "0.1%");
  assert.equal(P.fmtPct(3.25), "3.3%");
  assert.equal(P.fmtPct(9.94), "9.9%");
  assert.equal(P.fmtPct(10), "10%");
  assert.equal(P.fmtPct(71.2), "71%");
  assert.equal(P.fmtPct(100), "100%");
});

test("barWidth: clamped, never invisible when non-zero", () => {
  assert.equal(P.barWidth(0), 0);
  assert.equal(P.barWidth(-4), 0);
  assert.equal(P.barWidth(NaN), 0);
  assert.equal(P.barWidth(0.0003), 2);
  assert.equal(P.barWidth(50), 50);
  assert.equal(P.barWidth(250), 100);
});

test("chip text and tip", () => {
  assert.equal(P.chipText(4213877), "Project 4.2M tokens");
  assert.equal(P.chipText(0), "Project 0 tokens");
  assert.equal(P.chipText(1), "Project 1 token");
  assert.equal(P.chipText(null), "Project tokens");
  assert.equal(P.chipTip(4213877), "4,213,877 tokens used in this project so far, across all its chats and jobs. Click for the breakdown.");
  assert.match(P.chipTip(undefined), /Click for the breakdown/);
  assert.equal(P.cardText(4213877), "4.2M tokens");
  assert.equal(P.cardTip(4213877), "4,213,877 tokens used in this project so far.");
});

test("panelView: each range, shares add up, rows capped", () => {
  const r = resp();
  const all = P.panelView(r, "all");
  assert.equal(all.range, "all");
  assert.equal(all.headline, "Tokens for Demo");
  assert.equal(all.totalText, "4.2M tokens");
  assert.equal(all.tabs.length, 3);
  assert.deepEqual(all.tabs.map((t) => t.on), [false, false, true]);
  assert.equal(all.grid[0].value, "3.0M");
  assert.equal(all.grid[0].sub, "of which cached 2.0M");
  assert.equal(all.used.length, 4);
  assert.equal(all.used[0].pctText, "71%");
  assert.equal(all.used[3].pctText, "<0.1%");
  assert.equal(all.used[3].width, 2);
  assert.equal(all.models[0].where, "Local");
  assert.equal(all.models[0].usdText, "");
  assert.equal(all.models[1].where, "Anthropic");
  assert.equal(all.models[1].usdText, "about $1.23 (estimate)");
  assert.equal(all.usdLine, "Paid models in this range: about $1.23 (estimate). Prices from the table dated 2026-11-01.");
  assert.equal(all.top.length, 5);
  assert.equal(all.top[1].title, "Run abcdef");
  assert.equal(all.top[2].title, "Deleted chat");
  const today = P.panelView(r, "today");
  assert.equal(today.range, "today");
  assert.equal(today.totalText, "5.0k tokens");
  assert.equal(today.usdLine, "");
  assert.equal(today.models.length, 0);
  assert.equal(P.panelView(r, "week").tabs[1].label, "Last 7 days");
  assert.equal(P.panelView(r, "bogus").range, "all");
});

test("panelView: empty and broken responses", () => {
  assert.equal(P.panelView(null, "all"), null);
  assert.equal(P.panelView({}, "all"), null);
  const empty = resp({ ranges: { today: R({ tokens: 0, calls: 0, runs: 0, used_for: [], by_model: [], top: [], usd_total: 0 }),
    week: R({ tokens: 0, calls: 0, runs: 0, used_for: [], by_model: [], top: [], usd_total: 0 }), all: R({ tokens: 0, calls: 0, runs: 0, used_for: [], by_model: [], top: [], usd_total: 0 }) } });
  const v = P.panelView(empty, "all");
  assert.equal(v.empty, true);
  const panel = fakeDoc.createElement("div");
  P.render(panel, v, fakeDoc, {});
  assert.ok(texts(panel).includes("Nothing recorded for this project yet."));
  assert.equal(byClass(panel, "ptok-grid").length, 0);
});

test("render: sections, words, and no markup sinks", () => {
  const panel = fakeDoc.createElement("div");
  let range = null, opened = 0;
  P.render(panel, P.panelView(resp(), "all"), fakeDoc, { onRange: (k) => { range = k; }, onOpenUsage: () => { opened++; } });
  const t = texts(panel);
  ["Tokens for Demo", "What they were used for", "By model", "Top chats", "Read", "Written", "Model calls", "Runs", "Local", "Anthropic", "Open full usage",
    "Summaries, skill drafts, Wisdom reviews and job planning are counted from 1.18.0 on; earlier ones were not recorded.",
    "What fills this chat's context right now: click the Context meter."].forEach((s) => assert.ok(t.includes(s), s));
  assert.ok(t.includes("of which cached 2.0M"));
  assert.ok(!t.includes("Some counts are estimated from text length."));
  assert.equal(byClass(panel, "ptok-userow").length, 4);
  assert.equal(byClass(panel, "ptok-toprow").length, 5);
  const fills = byClass(panel, "ptok-fill");
  assert.equal(fills[0].style.width, "71.2%");
  assert.equal(fills[3].style.width, "2%");
  const tabs = nodes(panel).filter((n) => n.tagName === "button" && n.getAttribute("role") === "tab");
  assert.equal(tabs.length, 3);
  assert.equal(tabs[2].getAttribute("aria-selected"), "true");
  tabs[0].fire("click");
  assert.equal(range, "today");
  nodes(panel).find((n) => n.getAttribute && n.getAttribute("data-action") === "open-usage").fire("click");
  assert.equal(opened, 1);
  nodes(panel).forEach((n) => assert.ok(!("innerHTML" in n) || n.innerHTML === undefined));
  assert.ok(!/innerHTML|insertAdjacentHTML|document\.write|eval\(/.test(fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "projtokens.js"), "utf8")));
});

test("render: estimated note, paid line only with a total, loading and error", () => {
  const r = resp(); r.ranges.all.estimated = true; r.ranges.all.usd_total = 0;
  const panel = fakeDoc.createElement("div");
  P.render(panel, P.panelView(r, "all"), fakeDoc, {});
  const t = texts(panel);
  assert.ok(t.includes("Some counts are estimated from text length."));
  assert.ok(!t.some((s) => /^Paid models in this range/.test(s)));
  P.render(panel, P.loadingView(), fakeDoc, {});
  assert.deepEqual(texts(panel), ["Loading..."]);
  P.render(panel, P.errorView("boom"), fakeDoc, {});
  assert.deepEqual(texts(panel), ["Could not load the numbers.", "boom"]);
});

/* ---- mount ---- */
function makeEnv(over) {
  const listeners = {};
  const body = fakeDoc.createElement("body");
  const doc = Object.assign(Object.create(fakeDoc), { body, addEventListener: (e, f) => { (listeners[e] = listeners[e] || []).push(f); } });
  const fire = (e, ev) => (listeners[e] || []).forEach((f) => f(ev));
  const chips = [fakeDoc.createElement("button"), fakeDoc.createElement("button")];
  chips.forEach((c) => c.setAttribute("data-ptok-chip", "1"));
  const calls = [];
  const state = { project: { id: "p1", name: "Demo" }, running: false, visible: true, timers: [], other: 0, usage: 0, failTotals: false, resp: resp(), totals: { p1: 4213877 } };
  const opts = Object.assign({
    chips,
    api: (m, p) => { calls.push(p); if (p === "/api/usage/projects") return state.failTotals ? Promise.reject(new Error("x")) : Promise.resolve({ totals: state.totals, updated: "now" });
      if (p === "/api/usage/project") return Promise.resolve(state.resp); return Promise.reject(new Error("nope")); },
    getProject: () => state.project, isRunning: () => state.running, isVisible: () => state.visible,
    openUsage: () => { state.usage++; }, closeOther: () => { state.other++; }, every: (fn, ms) => { state.timers.push({ fn, ms }); }
  }, over || {});
  return { doc, fire, chips, calls, state, opts, M: P.mount(opts, doc) };
}
const tick = () => new Promise((r) => setImmediate(r));

test("mount: chip shows the project's number, hides without a project, keeps the last number on failure", async () => {
  const e = makeEnv();
  assert.equal(e.chips[0].textContent, "Project tokens");
  await e.M.refresh();
  assert.equal(e.chips[0].textContent, "Project 4.2M tokens");
  assert.equal(e.chips[1].getAttribute("aria-label"), "4,213,877 tokens used in this project so far, across all its chats and jobs.");
  assert.match(e.chips[0].getAttribute("title"), /Click for the breakdown\.$/);
  e.state.failTotals = true;
  await e.M.refresh();
  assert.equal(e.chips[0].textContent, "Project 4.2M tokens");
  e.state.project = null;
  await e.M.refresh();
  assert.equal(e.chips[0].hidden, true);
  assert.equal(e.calls.filter((c) => c === "/api/usage/projects").length, 2);   // no project: no fetch
});

test("mount: a project with no total shows 0, and another project does not show the old number", async () => {
  const e = makeEnv();
  await e.M.refresh();
  e.state.project = { id: "p2", name: "Other" };
  e.M.sync();
  assert.equal(e.chips[0].textContent, "Project tokens");
  await tick();
  assert.equal(e.chips[0].textContent, "Project 0 tokens");
});

test("mount: refreshes asked for during a fetch fold into one follow-up fetch", async () => {
  const e = makeEnv();
  const a = e.M.refresh(), b = e.M.refresh(), c = e.M.refresh();
  await Promise.all([a, b, c]);
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(e.calls.filter((x) => x === "/api/usage/projects").length, 2);
});

test("mount: polls every 30 s only while running and visible", async () => {
  const e = makeEnv();
  assert.equal(e.state.timers.length, 1);
  assert.equal(e.state.timers[0].ms, 30000);
  const n = () => e.calls.filter((c) => c === "/api/usage/projects").length;
  e.state.timers[0].fn(); await tick();
  assert.equal(n(), 0);                       // idle
  e.state.running = true; e.state.visible = false;
  e.state.timers[0].fn(); await tick();
  assert.equal(n(), 0);                       // hidden tab
  e.state.visible = true;
  e.state.timers[0].fn(); await tick();
  assert.equal(n(), 1);
});

test("mount: click opens the panel and closes the other one, tabs switch, Escape and outside click close", async () => {
  const e = makeEnv();
  e.fire("click", { target: e.chips[0] });
  const panel = e.M.panel();
  assert.equal(panel.hidden, false);
  assert.equal(panel.getAttribute("role"), "dialog");
  assert.equal(panel.getAttribute("aria-label"), "Project tokens");
  assert.equal(e.state.other, 1);
  assert.deepEqual(texts(panel), ["Loading..."]);
  await tick();
  assert.ok(texts(panel).includes("Tokens for Demo"));
  assert.equal(e.M.getRange(), "all");
  const tab = nodes(panel).find((n) => n.getAttribute && n.getAttribute("data-range") === "today");
  tab.fire("click");
  assert.equal(e.M.getRange(), "today");
  assert.ok(texts(panel).includes("5.0k tokens"));
  // a click inside the panel keeps it open
  const inner = byClass(panel, "ptok-title")[0]; inner.parentNode = panel;
  e.fire("click", { target: inner });
  assert.equal(e.M.isOpen(), true);
  // the Context meter closes it
  const meter = fakeDoc.createElement("span"); meter.setAttribute("data-meter", "context");
  e.fire("click", { target: meter });
  assert.equal(e.M.isOpen(), false);
  assert.equal(panel.hidden, true);
  // reopen: the chosen range is remembered; Escape closes
  e.fire("click", { target: e.chips[1] });
  assert.equal(e.M.getRange(), "today");
  e.fire("keydown", { key: "Escape" });
  assert.equal(e.M.isOpen(), false);
  // outside click closes
  e.fire("click", { target: e.chips[0] });
  e.fire("click", { target: fakeDoc.createElement("div") });
  assert.equal(e.M.isOpen(), false);
  // the chip click toggles
  e.fire("click", { target: e.chips[0] });
  e.fire("click", { target: e.chips[0] });
  assert.equal(e.M.isOpen(), false);
});

test("mount: Open full usage closes the panel and calls the page", async () => {
  const e = makeEnv();
  e.fire("click", { target: e.chips[0] });
  await tick();
  nodes(e.M.panel()).find((n) => n.getAttribute && n.getAttribute("data-action") === "open-usage").fire("click");
  assert.equal(e.state.usage, 1);
  assert.equal(e.M.isOpen(), false);
});

test("mount: a failed load says so, and a good load fixes the chip number", async () => {
  const e = makeEnv({ api: (m, p) => (p === "/api/usage/project" ? Promise.reject(new Error("agent is busy")) : Promise.resolve({ totals: {} })) });
  e.fire("click", { target: e.chips[0] });
  await tick();
  assert.deepEqual(texts(e.M.panel()), ["Could not load the numbers.", "agent is busy"]);
  const e2 = makeEnv();
  e2.fire("click", { target: e2.chips[0] });
  await tick();
  assert.equal(e2.chips[0].textContent, "Project 4.2M tokens");
});

test("mount: no project, no panel", () => {
  const e = makeEnv();
  e.state.project = null;
  e.fire("click", { target: e.chips[0] });
  assert.equal(e.M.isOpen(), false);
});

test("mount: sync refetches only when the project changes", async () => {
  const e = makeEnv();
  e.M.sync(); await tick();
  e.M.sync(); await tick();
  assert.equal(e.calls.filter((c) => c === "/api/usage/projects").length, 1);
  e.state.project = { id: "p2", name: "Two" };
  e.M.sync(); await tick();
  assert.equal(e.calls.filter((c) => c === "/api/usage/projects").length, 2);
});

test("build 82: the chip follows the project id, so a rename keeps the number", async () => {
  const e = makeEnv();
  await e.M.refresh();
  assert.equal(e.chips[0].textContent, "Project 4.2M tokens");
  e.state.project = { id: "p1", name: "Renamed" };   // same id, new name
  e.M.sync(); await tick();
  assert.equal(e.chips[0].textContent, "Project 4.2M tokens");
  e.state.totals = { p1: 100, p2: 7777777 };          // two projects: each reads its own id
  e.state.project = { id: "p2", name: "Renamed" };    // same name as p1's new name
  e.M.sync(); await tick();
  assert.equal(e.chips[0].textContent, "Project 7.8M tokens");
});
