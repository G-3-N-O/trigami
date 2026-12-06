"use strict";
/* 2.0 first run (trigami/ui/static/firstrun.js). Run by tests/test_launch_t4_first_run.py, or: node --test tests/js/firstrun.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { fakeDoc, toText, walk } = require("./fake_dom.js");

global.window = { document: fakeDoc };
const F = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "firstrun.js"));
const flush = () => new Promise((s) => setImmediate(s));

function buttons(n) { const out = []; walk(n, (x) => { if (x.tagName === "button") out.push(x); }); return out; }
function btn(n, label) { return buttons(n).find((b) => b.textContent === label); }

test("the welcome card asks first and contacts nothing until Yes", async () => {
  const calls = [];
  F.fetchJson = (url, opts) => { calls.push([url, opts]); return Promise.resolve({ status: 200, body: { running: {
    ollama: { running: true, models: [{ name: "qwen3:8b", suggested_ctx: 16384, warning: "" }] },
    lmstudio: { running: true, models: [{ name: "small/m", suggested_ctx: 4096, warning: "This model is served with 4,096 tokens of context; Trigami needs at least 16k (16,384)." }] } } } }); };
  const host = fakeDoc.createElement("div");
  F.mountWelcome(host);
  assert.match(toText(host), /Look for a model already running on this PC\?/);
  assert.equal(calls.length, 0);
  btn(host, "Yes, look").fire("click");
  await flush();
  assert.deepEqual(calls.map((c) => c[0]), ["/api/setup/detect?running=1"]);
  assert.match(toText(host), /qwen3:8b/);
  assert.match(toText(host), /needs at least 16k/);
  assert.equal(buttons(host).filter((b) => b.textContent === "Use it").length, 2);

  let added = null;
  F.onModelAdded = (n) => { added = n; };
  F.fetchJson = (url, opts) => { calls.push([url, opts]); return Promise.resolve({ status: 200, body: { ok: true, name: "small-m" } }); };
  buttons(host).filter((b) => b.textContent === "Use it")[1].fire("click");
  await flush();
  const sent = JSON.parse(calls[calls.length - 1][1].body);
  assert.deepEqual(sent, { pick: { source: "lmstudio", model: "small/m", running: true, ctx: 4096 }, confirmed: true });
  assert.equal(added, "small-m");
  assert.match(toText(host), /Added small-m/);
});

test("Not now and nothing found", async () => {
  const host = fakeDoc.createElement("div");
  F.mountWelcome(host);
  btn(host, "Not now").fire("click");
  assert.match(toText(host), /any time under Models/);
  F.fetchJson = () => Promise.resolve({ status: 200, body: { running: { ollama: { running: false, models: [] }, lmstudio: { running: false, models: [] } } } });
  F.mountWelcome(host);
  btn(host, "Yes, look").fire("click");
  await flush();
  assert.match(toText(host), /No running model found/);
  assert.ok(btn(host, "Open Models"));
});

test("a name already in the list offers Replace", async () => {
  const host = fakeDoc.createElement("div");
  F.fetchJson = () => Promise.resolve({ status: 200, body: { running: { ollama: { running: true, models: [{ name: "a:1" }] } } } });
  F.mountWelcome(host);
  btn(host, "Yes, look").fire("click");
  await flush();
  const bodies = [];
  F.fetchJson = (url, opts) => { bodies.push(JSON.parse(opts.body)); return Promise.resolve(bodies.length === 1 ? { status: 409, body: { error: "exists" } } : { status: 200, body: { ok: true, name: "a-1" } }); };
  btn(host, "Use it").fire("click");
  await flush();
  btn(host, "Replace it").fire("click");
  await flush();
  assert.equal(bodies[1].replace, true);
  assert.match(toText(host), /Added a-1/);
});

test("the unreachable card shows the address and only Open Models", () => {
  const card = fakeDoc.createElement("div");
  card.appendChild(fakeDoc.createElement("p")).textContent = "old";
  assert.equal(F.renderModelUnreachable(card, { status: "provider_error", final: "x" }), false);
  assert.equal(toText(card), "old");
  assert.equal(F.renderModelUnreachable(card, { error_kind: "model_unreachable", address: "http://x:1", model_calls: 3 }), false);
  assert.equal(toText(card), "old");  /* a run that did real work before the engine went away keeps its card */
  let opened = 0;
  F.openModels = () => { opened++; };
  assert.equal(F.renderModelUnreachable(card, { error_kind: "model_unreachable", address: "http://127.0.0.1:11434", model_calls: 0 }), true);
  assert.equal(toText(card).split("Open Models")[0], "Could not reach the model at http://127.0.0.1:11434. Is the engine running?");
  assert.deepEqual(buttons(card).map((b) => b.textContent), ["Open Models"]);
  buttons(card)[0].fire("click");
  assert.equal(opened, 1);
});

test("the engine waking line counts up and goes away", () => {
  const host = fakeDoc.createElement("div");
  F.showEngineWaking(host, { run: "r", elapsed_s: 20, label: "Starting the engine", done: false });
  assert.match(toText(host), /^Starting the engine, 20 s\./);
  F.showEngineWaking(host, { run: "r", elapsed_s: 125, label: "Loading the model", done: false });
  assert.equal(host.children.length, 1);
  assert.match(toText(host), /^Loading the model, 2 min 05 s\./);
  F.showEngineWaking(host, { run: "r", done: true });
  assert.equal(host.children.length, 0);
});
