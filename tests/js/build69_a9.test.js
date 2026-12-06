"use strict";
/* Build 69 (package A9): the pure parts of the scope-A screens in app.js (between the A9-PURE markers).
   Run with: node --test tests/js/build69_a9.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8");
const BLOCK = SRC.slice(SRC.indexOf("/* A9-PURE-BEGIN"), SRC.indexOf("/* A9-PURE-END */"));
assert.ok(BLOCK.length > 1500, "markers found");
const A = new Function(BLOCK + "; return { nextModelView, chooseModelFlow, testableModel, cancelView, setupButton, wisdomLineView, isBraveheartNotice, noticeFlag, integrityView, PAUSED_WHY };")();

const NOTICE = "Braveheart is on from your last session. Turn it off under Settings > Safety if you do not want that.";
function store() { const m = {}; return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); }, removeItem: (k) => { delete m[k]; } }; }

test("chip: shows the model the next run uses, with where it came from", () => {
  const v = A.nextModelView({ model: "basalt", next_model: { name: "qwen", source: "chat", fallback_only: false } }, { qwen: true });
  assert.equal(v.name, "qwen");
  assert.match(v.words, /^Next run: qwen \(picked for this chat\)$/);
  assert.equal(v.reach, "reachable");
  assert.equal(A.nextModelView({ model: "basalt" }, {}).name, "basalt");
  assert.match(A.nextModelView({ model: "a", next_model: { name: "claude-code", source: "none", fallback_only: true } }).words, /backup model/);
  assert.equal(A.nextModelView({}, {}).words, "No model chosen");
});

test("choosing a model: a plain model is one request", async () => {
  const sent = [];
  const r = await A.chooseModelFlow((b) => { sent.push(b); return Promise.resolve({ ok: true }); }, () => { throw new Error("no dialog"); }, "basalt");
  assert.deepEqual(sent, [{ name: "basalt" }]);
  assert.equal(r.ok, true);
});

test("choosing a costly model: the message is shown, Yes resends with confirm:true, No sends nothing more", async () => {
  const sent = []; let shown = null;
  const post = (b) => { sent.push(b); return Promise.resolve(b.confirm === true ? { ok: true } : { needs_confirm: true, message: "This uses your Claude plan." }); };
  const yes = await A.chooseModelFlow(post, (o) => { shown = o; return Promise.resolve(true); }, "claude-code");
  assert.equal(shown.message, "This uses your Claude plan.");
  assert.deepEqual(sent, [{ name: "claude-code" }, { name: "claude-code", confirm: true }]);
  assert.strictEqual(sent[1].confirm, true);
  assert.equal(yes.ok, true);
  sent.length = 0;
  const no = await A.chooseModelFlow(post, () => Promise.resolve(false), "claude-code");
  assert.equal(no.canceled, true);
  assert.deepEqual(sent, [{ name: "claude-code" }]);
});

test("the setup checklist test never picks a fallback-only model", () => {
  assert.equal(A.testableModel([{ name: "claude-code", fallback_only: true }, { name: "basalt", fallback_only: false }]).name, "basalt");
  assert.equal(A.testableModel([{ name: "claude-code", fallback_only: true }]), null);
  assert.equal(A.testableModel(undefined), null);
});

test("cancel: idle hides it, stopping becomes Force stop", () => {
  assert.deepEqual(A.cancelView({ running: false, stopping: false, can_force: false }), { hidden: true, label: "Cancel run", force: false, idle: true });
  assert.equal(A.cancelView({ running: true, stopping: false, can_force: false }).label, "Cancel run");
  const s = A.cancelView({ running: true, stopping: true, can_force: true });
  assert.equal(s.label, "Force stop"); assert.equal(s.force, true); assert.equal(s.hidden, false);
  assert.equal(A.cancelView(null).idle, true);
});

test("Set up Claude button comes from the failed test or hand-off", () => {
  assert.deepEqual(A.setupButton({ ok: false, action: "setup_claude", action_label: "Set up Claude", section: "models.fallback", reason: "not_installed" }), { label: "Set up Claude", section: "models.fallback" });
  assert.equal(A.setupButton({ action: "setup_claude" }).label, "Set up Claude");
  assert.equal(A.setupButton({ ok: false, detail: "x" }), null);
  assert.equal(A.setupButton({ action: "unknown_thing" }), null);
});

test("run card line: the Approve button only beside a waiting count", () => {
  const w = A.wisdomLineView("Used 3 lessons and 1 skill. Saved 1 lesson. 2 skills wait for your OK.");
  assert.equal(w.waiting, true);
  assert.equal(A.wisdomLineView("1 skill waits for your OK").waiting, true);
  assert.equal(A.wisdomLineView("Used 2 lessons. Saved 1 lesson.").waiting, false);
  assert.equal(A.wisdomLineView(""), null);
  assert.equal(A.wisdomLineView(undefined), null);
});

test("Braveheart notice: closed stays closed, comes back after Braveheart was off", () => {
  const st = store(), flag = A.noticeFlag(st);
  const lines = [NOTICE, "Another notice"];
  assert.deepEqual(A.integrityView(lines, flag).lines, lines);
  flag.close();
  const hidden = A.integrityView(lines, flag);
  assert.deepEqual(hidden.lines, ["Another notice"]);
  assert.equal(flag.closed(), true);
  assert.equal(A.integrityView(["Another notice"], flag).hasNotice, false);   /* Braveheart went off: the flag is dropped */
  assert.equal(flag.closed(), false);
  assert.deepEqual(A.integrityView(lines, flag).lines, lines);   /* on again from a restart: shown again */
});

test("the closed flag survives a broken or missing store", () => {
  const f = A.noticeFlag(null);
  f.close(); f.clear();
  assert.equal(f.closed(), false);
  assert.equal(A.isBraveheartNotice(NOTICE), true);
  assert.equal(A.isBraveheartNotice("Something else"), false);
});

test("the paused line says why in plain words", () => {
  assert.equal(A.PAUSED_WHY, "Paused while Braveheart is on. Turn Braveheart off to change this.");
});
