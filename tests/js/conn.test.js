"use strict";
/* Build 73 (item 133): the page notices a server that stopped answering. The pure part of app.js plus checks that the page wires it.
   node --test tests/js/conn.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8");
const BLOCK = SRC.slice(SRC.indexOf("/* CONN-PURE-BEGIN"), SRC.indexOf("/* CONN-PURE-END */"));
const C = new Function(BLOCK + "; return { connMessage, connDelay, isNetworkError, createConn };")();
const flush = () => new Promise((s) => setImmediate(s));

function rig(probeResults) {
  const r = { lost: 0, back: 0, probes: 0, timers: [], results: probeResults.slice() };
  r.c = C.createConn({
    probe: () => { r.probes++; return r.results.shift() ? Promise.resolve({}) : Promise.reject(new Error("down")); },
    onLost: () => { r.lost++; }, onBack: () => { r.back++; },
    later: (fn, ms) => { r.timers.push({ fn, ms, live: true }); return r.timers.length - 1; },
    cancel: (h) => { if (r.timers[h]) r.timers[h].live = false; }
  });
  r.fire = async () => { const t = r.timers.filter((x) => x.live).pop(); t.live = false; t.fn(); await flush(); };
  return r;
}

test("message names the computer, never a fixed one, and falls back", () => {
  assert.equal(C.connMessage("DEVBOX"), "Trigami on DEVBOX is not answering. Trying again...");
  assert.equal(C.connMessage(""), "Trigami on this computer is not answering. Trying again...");
  assert.equal(C.connMessage(null), "Trigami on this computer is not answering. Trying again...");
});
test("backoff is 1, 2, 4, 8 then 10 seconds", () => {
  assert.deepEqual([0, 1, 2, 3, 4, 9].map(C.connDelay), [1000, 2000, 4000, 8000, 10000, 10000]);
});
test("only a fetch with no answer counts as lost", () => {
  assert.equal(C.isNetworkError({ network: true }), true);
  assert.equal(C.isNetworkError({ status: 500 }), false);
  assert.equal(C.isNetworkError(null), false);
});
test("first failure says so once; retries back off; an answer clears it", async () => {
  const r = rig([false, false, true]);
  assert.equal(r.c.fail(), true);
  assert.equal(r.c.fail(), false);
  assert.equal(r.lost, 1);
  assert.equal(r.timers[0].ms, 1000);
  await r.fire();
  assert.equal(r.timers[1].ms, 2000);
  await r.fire();
  assert.equal(r.timers[2].ms, 4000);
  assert.equal(r.c.isLost(), true);
  await r.fire();
  assert.equal(r.c.isLost(), false);
  assert.equal(r.back, 1);
  assert.equal(r.probes, 3);
});
test("a normal answer from another request clears the notice and stops the retry timer", () => {
  const r = rig([]);
  r.c.fail();
  assert.equal(r.c.ok(), true);
  assert.equal(r.timers[0].live, false);
  assert.equal(r.back, 1);
  assert.equal(r.c.ok(), false);
});
test("the retry stops growing past 10 seconds", async () => {
  const r = rig([false, false, false, false, false, false]);
  r.c.fail();
  for (let i = 0; i < 6; i++) await r.fire();
  assert.equal(r.timers[r.timers.length - 1].ms, 10000);
});
test("page wiring: Send keeps the text when disconnected, Idle is never shown, no fixed computer name", () => {
  assert.match(SRC, /if \(CONN\.isLost\(\)\) \{[^}]*connMessage\(knownName\(\)\)[^}]*return;/);
  assert.match(SRC, /if \(CONN\.isLost\(\)\) label = "Not connected"/);
  assert.doesNotMatch(BLOCK, new RegExp(["SAND" + "BOX", "QUAN" + "TUM"].join("|")));
  assert.match(SRC, /e\.network = true; CONN\.fail\(\)/);
});
