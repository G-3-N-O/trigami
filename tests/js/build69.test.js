"use strict";
/* Build 69 (package A0): the plug-in registries on window.Trigami in app.js.
   The block between the A0-PURE markers is cut out and run with no page.
   Run with: node --test tests/js/build69.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
const BLOCK = SRC.slice(SRC.indexOf("/* A0-PURE-BEGIN"), SRC.indexOf("/* A0-PURE-END */"));
assert.ok(BLOCK.length > 1000, "markers found");
const A = new Function(BLOCK + "; return { trigamiRegistry, trigamiCall, trigamiSections, trigamiMenuItems, trigamiStatusText, trigamiSseHandle, trigamiSseTypes };")();

test("the registry is created once and a plug-in that loaded first is kept", () => {
  const root = { Trigami: { statusLine: [() => "early"], sse: { late_event: () => {} }, other: 7 } };
  const T = A.trigamiRegistry(root);
  assert.equal(T, root.Trigami);
  assert.equal(T.statusLine.length, 1);
  assert.deepEqual(T.settingsSections, []);
  assert.deepEqual(T.cardFooter, []);
  assert.deepEqual(T.composerMenu, []);
  assert.equal(typeof T.sse.late_event, "function");
  assert.equal(T.other, 7);
  assert.equal(A.trigamiRegistry(root), T);
});

test("a broken registry value is repaired, not trusted", () => {
  const T = A.trigamiRegistry({ Trigami: { cardFooter: "nope", sse: 5 } });
  assert.deepEqual(T.cardFooter, []);
  assert.equal(Object.getPrototypeOf(T.sse), null);   /* a map with no prototype: "constructor" and "__proto__" are not handlers */
  assert.deepEqual(Object.keys(T.sse), []);
  assert.equal(A.trigamiSseHandle({ sse: {} }, "constructor", 1, 1), false);
});

test("a throwing plug-in does not stop the others", () => {
  const seen = [];
  const out = A.trigamiCall([() => { throw new Error("x"); }, "not a function", (a, b) => { seen.push([a, b]); return 3; }], [1, 2]);
  assert.deepEqual(seen, [[1, 2]]);
  assert.deepEqual(out, [3]);
});

test("settings sections come back for their own tab only, and only when they can render", () => {
  const T = A.trigamiRegistry({});
  T.settingsSections.push({ tab: "general", render() {} }, { tab: "safety", render() {} }, { tab: "general" }, null);
  assert.equal(A.trigamiSections(T, "general").length, 1);
  assert.equal(A.trigamiSections(T, "memory").length, 0);
});

test("composer menu items need a label and a click function", () => {
  const T = A.trigamiRegistry({});
  T.composerMenu.push({ label: "A", onClick() {} }, { label: "", onClick() {} }, { label: "B" }, { onClick() {} });
  assert.deepEqual(A.trigamiMenuItems(T).map((m) => m.label), ["A"]);
});

test("status line text joins what the slots return, drops empties and non-text, and cuts long text", () => {
  const T = A.trigamiRegistry({});
  T.statusLine.push(() => "one", () => "", () => 5, () => { throw new Error("x"); }, () => "t".repeat(100));
  assert.equal(A.trigamiStatusText(T, {}), "one | " + "t".repeat(60));
  assert.equal(A.trigamiStatusText(A.trigamiRegistry({}), {}), "");
});

test("an unknown SSE event reaches its handler with the data and the id; a missing or throwing handler is harmless", () => {
  const T = A.trigamiRegistry({});
  const got = [];
  T.sse.vault_changed = (d, id) => got.push([d, id]);
  T.sse.boom = () => { throw new Error("x"); };
  assert.equal(A.trigamiSseHandle(T, "vault_changed", { n: 1 }, 9), true);
  assert.deepEqual(got, [[{ n: 1 }, 9]]);
  assert.equal(A.trigamiSseHandle(T, "boom", {}, 1), true);
  assert.equal(A.trigamiSseHandle(T, "nobody", {}, 1), false);
});

test("only types the page does not already know are listened for", () => {
  const T = A.trigamiRegistry({});
  T.sse.run_end = () => {};
  T.sse.vault_changed = () => {};
  T.sse.junk = "text";
  assert.deepEqual(A.trigamiSseTypes(T, ["run_end", "hello"]), ["vault_changed"]);
});

test("app.js wires every registry at its place", () => {
  assert.match(SRC, /trigamiSections\(TRI, tab\)\.forEach/);          // Settings tabs
  assert.match(SRC, /trigamiCall\(TRI\.cardFooter, \[n, c,/);          // run cards
  assert.match(SRC, /function renderComposerMenu\(\)/);                // composer
  assert.match(SRC, /trigamiStatusText\(TRI, st\)/);                   // status slot
  assert.match(SRC, /default: trigamiSseHandle\(TRI, type, p/);        // unknown SSE types
  assert.match(SRC, /TRI\.onSse = function/);
});

test("the stub scripts exist, are listed before app.js in the page, and only add comments", () => {
  const html = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
  const REAL = ["diag", "offers", "schedule", "undo", "voice", "vault", "desktop", "catalog", "projectfiles", "shelf"];   /* all real modules now; no stubs left */
  for (const m of ["diag", "offers", "schedule", "undo", "voice", "vault", "desktop", "catalog", "projectfiles", "shelf"]) {
    const body = fs.readFileSync(path.join(STATIC, m + ".js"), "utf8").trim();
    if (!REAL.includes(m)) assert.ok(body.startsWith("/*") && body.endsWith("*/") && body.split("\n").length === 1, m);   /* no stubs left */
    const tag = `<script src="/${m}.js" defer></script>`;
    assert.ok(html.includes(tag), m);
    assert.ok(html.indexOf(tag) < html.indexOf('<script src="/app.js" defer></script>'), m);
  }
});
