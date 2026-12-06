"use strict";
/* The Settings row of the admin helper (trigami/ui/static/adminhelper.js). Run: node --test tests/js/adminhelper.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const AH = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "adminhelper.js"));

test("the status words", () => {
  const st = (r) => AH.stateText(Object.assign({ supported: true, available: true, busy: "", status: {} }, r));
  assert.match(st({}), /^Not installed\.$/);
  assert.match(st({ available: false }), /does not include the helper program/);
  assert.match(st({ status: { installed: true, running: true, mine: true, version: "1.0.0" } }), /^Installed and ready \(version 1\.0\.0\)\.$/);
  assert.match(st({ status: { installed: true, running: false, version: "1.0.0" } }), /not running/);
  assert.match(st({ status: { installed: true, running: true, mine: false } }), /another Windows account/);
  assert.match(st({ busy: "install" }), /Answer the Windows prompt/);
  assert.match(st({ busy: "remove" }), /Removing/);
  assert.match(st({ supported: false }), /Windows only/);
});

test("the words for Settings", () => {
  assert.equal(AH.LABEL, "Admin helper");
  assert.equal(AH.HINT, "Lets Trigami install a short list of tools for everyone on this PC after you click, without a Windows prompt each time. Installing or removing it asks Windows once.");
});

test("the row asks for its status the moment it is built, before it is attached to the page", async () => {
  const { fakeDoc } = require("./fake_dom.js");
  function h(tag, opts) {
    const el = fakeDoc.createElement(tag);
    opts = opts || {};
    if (opts.cls) el.className = opts.cls;
    if (opts.text != null) el.textContent = opts.text;
    Object.keys(opts.attrs || {}).forEach((k) => el.setAttribute(k, opts.attrs[k]));
    if (opts.on) Object.keys(opts.on).forEach((k) => el.addEventListener(k, opts.on[k]));
    for (let i = 2; i < arguments.length; i++) if (arguments[i]) el.appendChild(arguments[i]);
    return el;
  }
  const calls = [];
  const status = { supported: true, available: true, busy: "", status: { installed: true, running: true, mine: true, version: "1.0.0" }, last: null };
  AH.init({ h, api: (m, u) => { calls.push(m + " " + u); return Promise.resolve(status); }, fail() {}, askConfirm: () => Promise.resolve(true) });
  const row = AH.row();  /* not attached anywhere: isConnected is undefined */
  assert.deepEqual(calls, ["GET /api/adminhelper"]);
  await new Promise((r) => setTimeout(r, 0));
  assert.match(row.textContent, /Installed and ready \(version 1\.0\.0\)/);
  const btn = row.children.find((c) => c.children && c.children.some((b) => b.tagName === "button")).children[0];
  assert.equal(btn.textContent, "Remove");
  assert.ok(!btn.disabled);
});
