"use strict";
/* Build 88: the plan shows the step the work is on ("active"), not only the first open one. The boxes stay as the model set them.
   node --test tests/js/build88_plan_active.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");

/* the two small pure functions are taken out of app.js as written (no page needed) */
function grab(name) {
  const m = new RegExp("  function " + name + "\\(([^)]*)\\) \\{[\\s\\S]*?\\r?\\n  \\}\\r?\\n").exec(SRC);
  assert.ok(m, name + " is in app.js");
  return m[0];
}
const ctx = {};
vm.createContext(ctx);
vm.runInContext("function pick(o, keys) { for (var i = 0; i < keys.length; i++) if (o[keys[i]] != null) return o[keys[i]]; return ''; }\n" + grab("normPlan") + "\n" + grab("planCur"), ctx);
const normPlan = ctx.normPlan, planCur = ctx.planCur;

const steps = (n, done) => Array.from({ length: n }, (_, i) => ({ text: "step " + (i + 1), done: i < done }));

test("a plan without active has the first open step current", () => {
  const p = normPlan({ steps: steps(5, 1) });
  assert.equal(p.active, -1);
  assert.equal(planCur(p), 1);
});

test("active names the step the work is on while the earlier open steps stay open", () => {
  const p = normPlan({ steps: steps(5, 1), active: 3 });
  assert.equal(p.active, 3);
  assert.equal(planCur(p), 3);
  assert.equal(p.done, 1, "no checkbox changes");
  assert.deepEqual(p.steps.map((s) => s.done), [true, false, false, false, false]);
});

test("an active step that is already done, or out of range, falls back to the first open step", () => {
  assert.equal(planCur(normPlan({ steps: steps(4, 2), active: 0 })), 2);
  assert.equal(planCur(normPlan({ steps: steps(4, 2), active: 9 })), 2);
  assert.equal(planCur(normPlan({ steps: steps(3, 3), active: 1 })), -1);
  assert.equal(planCur(normPlan(null)), -1);
});

test("the phone line, the Simple view group, the files line and the focus event use it", () => {
  assert.ok(SRC.includes('"step " + (curIx + 1) + " of " + plan.total'), "phone line counts the step being worked on");
  assert.ok(SRC.includes("not ticked yet:"), "the earlier open steps are said plainly");
  assert.ok(/var ci = planCur\(pl\)/.test(SRC), "Simple view groups under the step the work is on");
  assert.ok(SRC.includes('"#plan-simple ol li.current"'), "the files line goes under the step the work is on");
  assert.ok(/case "plan_focus":/.test(SRC));
  assert.ok(SRC.includes('ps.querySelector("li.current")'), "the sheet scrolls to the same step");
});
