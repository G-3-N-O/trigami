"use strict";
/* Build 126, part A: while a start is being answered (a project on another machine is looked at first) the page can stop it.
   app.js is one big closure, so send() and what it uses are cut out of the source and run on their own.
   Run with: node --test tests/js/build126_start.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8").replace(/\r\n/g, "\n");
function between(a, b) { const i = SRC.indexOf(a), j = SRC.indexOf(b, i); assert.ok(i >= 0 && j > i, a); return SRC.slice(i, j); }
const CODE = between("  function setRunning(on) {", "    $(\"#btn-send\").disabled = false;   /* build 60") + "  }\n"
  + between("  function send(again) {", "  /* The run was refused because this page is reachable")   /* send() and postStart() */
  + between("  function cancelRun() {", "  /* ================= pictures, the model picker");

function page() {
  const els = {};
  const $ = (sel) => (els[sel] = els[sel] || { hidden: sel === "#btn-cancel", disabled: false, value: "", getAttribute: () => null });
  const S = { running: false, starting: false, startSlow: false, pics: [], chatId: "c1", st: null, userShown: {}, question: null };
  const sent = [], said = [], timers = new Map();
  let n = 0, waiting = null;
  const api = (method, url, body) => {
    sent.push([url, body]);
    if (url !== "/api/run") return Promise.resolve({ ok: true, idle: true });
    return new Promise((resolve, reject) => { waiting = { resolve, reject }; });
  };
  const stubs = {
    $, S, api, window: {}, LF: undefined, PROG: undefined, cancelPoll: { pressed: false }, cancelReset: () => {}, cancelButtonSet: () => {},
    toast: (t) => said.push(t), fail: (e) => said.push(e.message), addMsg: (kind, text) => said.push(kind + ": " + text),
    autosize: () => {}, clearPics: () => {}, CONN: { isLost: () => false }, picRunBody: (task) => ({ task }), modelLabel: () => "", askConfirm: () => {},
    withCostlyConfirm: (call) => call(false), isNetworkError: () => false, nudgeNewProject: () => {},
    setTimeout: (fn, ms) => { timers.set(++n, { fn, ms }); return n; }, clearTimeout: (id) => timers.delete(id),
  };
  const make = new Function(...Object.keys(stubs), CODE + "; return { send, cancelRun, setRunning };");
  const f = make(...Object.values(stubs));
  return { S, sent, said, timers, button: $("#btn-cancel"), box: $("#task-input"), send$: $("#btn-send"), ...f,
    type(t) { $("#task-input").value = t; },
    later() { const all = [...timers.values()]; timers.clear(); all.forEach((t) => t.fn()); return all.map((t) => t.ms); },
    answer(r) { waiting.resolve(r); return new Promise((done) => setImmediate(done)); },
    refuse(message) { waiting.reject(Object.assign(new Error(message), { status: 400 })); return new Promise((done) => setImmediate(done)); } };
}

/* setRunning is cut off before the buttons it does not matter for here; the line that decides Cancel is in the part that is kept */
test("the line that shows Cancel is in the part under test", () => assert.match(CODE, /btn-cancel"\)\.hidden = !on && !S\.startSlow;/));

test("a slow start shows Cancel after half a second, and a repaint of the idle page leaves it there", async () => {
  const p = page();
  p.type("fix it"); p.send();
  assert.equal(p.button.hidden, true);
  assert.deepEqual(p.later(), [500]);
  assert.equal(p.button.hidden, false);
  p.setRunning(false);   /* the page's state is read again while the answer is still out */
  assert.equal(p.button.hidden, false);
  await p.answer({ run: "r1" });
  assert.equal(p.button.hidden, false);   /* the run is going */
  assert.deepEqual([p.S.running, p.S.starting, p.S.startSlow, p.box.value], [true, false, false, ""]);
});

test("Cancel during a slow start sends the usual cancel; the refusal is shown as others are and the text stays", async () => {
  const p = page();
  p.type("fix it"); p.send(); p.later();
  p.cancelRun();
  assert.deepEqual(p.sent.map((s) => s[0]), ["/api/run", "/api/cancel"]);
  await p.refuse("Stopped. The task was not started.");
  assert.deepEqual(p.said, ["Stopped. The task was not started."]);
  assert.deepEqual([p.button.hidden, p.box.value, p.send$.disabled, p.S.running, p.S.starting], [true, "fix it", false, false, false]);
});

test("a refused start hides Cancel again and keeps the text", async () => {
  const no = "This project works on sandbox, but there is no folder C:\\x on it.";
  const p = page();
  p.type("fix it"); p.send(); p.later();
  await p.refuse(no);
  assert.deepEqual(p.said, [no]);
  assert.deepEqual([p.button.hidden, p.box.value, p.send$.disabled], [true, "fix it", false]);
});

test("a start that answers at once never shows Cancel on the way", async () => {
  const p = page();
  p.type("fix it"); p.send();
  await p.answer({ run: "r1" });
  assert.equal(p.timers.size, 0);
  assert.equal(p.button.hidden, false);
  const q = page();
  q.type("fix it"); q.send();
  await q.refuse("no");
  assert.deepEqual([q.button.hidden, q.timers.size], [true, 0]);
});

test("a message for the queue starts no timer, and Esc also covers a start", () => {
  const p = page();
  p.S.running = true;
  p.type("and then this"); p.send();
  assert.deepEqual([p.timers.size, p.S.starting], [0, false]);
  assert.match(SRC, /if \(\(S\.running \|\| S\.starting\) && !typing\) \{ e\.preventDefault\(\); cancelRun\(\); \}/);
});
