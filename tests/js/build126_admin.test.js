"use strict";
/* Build 126, part B: the remembered "Don't ask again on this computer" in Settings > Safety.
   Run with: node --test tests/js/build126_admin.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fakeDoc, walk } = require("./fake_dom.js");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8").replace(/\r\n/g, "\n");
function between(a, b) { const i = SRC.indexOf(a), j = SRC.indexOf(b, i); assert.ok(i >= 0 && j > i, a); return SRC.slice(i, j); }
const DOM = between("  function h(tag, props) {", "  function pick(o, keys) {");

function row(answer) {
  const sent = [], failed = [], seen = { redrawn: 0 };
  const api = (...args) => { sent.push(args); return answer ? Promise.reject(new Error(answer)) : Promise.resolve({ remembered: "" }); };
  const make = new Function("document", "api", "fail", DOM + between("  function adminRememberedRow(", "  function secSafety(") + "; return adminRememberedRow;")(fakeDoc, api, (e) => failed.push(e.message));
  const node = make("2026-12-27", () => { seen.redrawn += 1; });
  const all = [];
  walk(node, (n) => all.push(n));
  return { all, button: all.find((n) => n.tagName === "button"), sent, failed, seen };
}
const settle = () => new Promise((r) => setTimeout(r, 0));

test("one line with the date and one button", () => {
  const r = row();
  assert.ok(r.all.some((n) => n.textContent === "Starts as administrator on this computer without asking (since 2026-12-27)."));
  assert.equal(r.all.filter((n) => n.tagName === "button").length, 1);
  assert.equal(r.button.textContent, "Ask again next time");
  assert.equal(r.all.filter((n) => n.tagName === "input").length, 0);
});

test("the button takes the answer back and sends nothing else", async () => {
  const r = row();
  r.button.fire("click"); await settle();
  assert.deepEqual(r.sent, [["DELETE", "/api/windows-admin/remembered"]]);
  assert.equal(r.seen.redrawn, 1);
});

test("a refusal is shown and the button works again", async () => {
  const r = row("Trigami is not running as administrator, so it cannot change this now.");
  r.button.fire("click"); await settle();
  assert.equal(r.failed.length, 1);
  assert.equal(r.button.disabled, false);
  assert.equal(r.seen.redrawn, 0);
});

test("the panel shows the row only when something is remembered", () => {
  assert.match(SRC, /if \(admin\.remembered\) adminPanel\.appendChild\(adminRememberedRow\(admin\.remembered,/);
});
