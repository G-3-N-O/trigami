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
