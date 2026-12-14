"use strict";
/* Build 87: the run-end line for a run that stopped short of the task's own target (status stall, first line "Not finished: ...").
   app.js is one big closure, so the function is cut out of the source and run on its own.
   Run with: node --test tests/js/build87_runend.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8").replace(/\r\n/g, "\n");
const start = SRC.indexOf("function runEndLine(");
const end = SRC.indexOf("\n  }\n", start);
assert.ok(start > 0 && end > start, "runEndLine was not found in app.js");
const runEndLine = new Function(SRC.slice(start, end + 4) + "\nreturn runEndLine;")();

test("a stopped card takes precedence over a normal final reply", () => {
  const p = { steps: 3, card: { state: "stopped" } };
  assert.equal(runEndLine("done", p, true), "Stopped after 3 steps.");
  assert.equal(runEndLine("done", { ...p, pending_resume: true }, true), "Continuing automatically after 3 steps.");
  assert.equal(runEndLine("done", { ...p, card: { state: "finished" } }, true), "Finished after 3 steps.");
});

test("an automatic continuation never asks for a second start or announces completion", () => {
  for (const status of ["budget", "done", "parse_failed"]) {
    const line = runEndLine(status, { pending_resume: true, steps: 2 }, true);
    assert.equal(line, "Continuing automatically after 2 steps.");
  }
  assert.match(runEndLine("canceled", {steps:1}, false), /Run canceled after 1 step/);
  assert.equal(runEndLine("done", {steps:2}, true), "Finished after 2 steps.");
});

test("a stall that missed the task's target shows the Not finished line", () => {
  const p = { steps: 120, final: "Not finished: grade.py shows 97.6%, the task asks at least 98%.\n\nI could not finish this." };
  assert.equal(runEndLine("stall", p, true), "Not finished: grade.py shows 97.6%, the task asks at least 98%.");
});

test("a stall with no target miss keeps the repeating-itself wording", () => {
  assert.match(runEndLine("stall", { steps: 5, final: "I could not finish this." }, true), /kept repeating itself/);
  assert.match(runEndLine("stall", { steps: 5 }, false), /kept repeating itself/);
});

test("a Not finished line on a status other than stall is not used", () => {
  assert.match(runEndLine("budget", { steps: 5, final: "Not finished: x" }, true), /step limit/);
});
