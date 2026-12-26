"use strict";
/* The setup checklist (trigami/ui/static/welcome.js): three steps, each showing its state.
   Run by tests/test_welcome.py, or: node --test tests/js/welcome.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const W = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "welcome.js"));

const MODEL = { name: "qwen3", protocol: "openai" };
const base = (o) => Object.assign({ models: [], model: null, project: { id: "p", name: "notes" }, workspace: "C:/work/notes", profile: "safe", braveheart: false, banner: [], last_run: null }, o || {});
const by = (r, id) => r.items.find((x) => x.id === id);

test("no model yet: step 1 offers to find one and the checklist is not ready", () => {
  const r = W.steps(base(), {});
  assert.deepEqual(r.items.map((x) => x.id), ["model", "folder", "safety"]);
  assert.equal(by(r, "model").state, "todo");
  assert.equal(by(r, "model").action, "find");
  assert.equal(r.ready, false);
});

test("a model that is added but not checked asks to be checked; a failed check says so", () => {
  const st = base({ models: [MODEL], model: "qwen3" });
  let r = W.steps(st, {});
  assert.equal(by(r, "model").state, "check");
  assert.equal(by(r, "model").action, "test");
  assert.equal(r.ready, false);
  r = W.steps(st, { qwen3: false });
  assert.equal(by(r, "model").state, "check");
  assert.equal(by(r, "model").action, "models");
  assert.match(by(r, "model").text, /failed/);
});

test("a model that answered is done and, with a folder, the checklist is ready and offers a first task", () => {
  const r = W.steps(base({ models: [MODEL], model: "qwen3" }), { qwen3: true });
  assert.equal(by(r, "model").state, "done");
  assert.equal(by(r, "folder").state, "done");
  assert.equal(by(r, "safety").state, "done");
  assert.equal(r.ready, true);
  assert.equal(r.allDone, true);
  assert.match(r.tryTask, /hello\.txt/);
});

test("a finished run on the chosen model counts as proof that it answers", () => {
  const r = W.steps(base({ models: [MODEL], model: "qwen3", last_run: { status: "done" } }), {});
  assert.equal(by(r, "model").state, "done");
});

test("no project: step 2 is to do and the checklist is not ready", () => {
  const r = W.steps(base({ models: [MODEL], model: "qwen3", project: null }), { qwen3: true });
  assert.equal(by(r, "folder").state, "todo");
  assert.equal(r.ready, false);
});

test("safety: only the plain safe level counts as done; Braveheart, trusted machine and a banner warn", () => {
  const ok = { models: [MODEL], model: "qwen3" };
  for (const o of [{ profile: "trusted-machine" }, { braveheart: true }, { banner: ["AUTO-ALLOW IS ON"] }]) {
    const r = W.steps(base(Object.assign({}, ok, o)), { qwen3: true });
    assert.equal(by(r, "safety").state, "warn", JSON.stringify(o));
    assert.equal(r.allDone, false);
    assert.equal(r.ready, true);  // a relaxed safety level never blocks the first task
  }
});

test("plain words: no profile names, port numbers or acronyms on the checklist", () => {
  const states = [base(), base({ models: [MODEL], model: "qwen3" }), base({ models: [MODEL], model: "qwen3", profile: "trusted-machine" })];
  for (const st of states) {
    for (const h of [{}, { qwen3: true }, { qwen3: false }]) {
      const r = W.steps(st, h);
      const all = r.items.map((x) => [x.title, x.text, x.button].join(" ")).join(" ");
      assert.doesNotMatch(all, /trusted-machine|allowlist|braveheart|sandbox|\b\d{4,5}\b|\b(API|MCP|GPU|VRAM|LLM|SSH)\b/i, all);
    }
  }
});

test("a finished run only counts for the model that ran it, when the run records its model", () => {
  const other = base({ models: [MODEL], model: "qwen3", last_run: { status: "done", model: "llama" } });
  assert.equal(by(W.steps(other, {}), "model").state, "check");
  const same = base({ models: [MODEL], model: "qwen3", last_run: { status: "done", model: "qwen3" } });
  assert.equal(by(W.steps(same, {}), "model").state, "done");
});

test("build 125: a project on another machine says which one, not the folder on this computer", () => {
  const on = (o) => by(W.steps(base({ project: Object.assign({ id: "p", name: "notes" }, o) }), {}), "folder").text;
  assert.equal(on({ machine: "box", machine_folder: "/work/app" }), "notes works on box (/work/app).");
  assert.equal(on({}), "Trigami works only inside notes (C:/work/notes).");
});
