"use strict";
/* Build 121 (B6): "Check finished work", one choice for the finish check and the fresh eyes check. Run: node --test tests/js/build121_fresh_eyes.test.js */
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8");
function between(a, b) { const i = SRC.indexOf(a), j = SRC.indexOf(b, i); assert.ok(i >= 0 && j > i, a); return SRC.slice(i, j); }
const P = new Function(between("/* B46-PURE-BEGIN", "/* B46-PURE-END */") + "; return { endCheckOf, endCheckValues };")();
const PANEL = between("  function helpPanel(fb, showErr)", "  /* ---- Claude API: this month's spend");

function node(o) { return { o: o || {}, kids: [], on: {}, classList: { add() {} }, appendChild(k) { this.kids.push(k); }, addEventListener(ev, fn) { this.on[ev] = fn; } }; }
const later = () => new Promise((r) => setTimeout(r, 5));
async function panel(answers) {
  const calls = [], toasts = [], errors = [], rows = [];
  const h = (tag, o, ...kids) => { const n = node(o); n.tag = tag; n.value = o && o.value; kids.forEach((k) => k && n.kids.push(k)); return n; };
  const row = (r) => { r.node = node(); r.node.row = r; rows.push(r); return r; };
  const switchRow = (label, on, tip, setting) => row({ label, setting, control: Object.assign(node(), { checked: !!on }) });
  const selectField = (label, id, options, value, tip, setting, hint) => row({ label, setting, hint, options, control: Object.assign(node(), { value }) });
  const field = (label, c) => row({ label, control: c }).node;
  const api = (m, p, b) => {
    calls.push([m, p, b]);
    const a = answers[m + " " + p];
    return a instanceof Error ? Promise.reject(a) : Promise.resolve(a || {});
  };
  const make = new Function("h", "switchRow", "selectField", "field", "api", "toast", "endCheckOf", "endCheckValues", PANEL + "; return helpPanel;")(
    h, switchRow, selectField, field, api, (t) => toasts.push(t), P.endCheckOf, P.endCheckValues);
  make({}, (e) => errors.push(e.message));
  await later();
  return { rows, puts: () => calls.filter((c) => c[0] === "PUT"), toasts, errors, end: rows.find((r) => r.label === "Check finished work") };
}
const answers = (finish, fresh, more) => Object.assign({ "GET /api/help/settings": { settings: { finish_check: finish, finish_check_steps: 30 }, limits: {}, fallback_set_up: false },
  "GET /api/advanced": { fresh_eyes: fresh } }, more || {});

test("the choice stands for the two saved values", () => {
  for (const [choice, finish_check, fresh_eyes] of [["off", false, false], ["standard", true, false], ["fresh", true, true]]) {
    assert.deepEqual(P.endCheckValues(choice), { finish_check, fresh_eyes });
    assert.equal(P.endCheckOf({ finish_check }, { fresh_eyes }), choice);
  }
  for (const never of [undefined, {}, { fresh_eyes: null }]) assert.equal(P.endCheckOf({}, never), "fresh");   /* never chose: Fresh eyes */
  assert.equal(P.endCheckOf({}, { fresh_eyes: false }), "standard");
  assert.equal(P.endCheckOf({ finish_check: false }, {}), "off");
  assert.equal(P.endCheckOf({ finish_check: false }, { fresh_eyes: true }), "off");   /* whoever switched the finish check off sees Off */
});

test("one row instead of the switch, its steps and the fresh eyes switch", async () => {
  const p = await panel(answers(true, true));
  assert.deepEqual(p.rows.map((r) => r.label), ["Minutes without progress before I look for help", "Search the web by myself when stuck",
    "Second look by the fallback model before I say done", "Check finished work", "Second look by another model"]);
  assert.deepEqual(p.end.options, [["off", "Off"], ["standard", "Standard"], ["fresh", "Fresh eyes"]]);
  assert.deepEqual([p.end.control.value, p.end.setting], ["fresh", "models.help.end_check"]);
  assert.ok(p.end.hint);
});

test("a person who never chose sees Fresh eyes", async () => {
  const p = await panel(answers(true, undefined));
  assert.deepEqual([p.end.control.value, p.puts()], ["fresh", []]);
});

test("each choice writes both values, and never the saved number of steps", async () => {
  const p = await panel(answers(true, false));
  for (const choice of ["fresh", "off", "standard"]) { p.end.control.value = choice; p.end.control.on.change(); }   /* quicker than the answers */
  await later();
  assert.deepEqual(p.puts(), [[true, true], [false, false], [true, false]].flatMap(([a, b]) =>
    [["PUT", "/api/help/settings", { finish_check: a }], ["PUT", "/api/advanced", { fresh_eyes: b }]]));
  assert.deepEqual([p.end.control.value, p.toasts.length, p.errors], ["standard", 3, []]);
});

test("a change that was not saved is not shown as saved", async () => {
  let p = await panel(answers(true, false, { "PUT /api/help/settings": new Error("busy") }));
  p.end.control.value = "fresh";
  p.end.control.on.change();
  await later();
  assert.deepEqual([p.end.control.value, p.puts().length, p.errors, p.toasts], ["standard", 1, ["busy"], ["busy"]]);
  p = await panel(answers(false, false, { "PUT /api/advanced": new Error("busy") }));
  p.end.control.value = "fresh";
  p.end.control.on.change();
  await later();
  assert.deepEqual([p.end.control.value, p.errors], ["standard", ["busy"]]);   /* the half that was saved */
});
