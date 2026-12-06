"use strict";
/* Build 86 (1.21.1), W3: the files line while a command runs, the large-file line, and the stale command label.
   Run with: node --test tests/js/build86_chat.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
function load(file) { const full = path.join(STATIC, file); delete require.cache[require.resolve(full)]; return require(full); }

test("no No-changes warning while a command is still running", () => {
  const RF = load("runfiles.js");
  const live = { count: 14, bytes: 1100, recent_bytes: 0, last_change: 1000, now: 1400 };
  assert.equal(RF.liveLine(live, 1400, 1000, true, false).quiet, true);
  const running = RF.liveLine(live, 1400, 1000, true, true);
  assert.equal(running.quiet, false);
  assert.ok(!/No changes/.test(running.text));
});

test("the large-file line is plain and names the file", () => {
  const RF = load("runfiles.js");
  assert.equal(RF.bigWarning({ big: [] }), "");
  assert.equal(RF.bigWarning(null), "");
  const w = RF.bigWarning({ big: [{ path: "scratch.db", size: 1.6 * 1024 * 1024 * 1024 }] });
  assert.match(w, /^Large file: scratch\.db is 1\.6 GB\./);
  assert.match(RF.bigWarning({ big: [{ path: "a", size: 2 ** 30 }, { path: "b", size: 2 ** 31 }] }), /and 1 more/);
});

test("a data file row shows data and no growth figure", () => {
  const RF = load("runfiles.js");
  const mk = (t) => ({ tag: t, children: [], className: "", textContent: "", setAttribute() {}, appendChild(c) { this.children.push(c); return c; } });
  global.document = { createElement: mk };
  try {
    const row = RF.liveRow({ path: "s.db", size: 2048, lines: null, grew: 2048, changed: 0, data: true }, 100);
    const info = row.children.find((c) => /live-file-info/.test(c.className));
    assert.match(info.textContent, /data/);
    assert.doesNotMatch(info.textContent, /new|\+/);
  } finally { delete global.document; }
});

test("a command label with no refresh for 2 minutes is stale and goes away", () => {
  const D = load("diag.js");
  D._reset();
  const realNow = Date.now;
  let t = 1000000;
  Date.now = () => t;
  try {
    D.onWait({ phase: "tool", tool: "shell", elapsed: 0, run: "r" });
    t += 30000;
    assert.equal(D.current(), "Running a command, 30 s");
    assert.equal(D.commandRunning(), true);
    t += 100000;
    assert.equal(D.current(), "");
    assert.equal(D.commandRunning(), false);
    D.onWait({ phase: "tool", tool: "shell", elapsed: 130, run: "r" });   // the watcher's tick brings it back
    assert.match(D.current(), /^Running a command, 2 min/);
    D.clearWait();
    assert.equal(D.current(), "");
  } finally { Date.now = realNow; D._reset(); }
});
