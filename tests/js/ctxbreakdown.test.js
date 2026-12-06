"use strict";
/* The context breakdown (trigami/ui/static/ctxbreakdown.js). Run by tests/test_build61_context.py, or:
   node --test tests/js/ctxbreakdown.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const C = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "ctxbreakdown.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

const ev = (over) => Object.assign({ pct: 40, used: 400, window: 1000, compact_at: 80, can_compact: true,
  parts: { instructions: 100, tools: 80, notes: 20, conversation: 150, tool_results: 50, buffer: 200, free: 400 } }, over);

function nodesOf(root) { const out = []; walk(root, (n) => out.push(n)); return out; }

test("view: seven rows that add up to the window, in tokens and percent", () => {
  const v = C.view(ev(), { running: true });
  assert.equal(v.rows.length, 7);
  assert.equal(v.sum, 1000);
  assert.equal(v.total, 1000);
  assert.equal(v.rows[0].label, "Instructions");
  assert.equal(v.rows[5].label, "Compaction buffer");
  assert.equal(Math.round(v.rows.reduce((a, r) => a + r.pct, 0)), 100);
});

test("view: nothing without parts or a window", () => {
  assert.equal(C.view(null), null);
  assert.equal(C.view({ pct: 3, window: 100 }), null);
  assert.equal(C.view(ev({ window: 0 })), null);
});

test("compact button state: running, pending, nothing to compact, idle", () => {
  assert.equal(C.view(ev(), { running: true }).canCompact, true);
  assert.equal(C.view(ev(), { running: true, pending: true }).canCompact, false);
  assert.equal(C.view(ev({ can_compact: false }), { running: true }).canCompact, false);
  assert.match(C.view(ev({ can_compact: false }), { running: true }).hint, /Nothing to compact/);
  assert.equal(C.view(ev(), { running: false }).canCompact, false);
});

test("render: rows, one call per press, a disabled button when it cannot compact", () => {
  const panel = fakeDoc.createElement("div");
  let calls = 0;
  C.render(panel, C.view(ev(), { running: true }), () => { calls++; }, fakeDoc);
  assert.equal(nodesOf(panel).filter((n) => /\bctx-row\b/.test(n.className || "")).length, 7);
  const btn = nodesOf(panel).find((n) => n.tagName === "button");
  assert.ok(btn && !btn.disabled);
  btn.fire("click");
  btn.fire("click");
  assert.equal(calls, 1);
  const p2 = fakeDoc.createElement("div");
  C.render(p2, C.view(ev(), { running: false }), null, fakeDoc);
  assert.ok(nodesOf(p2).find((n) => n.tagName === "button").disabled);
});

test("compactNote adds the before and after sizes", () => {
  assert.equal(C.compactNote("Summarized older steps to make room", {}), "Summarized older steps to make room");
  assert.match(C.compactNote("Summarized older steps to make room", { tokens_before: 12000, tokens_after: 3000 }), /12,000 tokens before, 3,000 after/);
});

test("fmtPct: a non-zero part that rounds to zero reads <0.1%", () => {
  assert.equal(C.fmtPct(0), "0%");
  assert.equal(C.fmtPct(0.01), "<0.1%");
  assert.equal(C.fmtPct(0.049), "<0.1%");
  assert.equal(C.fmtPct(0.05), "0.1%");
  assert.equal(C.fmtPct(3), "3%");
  assert.equal(C.fmtPct(42.4), "42%");
});
