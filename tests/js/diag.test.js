"use strict";
/* Build 69 (package A6): trigami/ui/static/diag.js (the live wait line, the page registrations, the warm-up) and the warm-up call in wake.js.
   Run with: node --test tests/js/diag.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");

function load(file, globals) {
  const full = path.join(STATIC, file);
  delete require.cache[require.resolve(full)];
  const saved = {};
  Object.keys(globals || {}).forEach((k) => { saved[k] = global[k]; global[k] = globals[k]; });
  try { return require(full); } finally { Object.keys(saved).forEach((k) => { if (saved[k] === undefined) delete global[k]; else global[k] = saved[k]; }); }
}

test("plain words for each kind of wait, hidden until it is worth showing", () => {
  const D = load("diag.js");
  assert.equal(D.waitText("engine", "", 34), "Waiting on the engine, 34 s");
  assert.equal(D.waitText("reading", "", 12), "Reading the earlier conversation, 12 s");
  assert.equal(D.waitText("loading", "", 40), "Loading the model, 40 s");
  assert.equal(D.waitText("waking", "", 7), "Waiting for the engine to start, 7 s");
  assert.equal(D.waitText("writing", "", 9), "Writing the answer, 9 s");
  assert.equal(D.waitText("tool", "shell", 6), "Running a command, 6 s");
  assert.equal(D.waitText("tool", "something_else", 6), "Working on a step, 6 s");
  assert.equal(D.waitText("engine", "", 4), "", "a short wait is not worth a flicker");
  assert.equal(D.waitText("engine", "", 130), "Waiting on the engine, 2 min");
  assert.equal(D.waitText("", "", 50), "");
  assert.equal(D.waitText("engine", "", 99999), "", "a stale line goes away by itself");
  assert.ok(D.waitText("tool", "web_search", 30).length <= 60, "fits the status slot");
});

test("a diag_wait event starts the line, counts from how long the wait had already lasted, and an empty phase clears it", () => {
  const D = load("diag.js");
  const real = Date.now;
  let now = 1000000;
  Date.now = () => now;
  try {
    D._reset();
    D.onWait({ run: "r1", step: 1, phase: "engine", elapsed: 15 });
    assert.equal(D.current(), "Waiting on the engine, 15 s");
    now += 20000;
    assert.equal(D.current(), "Waiting on the engine, 35 s");
    D.onWait({ run: "other", phase: "" });          /* another run ending does not clear this one's line */
    assert.equal(D.current(), "Waiting on the engine, 35 s");
    D.onWait({ run: "r1", phase: "" });
    assert.equal(D.current(), "");
    D.onWait(null); D.onWait("junk"); D.onWait({ phase: 5, elapsed: "x" });   /* garbage never throws */
  } finally { Date.now = real; D._reset(); }
});

test("the script adds itself to the registries: the Advanced section, a status slot and the SSE type", () => {
  const win = { Trigami: { statusLine: [() => "early"] } };
  const D = load("diag.js", { window: win });
  const T = win.Trigami;
  assert.equal(T.statusLine.length, 2, "an earlier plug-in is kept");
  assert.equal(typeof T.sse.diag_wait, "function");
  const sec = T.settingsSections.find((s) => s.id === "diag");
  assert.ok(sec && sec.tab === "advanced" && typeof sec.render === "function");
  assert.equal(typeof win.TrigamiWarmUp, "function");
  assert.equal(T.statusLine[1](), "");
  T.sse.diag_wait({ run: "r", phase: "tool", tool: "shell", elapsed: 8 });
  assert.equal(T.statusLine[1](), "Running a command, 8 s");
  D._reset();
});

test("the settings section lists what the report holds before anything is saved", async () => {
  const win = {};
  const D = load("diag.js", { window: win });
  const calls = [];
  const el = (tag) => ({ tag, kids: [], props: {}, addEventListener() {}, appendChild(k) { this.kids.push(k); return k; }, set textContent(v) { this._t = v; if (v === "") this.kids = []; }, get textContent() { return this._t || ""; } });
  const replies = {
    "GET /api/diag/state": { detailed_logging: false, log_bytes: 0 },
    "POST /api/diag/report/prepare": { id: "x1", total_bytes: 2048, files: [{ name: "README.txt", bytes: 300, what: "What is in this report." }, { name: "version.json", bytes: 90, what: "Version." }] }
  };
  const ctx = { h: (tag, props, ...kids) => { const n = el(tag); n.props = props || {}; kids.forEach((k) => k && n.appendChild(k)); return n; },
    api: (m, p) => { calls.push(m + " " + p); return Promise.resolve(replies[m + " " + p]); }, toast() {} };
  const body = el("div");
  win.Trigami.settingsSections.find((s) => s.id === "diag").render(body, ctx);
  await new Promise((s) => setImmediate(s));
  assert.deepEqual(calls, ["GET /api/diag/state"], "opening Settings sends nothing and builds nothing");
  const flat = (n) => [n, ...(n.kids || []).flatMap(flat)];
  const texts = flat(body).map((n) => n.props && n.props.text).filter(Boolean);
  assert.ok(texts.includes("Detailed logging"));
  const prepBtn = flat(body).find((n) => n.props && n.props.text === "Save a problem report");
  prepBtn.props.on.click();
  await new Promise((s) => setImmediate(s));
  assert.ok(calls.includes("POST /api/diag/report/prepare"));
  const after = flat(body).map((n) => n.props && n.props.text).filter(Boolean).join(" | ");
  assert.match(after, /README\.txt/);
  assert.match(after, /version\.json/);
  assert.match(after, /Nothing has been sent/);
  assert.match(after, /Save the file/);
  assert.equal(calls.filter((c) => c.indexOf("report/file") >= 0).length, 0, "nothing is downloaded until the person presses Save");
});

test("the warm-up asks at most once per idle period and never throws", () => {
  const sent = [];
  const win = {};
  const doc = { querySelector: () => ({ content: "tok" }), getElementById: () => null };
  const D = load("diag.js", { window: win, document: doc, fetch: (u, o) => { sent.push([u, o.method]); return Promise.resolve({}); } });
  const real = Date.now;
  let now = 5e12;
  Date.now = () => now;
  try {
    D._reset();
    global.document = doc; global.fetch = (u, o) => { sent.push([u, o.method]); return Promise.resolve({}); };
    assert.equal(D.warmUp(), true);
    assert.equal(D.warmUp(), false);
    now += 599000;
    assert.equal(D.warmUp(), false);
    now += 2000;
    assert.equal(D.warmUp(), true);
    assert.deepEqual(sent.map((x) => x.join(" ")), ["/api/diag/warm POST", "/api/diag/warm POST"]);
    global.fetch = () => { throw new Error("offline"); };
    now += 700000;
    assert.equal(D.warmUp(), false);   /* a failing request is swallowed */
  } finally { Date.now = real; delete global.document; delete global.fetch; D._reset(); }
});

test("wake.js asks for the warm-up when the page opens, not when the person types", async () => {
  let warm = 0;
  const W = load("wake.js", { window: { TrigamiWarmUp: () => { warm++; } } });
  const mk = (over) => W.create(Object.assign({ post: () => Promise.resolve({ needs_wake: false }), get: () => Promise.resolve({}), isVisible: () => true, isChat: () => true,
    setText() {}, now: () => 0, later: () => 1, cancel() {} }, over || {}));
  mk().poke("typing");
  assert.equal(warm, 0);
  mk({ isChat: () => false }).poke("open");
  assert.equal(warm, 0, "not on the chat page");
  mk({ isVisible: () => false }).poke("open");
  assert.equal(warm, 0, "not while the page is hidden");
  mk().poke("open");
  assert.equal(warm, 1);
  const bad = load("wake.js", { window: { TrigamiWarmUp: () => { throw new Error("x"); } } });
  assert.doesNotThrow(() => bad.create({ post: () => Promise.resolve({ needs_wake: false }), get: () => Promise.resolve({}), isVisible: () => true, isChat: () => true, setText() {}, now: () => 0, later: () => 1, cancel() {} }).poke("open"));
});
