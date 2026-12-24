"use strict";
/* Build 121 (B2): the screens call a model by its display name; the entry's own name stays the value and the key.
   Run: node --test tests/js/build121_labels.test.js */
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
function between(a, b) { const i = SRC.indexOf(a), j = SRC.indexOf(b, i); assert.ok(i >= 0 && j > i, a); return SRC.slice(i, j); }
const P = new Function(between("/* B46-PURE-BEGIN", "/* B46-PURE-END */") + "; return { modelTitle, modelOptionText, modelPinText, modelWhere };")();
const A = new Function(between("/* A9-PURE-BEGIN", "/* A9-PURE-END */") + "; return { nextModelView, chooseModelFlow };")();
const LABELS = { "box-glim": "Glimmer" };

/* a <select> with just what renderModelSelect uses */
function fakeSelect() {
  const sel = { options: [], attrs: {}, getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    appendChild(o) { this.options.push(o); },
    get value() { const o = this.options.find((x) => x.selected); return o ? o.value : ""; },
    set value(v) { this.options.forEach((x) => { x.selected = x.value === v; }); } };
  return sel;
}
function picker(state, phone) {
  const sel = fakeSelect(), btn = {};
  const h = (tag, o) => ({ tag, value: o.value, textContent: o.text, attrs: {}, selected: false,
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }, setAttribute(k, v) { this.attrs[k] = v; } });
  const S = { st: state, nextModel: "", mstate: null };
  const code = between("  function modelLabel(name)", "  /* The Reasoning level picker sits");
  const api = new Function("S", "$", "h", "clear", "window", "pickedModel", "updatePreview", "localPreviews", "topSearch", "modelTitle", "modelOptionText", "modelWhere",
    code + "; return { renderModelSelect, modelLabel, modelTooltip };")(S, (id) => (id === "#model-select" ? sel : btn), h, (x) => { x.options = []; },
    { matchMedia: () => ({ matches: phone }) }, () => S.nextModel || S.st.model, () => {}, false, null, P.modelTitle, P.modelOptionText, P.modelWhere);
  return { S, sel, api };
}
const STATE = { model: "plain", model_labels: LABELS, models: [{ name: "box-glim" }, { name: "plain", local: true }] };

test("a model's display name, else its own name", () => {
  assert.equal(P.modelTitle(LABELS, "box-glim"), "Glimmer");
  assert.equal(P.modelTitle(LABELS, "plain"), "plain");
  assert.equal(P.modelTitle(undefined, "plain"), "plain");
  assert.equal(P.modelTitle({}, "constructor"), "constructor");
  assert.equal(P.modelTitle(LABELS, null), "");
});

test("the picker shows it and keeps the name as the value", () => {
  const r = picker(STATE, false);
  r.api.renderModelSelect();
  assert.deepEqual(r.sel.options.map((o) => [o.value, o.textContent]), [["box-glim", "Glimmer"], ["plain", "plain (local)"]]);
  r.S.mstate = { models: [{ name: "box-glim", sees: "yes", label: "will load, about 90 s" }] };
  r.api.renderModelSelect();
  assert.equal(r.sel.options[0].textContent, "Glimmer - can see pictures - will load, about 90 s");
});

test("the closed box on a phone shows the display name only", () => {
  const r = picker(STATE, true);
  r.S.nextModel = "box-glim";
  r.S.mstate = { models: [{ name: "box-glim", sees: "yes", label: "ready" }] };
  r.api.renderModelSelect();
  assert.equal(r.sel.value, "box-glim");
  assert.equal(r.sel.options[0].textContent, "Glimmer");
  r.sel.attrs["data-open"] = "1";
  r.api.renderModelSelect();
  assert.equal(r.sel.options[0].textContent, "Glimmer - can see pictures - ready");
});

test("the tooltip says which computer a paired model runs on, the text does not", () => {
  const r = picker({ model: "plain", model_labels: LABELS, models: [{ name: "box-glim", remote: true, computer: "PCBOX" },
    { name: "lost", remote: true, computer: "" }, { name: "plain", local: true }] }, false);
  r.api.renderModelSelect();
  assert.deepEqual(r.sel.options.map((o) => [o.textContent, o.title]),
    [["Glimmer", "Runs on PCBOX"], ["lost", "Runs on another computer"], ["plain (local)", ""]]);
  assert.equal(r.sel.title, "Which model answers your next messages");
  r.S.nextModel = "box-glim";
  r.api.modelTooltip();   /* a pick changes it at once (renderPin) */
  assert.equal(r.sel.title, "Which model answers your next messages. Runs on PCBOX.");
  assert.ok(between("function renderPin()", "function closePinMenu()").includes("modelTooltip();"));
});

test("pins, the next run and the question before a switch", async () => {
  assert.equal(P.modelPinText({ chat: "box-glim" }, LABELS), "Pinned to this chat: Glimmer");
  const v = A.nextModelView({ model: "box-glim", model_labels: LABELS, next_model: { name: "box-glim", source: "main" } }, { "box-glim": true });
  assert.deepEqual([v.name, v.title, v.words, v.reach], ["box-glim", "Glimmer", "Next run: Glimmer (your main model)", "reachable"]);
  assert.equal(A.nextModelView({ model: "plain" }, {}).title, "plain");
  const sent = [];
  let shown = null;
  await A.chooseModelFlow((b) => { sent.push(b); return Promise.resolve(sent.length === 1 ? { needs_confirm: true, message: "Sure?" } : {}); },
    (o) => { shown = o; return Promise.resolve(true); }, "box-glim", "Glimmer");
  assert.equal(shown.title, "Make Glimmer your main model?");
  assert.deepEqual(sent, [{ name: "box-glim" }, { name: "box-glim", confirm: true }]);
});

test("the welcome checklist", () => {
  const W = require(path.join(STATIC, "welcome.js"));
  const text = (st, health) => W.steps(st, health).items[0].text;
  assert.match(text(Object.assign({}, STATE, { model: "box-glim" }), {}), /^Glimmer is added/);
  assert.equal(text(Object.assign({}, STATE, { model: "box-glim" }), { "box-glim": true }), "Glimmer answers.");
});

test("every place on the page that names a model goes through modelLabel", () => {
  for (const want of ["\"Answered by \" + modelLabel(", "\"Run started\" + (p.model ? \" with \" + modelLabel(", "failedSentence(o.status, modelLabel(", "\"Use model \" + modelLabel(",
    "text(\"label\", \"Name shown on the screens\""]) assert.ok(SRC.includes(want), want);
  for (const old of ["\"Answered by \" + d.model", "\" with \" + p.model", "\"Use model \" + m.name"]) assert.ok(!SRC.includes(old), old);
});

test("a model named like a built-in property shows its own name, not code", () => {
  const st = { model: "constructor", model_labels: {}, models: [{ name: "constructor" }] };
  assert.equal(A.nextModelView(st, {}).title, "constructor");
  assert.equal(A.nextModelView({ model: "toString", model_labels: { a: "A" } }, {}).title, "toString");
  const W = require(path.join(STATIC, "welcome.js"));
  assert.match(W.steps(st, {}).items[0].text, /^constructor is added/);
});
