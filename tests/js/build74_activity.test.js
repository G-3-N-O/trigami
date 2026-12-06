"use strict";
/* Build 74 (W3): the reason on a "Blocked" step line (item 145), a recovered write slip in amber (item 146), and the finish check
   event (kind finish_check). Run: node --test tests/js/build74_activity.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const A = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "activity.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

/* ---------- item 145: the short reason on the Blocked line ---------- */
test("blocked: the first sentence of the refusal is shown after the plain 'wanted to' words", () => {
  const out = "braveheart does not unlock Trigami's own settings files ... the command names the config home. Use the project's own folder.";
  const d = A.describe({ name: "shell", args: { command: "python -m pytest -q" }, output: out, status: "denied" });
  assert.equal(d.text, "Blocked: wanted to run the tests (the command names the config home)");
  assert.equal(d.tone, "bad");
});

test("blocked: a plain error prefix is dropped, a long reason is capped, a bare 'denied' adds nothing", () => {
  assert.equal(A.reasonOf("error: not allowed here. More words."), "not allowed here");
  assert.ok(A.reasonOf("x".repeat(400)).length <= 120);
  assert.equal(A.reasonOf("denied"), "");
  assert.equal(A.reasonOf(""), "");
  const d = A.describe({ name: "shell", args: { command: "rm -rf /" }, output: "denied", status: "denied" });
  assert.equal(d.text, "Blocked: wanted to run a command: rm -rf /");
});

test("blocked: a write outside the project keeps its own words (no doubled reason)", () => {
  const d = A.describe({ name: "write_file", args: { path: "C:/Windows/x.txt" }, output: "error: path is outside the project folder", status: "denied" });
  assert.equal(d.text, "Blocked: wanted to write outside the project");
});

/* ---------- item 146: a recovered slip is amber ---------- */
const REFUSAL = "error: that text is a note about an earlier write, not the file's content. First read_file the file, then write its full content.";
function recs(p) {
  return {
    slip: { name: "write_file", args: { path: p, content: "[earlier write]" }, output: REFUSAL, status: "ok" },
    good: { name: "write_file", args: { path: p, content: "<html></html>" }, output: "ok: wrote base.html", status: "ok" },
  };
}

test("recovered: the refused write turns amber once a later write to the same path succeeds", () => {
  const host = fakeDoc.createElement("div");
  const seen = [];
  const log = A.createSimpleLog(host, fakeDoc, { onRecovered: (r) => seen.push(r) });
  const r = recs("templates/base.html");
  const l1 = log.addLine("k", "t", r.slip);
  assert.match(l1.className, /\bbad\b/);          // not recovered yet: red
  const l2 = log.addLine("k", "t", r.good);
  assert.match(l2.className, /\bok\b/);
  assert.match(l1.className, /\bamber\b/);        // recovered: amber
  assert.doesNotMatch(l1.className, /\bbad\b/);
  assert.deepEqual(seen, [r.slip]);
  log.update(l1, r.slip);                         // a repaint keeps it amber
  assert.match(l1.className, /\bamber\b/);
});

test("recovered: a different file, or a slip with no later write, stays red; a new run forgets old slips", () => {
  const host = fakeDoc.createElement("div");
  const log = A.createSimpleLog(host, fakeDoc);
  const a = recs("a.html"), b = recs("b.html");
  const l1 = log.addLine("k", "t", a.slip);
  log.addLine("k", "t", b.good);
  assert.match(l1.className, /\bbad\b/);
  log.newRun();
  log.addLine("k", "t", a.good);
  assert.match(l1.className, /\bbad\b/);
});

test("recovered: a failed shell step is never turned amber by a write", () => {
  const host = fakeDoc.createElement("div");
  const log = A.createSimpleLog(host, fakeDoc);
  const l1 = log.addLine("k", "t", { name: "shell", args: { command: "python x.py" }, output: "error: boom", status: "error" });
  log.addLine("k", "t", recs("a.html").good);
  assert.match(l1.className, /\bbad\b/);
});

test("addNote takes an amber tone", () => {
  const host = fakeDoc.createElement("div");
  const log = A.createSimpleLog(host, fakeDoc);
  assert.match(log.addNote("x", false, "amber").className, /\bamber\b/);
});

/* ---------- finish check ---------- */
const reqs = (n, bad) => Array.from({ length: n }, (_, i) => ({ n: i + 1, text: "Requirement " + (i + 1), evidence: i < bad ? "" : "tests passed", verified: i >= bad }));
const fc = (o) => Object.assign({ status: "checked", skipped: "", total: 10, with_evidence: 10, not_verified: 0, fix_round: false, test_quality: "", second_look: "off", requirements: reqs(10, 0) }, o || {});

test("finish check: the summary lines and tones", () => {
  assert.deepEqual(A.finishCheckSummary(fc()), { text: "Finish check: all 10 requirements have evidence.", tone: "ok" });
  assert.deepEqual(A.finishCheckSummary(fc({ with_evidence: 9, not_verified: 1, requirements: reqs(10, 1) })),
    { text: "Finish check: 9 of 10 requirements have evidence; 1 not verified", tone: "amber" });
  const sk = A.finishCheckSummary({ status: "skipped", skipped: "no requirements could be listed" });
  assert.equal(sk.text, "Finish check skipped: no requirements could be listed");
  assert.notEqual(sk.tone, "bad");
  for (const d of [fc(), fc({ not_verified: 10, with_evidence: 0 }), { status: "skipped", skipped: "x" }, {}]) assert.notEqual(A.finishCheckSummary(d).tone, "bad");
});

test("finish check: the Detailed card lists every requirement with its evidence or 'not verified', plus the test quality note", () => {
  const d = fc({ with_evidence: 9, not_verified: 1, requirements: reqs(10, 1), test_quality: "The tests only check that the page loads.", second_look: "used" });
  const card = A.renderFinishCheck(fakeDoc, d);
  assert.equal(card.tagName, "details");
  const items = [];
  walk(card, (n) => { if (n.tagName === "li") items.push(n.textContent); });
  assert.equal(items.length, 10);
  assert.match(items[0], /Requirement 1.*not verified/);
  assert.match(items[1], /Requirement 2.*tests passed/);
  const all = card.textContent;
  assert.match(all, /Finish check: 9 of 10 requirements have evidence; 1 not verified/);
  assert.match(all, /The tests only check that the page loads\./);
  assert.match(all, /Second look: done by another model/);
});

test("finish check: a skipped event renders a card with no list and no crash on odd data", () => {
  const card = A.renderFinishCheck(fakeDoc, { status: "skipped", skipped: "private mode" });
  assert.match(card.textContent, /Finish check skipped: private mode/);
  assert.doesNotThrow(() => A.renderFinishCheck(fakeDoc, null));
  assert.doesNotThrow(() => A.renderFinishCheck(fakeDoc, { requirements: [null, "x", {}] }));
});
