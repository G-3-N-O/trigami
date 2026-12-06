"use strict";
/* Build 69 (package B1): trigami/ui/static/schedule.js. Run with: node --test tests/js/schedule.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const S = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "schedule.js"));

test("a grayed-out control always has a reason in plain words", () => {
  assert.match(S.reasonOff({ local: false }), /only be changed on the computer itself/);
  assert.match(S.reasonOff({ local: true, run_active: true }), /running right now/);
  assert.equal(S.reasonOff({ local: true, run_active: false }), "");
});

test("the status line says off, paused, or how many will run", () => {
  assert.match(S.statusLine({ settings: { on: false }, items: [] }), /^Off\./);
  assert.match(S.statusLine({ settings: { on: true, paused: true }, items: [] }), /paused/);
  assert.match(S.statusLine({ settings: { on: true }, items: [{ paused: false }, { paused: true }] }), /1 schedule\(s\)/);
});

test("the form becomes the rule the server expects", () => {
  assert.deepEqual(S.whenBody("daily", { time: "09:00" }), { kind: "daily", time: "09:00" });
  assert.deepEqual(S.whenBody("weekly", { time: "9:00", day: "0" }), { kind: "weekly", time: "9:00", day: 0 });
  assert.deepEqual(S.whenBody("every_hours", { hours: "6" }), { kind: "every_hours", hours: 6 });
  assert.deepEqual(S.whenBody("once", { date: "2026-12-01", time: "14:00" }), { kind: "once", at: "2026-12-01 14:00" });
});

test("a result reads in words", () => {
  assert.equal(S.resultText(null), "Has not run yet.");
  assert.equal(S.resultText({ text: "Finished.", at: "2026-11-16 09:00:00" }), "Finished. (2026-11-16 09:00:00)");
});
