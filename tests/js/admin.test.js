"use strict";
/* The Windows admin prompt card and waiting line (trigami/ui/static/admin.js). Run: node --test tests/js/admin.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const A = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "admin.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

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
const msgs = [];
A.init({
  h,
  clip: (s) => String(s),
  addMsg: (kind, text) => {
    const m = h("div", { text });
    m.parentNode = {};
    m.remove = function () { this.parentNode = null; };
    msgs.push([kind, text, m]);
    return m;
  },
});

const Q = {
  id: "abc", expiresAt: Date.now() + 60000,
  c: {
    id: "abc", rule: "admin.prompt", reason: "Windows will show a prompt.", args_text: "winget install --id X",
    choices: [{ id: "pc", label: "Approve at the PC" }, { id: "user", label: "Install just for me instead" }, { id: "skip", label: "Skip" }],
  },
};

function buttons(card) { const out = []; walk(card, (n) => { if (n.tagName === "button") out.push(n); }); return out; }

test("the card has exactly the three buttons and no remember or allow-all control", () => {
  const card = A.card(Q, true, () => {});
  assert.deepEqual(buttons(card).map((b) => b.textContent), ["Approve at the PC", "Install just for me instead", "Skip"]);
  assert.match(card.textContent, /Windows will ask for administrator approval/);
  assert.match(card.textContent, /never answered automatically/);
  assert.doesNotMatch(card.textContent, /Don't ask again|Allow all/);
});

test("pressing a button sends that choice id and disables the buttons", () => {
  const sent = [];
  const card = A.card(Q, true, (q, id) => sent.push(id));
  const b = buttons(card);
  b[1].fire("click");
  assert.deepEqual(sent, ["user"]);
  assert.ok(b.every((x) => x.disabled));
});

test("the waiting line comes and goes", () => {
  A.wait({ active: true });
  assert.equal(A.waiting(), true);
  assert.match(msgs[msgs.length - 1][1], /Waiting for a Windows admin prompt/);
  A.wait({ active: false });
  assert.equal(A.waiting(), false);
});

test("the admin helper card has its own title and its three buttons", () => {
  const q = { id: "h1", expiresAt: Date.now() + 60000, c: {
    id: "h1", rule: "admin.helper", reason: "Installing Git can use the admin helper.", args_text: "admin helper: install Git.Git",
    choices: [{ id: "helper", label: "Install with the admin helper" }, { id: "user", label: "Install just for me instead" }, { id: "skip", label: "Skip" }],
  } };
  const card = A.card(q, true, () => {});
  assert.deepEqual(buttons(card).map((b) => b.textContent), ["Install with the admin helper", "Install just for me instead", "Skip"]);
  assert.match(card.textContent, /Install with the admin helper/);
  assert.doesNotMatch(card.textContent, /Windows will ask for administrator approval/);
  assert.match(card.textContent, /never answered automatically/);
});

test("the heading comes from the payload title, else the rule, else a neutral line", () => {
  const head = (c) => { const card = A.card({ ...Q, c: { ...Q.c, ...c } }, true, () => {}); let t = ""; walk(card, (n) => { if (n.tagName === "h3") t = n.textContent; }); return t; };
  assert.equal(head({ rule: "admin.prompt" }), "Windows will ask for administrator approval");
  assert.equal(head({ rule: "admin.helper" }), "Install with the admin helper");
  assert.equal(head({ rule: "vault.fill" }), "Sign in with a saved login?");
  assert.equal(head({ rule: "vault.fill", reason: "Use the saved login for example.com?" }), "Sign in with a saved login?");
  assert.equal(head({ rule: "desktop.act" }), "Use a program on this computer?");
  assert.equal(head({ rule: "something.new" }), "This needs your answer");
  assert.equal(head({ rule: undefined }), "This needs your answer");
  assert.equal(head({ rule: "toString" }), "This needs your answer");
  assert.equal(head({ rule: "vault.fill", title: "Fill in the Acme login?" }), "Fill in the Acme login?");
  assert.equal(head({ rule: "admin.prompt", title: "   " }), "Windows will ask for administrator approval");
});
