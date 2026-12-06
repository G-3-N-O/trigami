"use strict";
/* The one progress line on the chat screen (meters.js stepView, separators, joinParts; markup in index.html), build 81. Run with:
   node --test tests/js/progress_line.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const M = require(path.join(STATIC, "meters.js"));
const HTML = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
const CSS = fs.readFileSync(path.join(STATIC, "app.css"), "utf8");

test("the step text names the step and the limit the run is under", () => {
  const v = M.stepView(142, 150, 2);
  assert.equal(v.text, "Step 142 of 150");
  assert.equal(v.sr, "Step 142 of 150, the run's current limit.");
  assert.equal(v.near, false);
});

test("the count turns to the warning color inside the wrap-up margin: limit - step < wrap, the agent's own test", () => {
  assert.equal(M.stepView(147, 150, 2).near, false);
  assert.equal(M.stepView(148, 150, 2).near, false);   // two left: the wrap-up note is not out yet
  assert.equal(M.stepView(149, 150, 2).near, true);    // one left
  assert.equal(M.stepView(150, 150, 2).near, true);
  assert.equal(M.stepView(148, 150, 3).near, true);    // a wider margin from the agent moves it
  assert.equal(M.stepView(148, 150, 3).sr, "Step 148 of 150, the run's current limit. The limit is close.");
});

test("a missing or bad margin falls back to the agent's default of 2", () => {
  assert.equal(M.DEFAULT_WRAP, 2);
  assert.equal(M.stepView(149, 150).near, true);
  assert.equal(M.stepView(148, 150, 0).near, false);
  assert.equal(M.stepView(149, 150, "x").near, true);
});

test("the limit changing mid-run changes the second number and clears the warning", () => {
  assert.equal(M.stepView(149, 150, 2).near, true);
  const raised = M.stepView(151, 200, 2);   // the earned raise: 150 -> 200
  assert.equal(raised.text, "Step 151 of 200");
  assert.equal(raised.near, false);
});

test("numbers that are not known give no counter", () => {
  for (const [s, l] of [[0, 150], [1, 0], [null, 150], [3, undefined], ["a", 5], [-1, 10], [1.5, 10], [NaN, 10]]) assert.equal(M.stepView(s, l, 2), null, String([s, l]));
});

test("separators follow only a shown part that has a shown part after it", () => {
  assert.deepEqual(M.separators([true, true, true, true]), [true, true, true, false]);
  assert.deepEqual(M.separators([false, true, true, true]), [false, true, true, false]);   // no run: no step, the line starts at the next part
  assert.deepEqual(M.separators([true, false, true, true]), [true, false, true, false]);   // files missing: no dot where it would have been
  assert.deepEqual(M.separators([true, true, true, false]), [true, true, false, false]);   // project chip missing: no dot at the end
  assert.deepEqual(M.separators([false, false, false, true]), [false, false, false, false]);
  assert.deepEqual(M.separators([false, false, false, false]), [false, false, false, false]);
  assert.deepEqual(M.separators([]), []);
});

test("the full line reads in order, and a missing part leaves no dangling dot", () => {
  const step = M.stepView(142, 150, 2).text;
  const files = "Files: 10 changed, 121.0 KB (+25.0 KB in the last 5 min)";
  const speed = "Last reply 41 tok/s", ctx = "Context 40%", tok = "Project 4.2M tokens";
  assert.equal(M.joinParts([step, files, speed, ctx, tok]),
    "Step 142 of 150 · Files: 10 changed, 121.0 KB (+25.0 KB in the last 5 min) · Last reply 41 tok/s · Context 40% · Project 4.2M tokens");
  assert.equal(M.joinParts(["", "", speed, ctx, tok]), "Last reply 41 tok/s · Context 40% · Project 4.2M tokens");
  assert.equal(M.joinParts([step, "", "", ctx, ""]), "Step 142 of 150 · Context 40%");
  assert.equal(M.joinParts([null, undefined, " "]), "");
  assert.equal(M.joinParts(), "");
});

test("the speed and the Context meter keep a class that lets the dot sit between them", () => {
  const doc = { createElement: (tag) => ({ tag, className: "", children: [], attrs: {}, style: {}, textContent: "", appendChild(c) { this.children.push(c); }, setAttribute(k, v) { this.attrs[k] = v; } }) };
  const host = doc.createElement("span");
  M.render(host, { live: false, rate: 41, exact: true }, M.contextView({ pct: 40, window: 1000 }), doc);
  assert.match(host.children[0].className, /\bmeter-gauge\b.*\bhas-next\b/);
  const alone = doc.createElement("span");
  M.render(alone, { live: false, rate: 41, exact: true }, null, doc);
  assert.doesNotMatch(alone.children[0].className, /has-next/);
});

test("markup: one progress line in each layout, parts in the right order, and no second files line under the Steps toggle", () => {
  const order = (html, ids) => ids.map((id) => html.indexOf('id="' + id + '"'));
  const sl = order(HTML, ["sl-model", "sl-step", "sl-files", "sl-meters", "sl-tokens"]);
  assert.ok(sl.every((n) => n > 0), String(sl));
  assert.deepEqual(sl.slice().sort((a, b) => a - b), sl);
  const ch = order(HTML, ["chat-step", "chat-files", "chat-meters", "chat-tokens"]);
  assert.ok(ch.every((n) => n > 0), String(ch));
  assert.deepEqual(ch.slice().sort((a, b) => a - b), ch);
  assert.ok(!HTML.includes('id="live-files-line"'), "the duplicate under the Simple/Detailed toggle is gone");
  for (const id of ["sl-step", "chat-step"]) {
    const tag = HTML.match(new RegExp('<span id="' + id + '"[^>]*>'))[0];
    assert.match(tag, /\bhidden\b/, id + " starts hidden");
    assert.doesNotMatch(tag, /aria-live/, "the counter is not a live region: it would read out every step");
  }
  for (const id of ["sl-files", "chat-files"]) {   // the files part is a span that reads as a button, so it can flow across lines with the step
    const tag = HTML.match(new RegExp('<span id="' + id + '"[^>]*>'))[0];
    assert.match(tag, /role="button"/); assert.match(tag, /tabindex="0"/); assert.match(tag, /data-live-files/); assert.match(tag, /aria-controls="files-panel"/);
  }
  assert.match(HTML, /id="sl-step"[^>]*><span class="pl-step-t" aria-hidden="true"><\/span><span class="sr-only"><\/span>/);   // visible text for the eyes, a sentence for a screen reader
});

test("styles: the near-limit color is the one the Context meter uses, and the line wraps", () => {
  assert.match(CSS, /\.pl-step\.near \{ color: var\(--coral\); \}/);
  assert.match(CSS, /\.meter-ctx\.near \.meter-fill \{ background: var\(--coral\); \}/);
  assert.match(CSS, /\.pl-part \{[^}]*min-width: 0;[^}]*max-width: 100%;/);
  assert.match(CSS, /\.sl-line, \.chat-pline \{ display: block;[^}]*min-width: 0;[^}]*overflow-wrap: anywhere;/);   // parts flow like words: the line wraps, never scrolls sideways
  assert.match(CSS, /body\[data-layout="clean"\] \.chat-pline \{ display: none !important; \}/);
});
