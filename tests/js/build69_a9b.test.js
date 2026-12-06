"use strict";
/* Build 69 (A9b): pin/run confirm flow and the per-run Wisdom view (pure parts of app.js). node --test tests/js/build69_a9b.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8");
const BLOCK = SRC.slice(SRC.indexOf("/* A9-PURE-BEGIN"), SRC.indexOf("/* A9-PURE-END */"));
const A = new Function(BLOCK + "; return { costlyRefusal, withCostlyConfirm, wisdomRunView };")();
const refusal = () => Object.assign(new Error("claude-code is a sign-in or backup model: tasks that use it spend your plan."), { status: 400 });

test("a plain pin is one request", async () => {
  const sent = [];
  const r = await A.withCostlyConfirm((c) => { sent.push(c); return Promise.resolve({ ok: true }); }, () => { throw new Error("no dialog"); }, "m");
  assert.deepEqual(sent, [false]); assert.equal(r.ok, true);
});
test("a costly model asks, then resends with confirm on Yes", async () => {
  const sent = []; let shown = null;
  const r = await A.withCostlyConfirm((c) => { sent.push(c); return c ? Promise.resolve({ ok: true }) : Promise.reject(refusal()); },
    (o) => { shown = o; return Promise.resolve(true); }, "claude-code");
  assert.deepEqual(sent, [false, true]); assert.match(shown.message, /sign-in or backup model/); assert.equal(r.ok, true);
});
test("No sends nothing more", async () => {
  const sent = [];
  const r = await A.withCostlyConfirm((c) => { sent.push(c); return Promise.reject(refusal()); }, () => Promise.resolve(false), "x");
  assert.deepEqual(sent, [false]); assert.equal(r.canceled, true);
});
test("a refusal from another device after Yes reaches the caller", async () => {
  const other = Object.assign(new Error("Use this computer's own screen."), { status: 403 });
  await assert.rejects(A.withCostlyConfirm((c) => (c ? Promise.reject(other) : Promise.reject(refusal())), () => Promise.resolve(true), "x"), /own screen/);
});
test("other errors pass through without a dialog", async () => {
  await assert.rejects(A.withCostlyConfirm(() => Promise.reject(Object.assign(new Error("boom"), { status: 500 })), () => { throw new Error("no"); }, "x"), /boom/);
  assert.equal(A.costlyRefusal(null), false);
});
test("Wisdom per run: plain sentences", () => {
  const v = A.wisdomRunView({ used: [
    { kind: "skill", stage: "preload", name: "s1", why: "" },
    { kind: "lesson", stage: "failure", name: "l1", why: "same error", next_ok: true }] });
  assert.deepEqual(v.lines, ["Before the task: 1 skill loaded.", "At a failure: 1 lesson shown, the next step worked."]);
  assert.equal(v.rows.length, 2);
  assert.equal(A.wisdomRunView({ used: [] }).empty, true);
  assert.equal(A.wisdomRunView(null).empty, true);
});
