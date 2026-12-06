"use strict";
/* The shelf's Settings section and the line under a run card (trigami/ui/static/shelf.js).
   Run by: node --test tests/js/shelf.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const S = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "shelf.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

test("the saved line says 1 manual or N manuals, and nothing for 0", () => {
  assert.equal(S.savedLine(1), "Saved 1 manual to the shelf");
  assert.equal(S.savedLine(2), "Saved 2 manuals to the shelf");
  assert.equal(S.savedLine(0), "");
});

test("a row shows title, device, version, date, size and address as plain text", () => {
  const t = S.rowText({ title: "Router manual", device: "X200", version: "2.1", saved: 1763251200, size: 2097152, source: "https://example.com/m" });
  assert.match(t, /Router manual \(X200 2\.1\), saved 2025-11-16, 2\.0 MB, from https:\/\/example\.com\/m/);
});

test("the automatic list has a Remove button per entry and an empty note", () => {
  const removed = [];
  global.document = undefined;
  const box = S.list(fakeDoc, [{ id: 3, title: "A", saved: 0, size: 10, source: "https://a.example/x" }], "none", (e) => removed.push(e.id));
  const btns = []; walk(box, (n) => { if (n.tagName === "button") btns.push(n); });
  assert.equal(btns.length, 1);
  btns[0].fire("click");
  assert.deepEqual(removed, [3]);
  assert.match(S.list(fakeDoc, [], "Nothing was added automatically.", () => {}).textContent, /Nothing was added automatically/);
});

test("build 73 (item 136): the shelf is named with what it holds, with one line of explanation", () => {
  const fs = require("node:fs");
  assert.equal(S.SHELF_NAME, "Reference shelf (saved manuals and pages)");
  assert.equal(S.EXPLAIN, "Pages and manuals you save here are kept on this computer so Trigami can look things up in them later.");
  const src = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "shelf.js"), "utf8");
  assert.match(src, /"Save the last page I read to the reference shelf \(saved manuals and pages\)"/);
  assert.match(src, /el\(doc, "h2", "", SHELF_NAME\)/);
  assert.match(src, /!explainedBefore\(\)\) \{ box\.appendChild\(el\(doc, "p", "hint", EXPLAIN\)\); markExplained\(\)/);
});

test("it registers a Memory settings section and a card footer", () => {
  const T = {};
  S.register(T);
  assert.equal(T.settingsSections[0].id, "shelf");
  assert.equal(typeof T.cardFooter[0], "function");
});
