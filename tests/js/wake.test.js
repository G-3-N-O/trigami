"use strict";
/* Wake the model early (trigami/ui/static/wake.js). Run by tests/test_build61_wake.py, or: node --test tests/js/wake.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const W = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "wake.js"));

function rig(over) {
  const r = { t: 0, visible: true, chat: true, text: "", posts: 0, gets: 0, timers: [], reply: { needs_wake: true, state: "waking", eta_s: 200 } };
  r.w = W.create(Object.assign({
    post: () => { r.posts++; return Promise.resolve(r.reply); },
    get: () => { r.gets++; return Promise.resolve(r.reply); },
    isVisible: () => r.visible, isChat: () => r.chat, setText: (t) => { r.text = t; },
    now: () => r.t, later: (fn, ms) => { r.timers.push({ fn, ms }); return r.timers.length; }, cancel: (h) => { if (r.timers[h - 1]) r.timers[h - 1].fn = null; }
  }, over || {}));
  r.tick = async () => { const t = r.timers.filter((x) => x.fn); r.timers = []; for (const x of t) x.fn(); await new Promise((s) => setImmediate(s)); };
  return r;
}
const flush = () => new Promise((s) => setImmediate(s));

test("opening the page asks once and shows the wait", async () => {
  const r = rig();
  assert.equal(r.w.poke("open"), true);
  await flush();
  assert.equal(r.posts, 1);
  assert.equal(r.text, "Waking the model, about 3 min");
});

test("typing during a wake does not ask again: one wake in flight", async () => {
  const r = rig();
  r.w.poke("open");
  await flush();
  for (let i = 0; i < 5; i++) { r.t += 1000; r.w.poke("typing"); }
  assert.equal(r.posts, 1);
});

test("a page that is hidden or not the chat never wakes anything", async () => {
  const r = rig();
  r.visible = false;
  assert.equal(r.w.poke("open"), false);
  r.visible = true; r.chat = false;
  assert.equal(r.w.poke("typing"), false);
  assert.equal(r.posts, 0);
});

test("polling shows Ready when the model is up, then clears", async () => {
  const r = rig();
  r.w.poke("open");
  await flush();
  r.reply = { needs_wake: true, state: "ready", eta_s: 0 };
  await r.tick();
  assert.equal(r.text, "Ready");
  await r.tick();
  assert.equal(r.text, "");
});

test("polling stops while the page is hidden and resumes when it is shown", async () => {
  const r = rig();
  r.w.poke("open");
  await flush();
  r.visible = false;
  await r.tick();
  assert.equal(r.gets, 0);
  assert.equal(r.timers.length, 0);
  r.visible = true;
  r.w.poke("open");
  assert.equal(r.timers.length, 1);
  assert.equal(r.posts, 1);  // looked, did not wake again
});

test("an awake model shows nothing and is not asked again for a minute", async () => {
  const r = rig({});
  r.reply = { needs_wake: true, state: "ready", eta_s: 0 };
  r.w.poke("open");
  await flush();
  assert.equal(r.text, "");
  r.t += 20000;
  assert.equal(r.w.poke("typing"), false);
  r.t += 61000;
  assert.equal(r.w.poke("typing"), true);
});

test("wait text in seconds, minutes and almost ready", () => {
  assert.equal(W.waitText(45), "Waking the model, about 45 s");
  assert.equal(W.waitText(240), "Waking the model, about 4 min");
  assert.equal(W.waitText(3), "Waking the model, almost ready");
});

/* build 66 (item 4): the page refreshes the model picker when the wake finishes */
test("onReady fires once when a wake ends, never when nothing was waking", async () => {
  let ready = 0;
  const r = rig({ onReady: () => { ready++; } });
  r.w.poke("open");
  await flush();
  assert.equal(ready, 0);
  r.reply = { needs_wake: true, state: "ready", eta_s: 0 };
  await r.tick();
  assert.equal(ready, 1);
  await r.tick();
  assert.equal(ready, 1);
  const q = rig({ onReady: () => { ready++; } });
  q.reply = { needs_wake: false };
  q.w.poke("open");
  await flush();
  assert.equal(ready, 1);
});

test("onReady also fires when the server says no wake is needed any more", async () => {
  let ready = 0;
  const r = rig({ onReady: () => { ready++; } });
  r.w.poke("open");
  await flush();
  r.reply = { needs_wake: false };
  await r.tick();
  assert.equal(ready, 1);
});

test("a throwing onReady does not break the wake", async () => {
  const r = rig({ onReady: () => { throw new Error("x"); } });
  r.w.poke("open");
  await flush();
  r.reply = { needs_wake: true, state: "ready", eta_s: 0 };
  await r.tick();
  assert.equal(r.text, "Ready");
});

/* build 121 (B4): the person picks a model */
test("a pick asks once the choice stands, for the last model only, whatever was known before", async () => {
  const asked = [];
  const r = rig({ post: (select) => { asked.push(select); return Promise.resolve(r.reply); } });
  r.reply = { needs_wake: true, state: "ready", eta_s: 0 };
  r.w.poke("open");
  await flush();
  assert.equal(r.w.poke("typing"), false);   // ready, and asked a moment ago
  for (let i = 0; i < 3; i++) r.w.poke("select");   // the arrow keys walk through the list
  assert.deepEqual(asked, [false]);
  assert.equal(r.w.poke("typing"), false);   // the pick is about to ask
  r.reply = { needs_wake: true, state: "waking", eta_s: 90 };
  r.chat = false;                            // "Use" on the Models screen counts too
  await r.tick();
  assert.deepEqual(asked, [false, true]);
  assert.equal(r.text, "Waking the model, about 90 s");
});

test("a pick of a model on this computer asks nothing, and the first keystroke wakes it", async () => {
  let there = true;
  const r = rig({ picks: () => there });
  r.w.poke("open");
  await flush();
  assert.equal(r.text, "Waking the model, about 3 min");
  assert.equal(r.w.poke("select"), true);
  there = false;
  assert.equal(r.w.poke("select"), false);   /* also drops the pick before it, which had not gone out */
  await r.tick();
  assert.deepEqual([r.posts, r.gets, r.text], [1, 0, ""]);
  assert.equal(r.w.poke("typing"), true);
  await flush();
  assert.equal(r.posts, 2);
});

test("an answer about the model before the pick is dropped", async () => {
  const waiting = [];
  const r = rig({ post: () => new Promise((ok) => waiting.push(ok)) });
  r.w.poke("open");
  r.w.poke("select");
  await r.tick();
  waiting[1]({ needs_wake: true, state: "ready", eta_s: 0 });
  await flush();
  waiting[0]({ needs_wake: true, state: "waking", eta_s: 200 });
  await flush();
  assert.equal(r.text, "");
  assert.equal(r.w.state(), "ready");
});

test("another model's job shows in the host's words until it is over", async () => {
  const r = rig();
  r.reply = { needs_wake: true, state: "off", eta_s: 0, busy: "Nano is in the middle of a job." };
  r.w.poke("select");
  await r.tick();
  assert.equal(r.text, "Nano is in the middle of a job.");
  assert.equal(r.timers.filter((x) => x.fn)[0].ms, 15000);
  await r.tick();
  assert.equal(r.gets, 1);
  assert.equal(r.text, "Nano is in the middle of a job.");
  r.reply = { needs_wake: true, state: "off", eta_s: 0 };
  await r.tick();
  assert.equal(r.text, "");
  assert.equal(r.timers.filter((x) => x.fn).length, 0);
});
