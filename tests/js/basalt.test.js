"use strict";
/* The Basalt setup section (trigami/ui/static/basalt.js): the progress sentence. Run: node --test tests/js/basalt.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const B = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "basalt.js"));

test("progress text shows bytes, rate and time left while downloading", () => {
  const t = B.progressText({ state: "running", text: "Downloading m.basalt", done: 5e9, total: 1.3e11, rate: 2.5e8, eta_s: 500 });
  assert.match(t, /Downloading m\.basalt/);
  assert.match(t, /5\.0 GB of 130 GB|5 GB of 130 GB/);
  assert.match(t, /0\.3 GB\/s|0\.2 GB\/s|0\.25 GB\/s/);
  assert.match(t, /about 8 min left/);
});

test("progress text for the idle, canceled and done states", () => {
  assert.equal(B.progressText({ state: "idle" }), "");
  assert.equal(B.progressText({ state: "done" }), "Finished.");
  assert.match(B.progressText({ state: "canceled", text: "Canceled. Resume continues." }), /Canceled/);
});

test("the checking-the-part sentence passes through unchanged", () => {
  const t = B.progressText({ state: "running", text: "Checking the part of m.basalt already downloaded (3.0 GB)", done: 1e9, total: 3e9, rate: 0, eta_s: null });
  assert.match(t, /^Checking the part of m\.basalt already downloaded/);
});
