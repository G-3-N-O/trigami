"use strict";
/* Launch build (S3/U5): Enter sends, Shift+Enter adds a line, never while an input method is composing.
   Run with: node --test tests/js/enter_sends.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const O = require(path.join(STATIC, "offers.js"));
const key = (extra) => Object.assign({ key: "Enter", ctrlKey: false, metaKey: false, shiftKey: false, altKey: false, isComposing: false, keyCode: 13, defaultPrevented: false }, extra);

test("Enter sends and Shift+Enter adds a line", () => {
  assert.equal(O.enterSends(key()), true);
  assert.equal(O.enterSends(key({ shiftKey: true })), false);
  assert.equal(O.enterSends(key({ ctrlKey: true })), true);
  assert.equal(O.enterSends(key({ metaKey: true })), true);
  assert.equal(O.enterSends(key({ key: "a" })), false);
});

test("never while an input method is composing or another handler took the key", () => {
  assert.equal(O.enterSends(key({ isComposing: true })), false);
  assert.equal(O.enterSends(key({ keyCode: 229 })), false);
  assert.equal(O.enterSends(key({ defaultPrevented: true })), false);
});

test("a touch-only screen keeps Enter as a new line; Ctrl+Enter from a hardware keyboard still sends", () => {
  assert.equal(O.enterSends(key(), true), false);
  assert.equal(O.enterSends(key({ ctrlKey: true }), true), true);
});

test("the message box says so", () => {
  const html = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
  const app = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
  assert.match(html, /Enter sends, Shift\+Enter adds a line/);
  assert.match(app, /Enter sends, Shift\+Enter adds a line/);
  assert.doesNotMatch(app + html, /Ctrl\+Enter sends/);
});
