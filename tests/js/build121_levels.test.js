"use strict";
/* Build 121 (B5): the reasoning level belongs to a model. Run: node --test tests/js/build121_levels.test.js */
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8");
function between(a, b) { const i = SRC.indexOf(a), j = SRC.indexOf(b, i); assert.ok(i >= 0 && j > i, a); return SRC.slice(i, j); }
const P = new Function(between("/* B46-PURE-BEGIN", "/* B46-PURE-END */") + "; return { reasoningOf, modelTitle };")();

const OPTIONS = [["low", "Low"], ["medium", "Medium"], ["high", "High"], ["default", "Model default"]].map((o) => ({ value: o[0], label: o[1] }));
function state() {
  return { model: "stub", model_labels: { other: "Other One" }, reasoning: { general: "low", options: OPTIONS },
    model_reasoning: { stub: { level: "low", label: "Low", own: false, text: "Low reasoning" }, other: { level: "high", label: "High", own: true, text: "High reasoning" } } };
}
function el(tag, o, ...kids) {
  o = o || {};
  return { tag, value: o.value, textContent: o.text || "", attrs: o.attrs || {}, cls: o.cls, options: [], kids, on: {}, hidden: false,
    appendChild(x) { this.options.push(x); }, addEventListener(ev, fn) { this.on[ev] = fn; } };
}
function page(st, picked) {
  const S = { st, running: false }, sel = el("select"), pick = el("label"), menu = el("div"), calls = [], toasts = [], failed = [], did = [];
  const world = { answer: () => Promise.resolve({}), next: null, layout: "clean" };
  sel.focus = () => did.push("focus");
  menu.getAttribute = () => world.open || null;
  const code = between("  function renderReasoningSelect()", "  /* The status light uses only");
  const api = new Function("S", "$", "h", "clear", "api", "refreshState", "toast", "fail", "pickedModel", "modelLabel", "reasoningOf", "showScreen", "currentLayout", "toggleComposerOpts",
    code + "; return { renderReasoningSelect, chooseReasoning, showReasoningPicker };")(S, (id) => ({ "#reasoning-pick": pick, "#composer-opts": menu }[id] || sel), el, (x) => { x.options = []; },
    (m, p, b) => { calls.push([m, p, b]); return world.answer(); }, () => { if (world.next) S.st = world.next; return Promise.resolve(S.st); },
    (t) => toasts.push(t), (x) => failed.push(x.message), () => picked.name, (n) => P.modelTitle(S.st.model_labels, n), P.reasoningOf,
    (id) => did.push(id), () => world.layout, () => did.push("menu"));
  return { S, sel, pick, calls, toasts, failed, did, world, api };
}

test("the level of one model", () => {
  assert.equal(P.reasoningOf(state(), "other").level, "high");
  assert.equal(P.reasoningOf(state(), "plain"), null);
  assert.equal(P.reasoningOf(state(), "constructor"), null);
  assert.equal(P.reasoningOf({}, "x"), null);
  assert.equal(P.reasoningOf(null, "x"), null);
});

test("the picker by the message box follows the picked model, with or without a level of its own", () => {
  const picked = { name: "stub" }, p = page(state(), picked);
  p.api.renderReasoningSelect();
  assert.deepEqual([p.pick.hidden, p.sel.value, p.sel.title, p.sel.options.length], [false, "low", "Low reasoning", 4]);
  picked.name = "other";
  p.api.renderReasoningSelect();
  assert.deepEqual([p.sel.value, p.sel.title], ["high", "High reasoning"]);
  picked.name = "plain";
  p.api.renderReasoningSelect();
  assert.equal(p.pick.hidden, true);
});

test("a pick changes that model only, and says which", async () => {
  const p = page(state(), { name: "other" });
  p.world.next = state();
  p.world.next.model_reasoning.other = { level: "medium", label: "Medium", own: true, text: "" };
  await p.api.chooseReasoning("other", "medium");
  assert.deepEqual(p.calls, [["PUT", "/api/advanced", { reasoning_levels: { other: "medium" } }]]);
  assert.deepEqual(p.toasts, ["Reasoning of Other One: Medium"]);
});

test("a refused change puts the old level back", async () => {
  const p = page(state(), { name: "other" });
  p.world.answer = () => Promise.reject(new Error("busy"));
  p.sel.value = "low";
  await p.api.chooseReasoning("other", "low");
  assert.deepEqual([p.sel.value, p.failed, p.toasts], ["high", ["busy"], []]);
});

test("a search for reasoning leads to the picker, in either layout", () => {
  const p = page(state(), { name: "stub" });
  p.api.showReasoningPicker();
  p.world.open = "1";
  p.api.showReasoningPicker();
  p.world.layout = "classic"; p.world.open = null;
  p.api.showReasoningPicker();
  assert.deepEqual(p.did, ["chat", "menu", "focus", "chat", "focus", "chat", "focus"]);
  assert.ok(between("if (reasoningOf(S.st, pickedModel())) {", "}").includes('add("Settings", "Reasoning level", "Chat", "thinking think'));
});

test("the picker by the message box is the only place with this setting", () => {
  assert.equal(SRC.split("reasoning_levels: ").length, 2);
  for (const gone of ["reasoning_level:", "general.reasoning", "general level", "General reasoning", "level-pick"]) assert.ok(!SRC.includes(gone), gone);
  assert.ok(between("function renderPin()", "function closePinMenu()").includes("renderReasoningSelect();"));
  assert.ok(SRC.includes('sel("reasoning", "Reasoning option", ["none", "budget_tokens", "effort", "both"])'));
});

test("a model named __proto__ keeps its level in the change that is sent", async () => {
  const p = page(state(), { name: "__proto__" });
  p.world.next = state();
  await p.api.chooseReasoning("__proto__", "low");
  assert.equal(p.calls.length, 1);
  const body = p.calls[0][2];
  assert.equal(Object.prototype.hasOwnProperty.call(body.reasoning_levels, "__proto__"), true);
  assert.equal(JSON.parse(JSON.stringify(body)).reasoning_levels.__proto__, "low");
});
