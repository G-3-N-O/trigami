"use strict";
/* The speed gauge and the context meter (trigami/ui/static/meters.js).
   Run by tests/test_meters.py, or: node --test tests/js/meters.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const M = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "meters.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

test("speed: nothing is shown before the first reply", () => {
  const g = M.createGauge();
  assert.equal(g.view(1000), null);
  assert.equal(M.gaugeText(g.view(1000)), "");
});

test("speed: a streaming reply is estimated from characters, 4 per token", () => {
  const g = M.createGauge();
  g.start();
  g.delta(400, 10000);          // 100 tokens arrive at t=10s
  assert.deepEqual(g.view(10100), { live: true, rate: null, exact: false });   // too early to measure
  g.delta(400, 12000);          // 200 tokens in 2 s
  const v = g.view(12000);
  assert.equal(v.live, true);
  assert.equal(Math.round(v.rate), 100);
  assert.equal(M.gaugeText(v), "Writing about 100 tok/s");
});

test("speed: when the reply ends, the idle gauge shows that reply's average", () => {
  const g = M.createGauge();
  g.start();
  g.delta(200, 0);
  g.delta(200, 4000);           // 100 tokens over 4 s = 25 tok/s
  g.end(4000);
  const v = g.view(9000);
  assert.equal(v.live, false);
  assert.equal(Math.round(v.rate), 25);
  assert.equal(M.gaugeText(v), "Last reply about 25 tok/s");
  g.start();                    // the next reply has not produced text yet: still the last average
  assert.equal(g.view(9500).live, false);
});

test("speed: the server's own figure wins over the estimate and loses the 'about'", () => {
  const g = M.createGauge();
  g.start();
  g.delta(400, 0); g.delta(400, 2000);
  g.timing(41.234);
  g.end(2000);
  const v = g.view(3000);
  assert.equal(v.exact, true);
  assert.equal(M.gaugeText(v), "Last reply 41 tok/s");
});

test("speed: a server figure the page's clock contradicted shows as 'about' (build 74)", () => {
  const g = M.createGauge();
  g.start();
  g.delta(400, 0); g.delta(400, 2000);
  g.timing(133.3, true);
  g.end(2000);
  assert.equal(g.view(3000).exact, false);
  assert.equal(M.gaugeText(g.view(3000)), "Last reply about 133 tok/s");
  g.start(); g.delta(400, 0); g.timing(41.2); g.end(1000);   // the next reply is exact again
  assert.equal(M.gaugeText(g.view(2000)), "Last reply 41 tok/s");
});

test("speed: a reply too short to measure does not replace the last average; low rates keep a decimal", () => {
  const g = M.createGauge();
  g.start(); g.delta(80, 0); g.delta(80, 8000); g.end(8000);   // 40 tokens over 8 s = 5 tok/s
  assert.equal(M.gaugeText(g.view(9000)), "Last reply about 5.0 tok/s");
  g.start(); g.delta(40, 10000); g.end(10100);                 // 100 ms: ignored
  assert.equal(M.gaugeText(g.view(11000)), "Last reply about 5.0 tok/s");
});

test("speed (build 85, item 238): no number from a window under 1 s or under 32 tokens; the last reliable one stays", () => {
  const g = M.createGauge();
  assert.equal(M.gaugeText(g.view(0)), "");                      // hidden: nothing measured yet
  g.start(); g.delta(400, 0); g.delta(400, 5000); g.end(5000);   // 200 tokens over 5 s = 40 tok/s: shown
  assert.equal(M.gaugeText(g.view(6000)), "Last reply about 40 tok/s");
  g.start(); g.delta(400, 7000); g.delta(400, 7500); g.end(7500); // 500 ms: too short, the 40 stays
  assert.equal(M.gaugeText(g.view(8000)), "Last reply about 40 tok/s");
  g.start(); g.delta(100, 9000); g.delta(60, 12000); g.end(12000); // 40 tokens but... 40 >= 32 over 3 s: shown (13 tok/s)
  assert.equal(M.gaugeText(g.view(13000)), "Last reply about 13 tok/s");
  g.start(); g.delta(60, 14000); g.delta(60, 20000); g.end(20000); // 30 tokens over 6 s: too few tokens, the 13 stays
  assert.equal(M.gaugeText(g.view(21000)), "Last reply about 13 tok/s");
  assert.deepEqual((g.start(), g.delta(60, 30000), g.view(32000)), { live: true, rate: null, exact: false }); // live: too few tokens, no number
});

test("speed (build 85, item 238): an absurd server figure is ignored, a sane one is shown", () => {
  const g = M.createGauge();
  g.start(); g.delta(400, 0); g.delta(400, 5000); g.timing(2500); g.end(5000);   // over 1,500: the page's own estimate is used (40)
  assert.equal(M.gaugeText(g.view(6000)), "Last reply about 40 tok/s");
  g.start(); g.delta(400, 7000); g.delta(400, 12000); g.timing(164.2, true); g.end(12000);
  assert.equal(M.gaugeText(g.view(13000)), "Last reply about 164 tok/s");
});

test("context: hidden when the model has no context window", () => {
  assert.equal(M.contextView(null), null);
  assert.equal(M.contextView({ pct: 10, used: 100, window: 0 }), null);
  assert.equal(M.contextView({ pct: 10, used: 100 }), null);
  const host = fakeDoc.createElement("span");
  M.render(host, null, null, fakeDoc);
  assert.equal(host.hidden, true);
  assert.equal(host.children.length, 0);
});

test("context: percent, tooltip with the compaction threshold, and the near-full flag", () => {
  const v = M.contextView({ pct: 42.4, used: 3392, window: 8000, compact_at: 70 });
  assert.equal(Math.round(v.pct), 42);
  assert.match(v.tip, /3,392 of 8,000 tokens/);
  assert.match(v.tip, /At 70% Trigami summarizes older turns and keeps going\./);
  assert.equal(v.near, false);
  assert.equal(M.contextView({ pct: 71, used: 5680, window: 8000, compact_at: 70 }).near, true);
  assert.equal(M.contextView({ pct: 250, used: 1, window: 8000 }).pct, 100);   // clamped
  assert.match(M.contextView({ pct: 10, used: 800, window: 8000 }).tip, /summarizes older turns and keeps going/);
});

test("render: the gauge and the bar land in the host with accessible attributes and no markup", () => {
  const g = M.createGauge();
  g.start(); g.delta(400, 0); g.delta(400, 2000); g.end(2000);
  const host = fakeDoc.createElement("span");
  M.render(host, g.view(3000), M.contextView({ pct: 33, used: 2640, window: 8000, compact_at: 70 }), fakeDoc);
  assert.equal(host.hidden, false);
  const seen = {};
  walk(host, (n) => { if (n.attrs && n.attrs["data-meter"]) seen[n.attrs["data-meter"]] = n; });
  assert.match(seen.speed.textContent, /tok\/s/);
  assert.match(seen.context.getAttribute("title"), /At 70%/);
  let bar = null, fill = null;
  walk(host, (n) => { if (n.attrs && n.attrs.role === "progressbar") bar = n; if (n.className === "meter-fill") fill = n; });
  assert.equal(bar.getAttribute("aria-valuenow"), "33");
  assert.equal(fill.style.width, "33%");
  assert.match(host.textContent, /33%/);
  // rendering again replaces, never appends
  M.render(host, g.view(3000), M.contextView({ pct: 50, used: 4000, window: 8000 }), fakeDoc);
  assert.equal(host.children.length, 2);
  assert.match(host.textContent, /50%/);
  assert.doesNotMatch(host.textContent, /33%/);
});

test("streaming keeps the context control mounted through speed and context changes", () => {
  const host = fakeDoc.createElement("span");
  const view = pct => M.contextView({pct, window: 8000, compact_at: 70});
  M.render(host, null, view(32), fakeDoc);
  const button = host.firstChild;
  M.render(host, {live:true, rate:25}, view(32), fakeDoc);
  const gauge = host.firstChild;
  assert.equal(host.children[1], button);
  M.render(host, {live:false, rate:42, exact:true}, view(75), fakeDoc);
  assert.equal(gauge, host.firstChild);
  assert.match(gauge.textContent, /Last reply 42/);
  assert.match(button.className, /near/);
  assert.match(button.textContent, /75%/);
  M.render(host, null, view(30), fakeDoc);
  assert.equal(host.firstChild, button);
  assert.doesNotMatch(button.className, /near/);
  M.render(host, null, null, fakeDoc);
  assert.equal(host.firstChild, null);
  assert.equal(host.hidden, true);
  M.render(host, null, view(30), fakeDoc);
  assert.match(host.textContent, /30%/);
});

test("compaction marker wording", () => {
  assert.equal(M.COMPACT_NOTE, "Summarized older steps to make room");
});
