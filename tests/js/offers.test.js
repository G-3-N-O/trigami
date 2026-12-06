"use strict";
/* The end-of-task offer buttons and the "Check with me first" menu item (trigami/ui/static/offers.js).
   Run by: node --test tests/js/offers.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const O = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "offers.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

const OFFER = { kind: "offer", question: "Say the word and I'll prune the 151 originals.",
  buttons: [{ label: "Yes, prune the 151 originals", answer: "Yes, prune the 151 originals." }, { label: "No, keep them", answer: "No, keep them." }] };

function buttons(box) { const out = []; walk(box, (n) => { if (n.tagName === "button") out.push(n); }); return out; }

test("the box shows the question and two buttons with the plain labels", () => {
  const box = O.buildOffer(fakeDoc, OFFER, () => true);
  assert.match(box.textContent, /prune the 151 originals/);
  assert.deepEqual(buttons(box).map((b) => b.textContent), ["Yes, prune the 151 originals", "No, keep them"]);
});

test("a press hands that answer to the sender once, and turns both buttons off", () => {
  const sent = [];
  const box = O.buildOffer(fakeDoc, OFFER, (a) => { sent.push(a); return true; });
  const [yes, no] = buttons(box);
  yes.fire("click");
  assert.deepEqual(sent, ["Yes, prune the 151 originals."]);
  assert.equal(yes.disabled, true);
  assert.equal(no.disabled, true);
});

test("when the answer could not be sent the buttons come back", () => {
  const box = O.buildOffer(fakeDoc, OFFER, () => false);
  const [yes, no] = buttons(box);
  yes.fire("click");
  assert.equal(yes.disabled, false);
  assert.equal(no.disabled, false);
});

test("a question without buttons says to type the answer; at most two buttons are made", () => {
  const q = O.buildOffer(fakeDoc, { question: "Which folder should I clean first?", buttons: [] }, () => true);
  assert.equal(buttons(q).length, 0);
  assert.match(q.textContent, /Type your answer/);
  const many = O.buildOffer(fakeDoc, { question: "x", buttons: [1, 2, 3].map((i) => ({ label: "L" + i, answer: "A" + i })) }, () => true);
  assert.equal(buttons(many).length, 2);
});

test("model text goes in as text, never as markup", () => {
  const evil = { question: "<img src=x onerror=alert(1)>", buttons: [{ label: "<b>Yes</b>", answer: "<b>Yes</b>" }] };
  const box = O.buildOffer(fakeDoc, evil, () => true);
  let tags = [];
  walk(box, (n) => tags.push(n.tagName));
  assert.ok(!tags.includes("img") && !tags.includes("b"));
  assert.match(box.textContent, /<img/);
});

test("only the newest card gets buttons", () => {
  const a = { className: "run-card", nextElementSibling: null };
  const b = { className: "run-card", nextElementSibling: null };
  const note = { className: "msg user", nextElementSibling: null };
  a.nextElementSibling = note; note.nextElementSibling = b;
  assert.equal(O.isLastCard(a), false);
  assert.equal(O.isLastCard(b), true);
  assert.equal(O.isLastCard({ className: "run-card" }), true);
});

test("sending prefers the page's own send, and otherwise uses an empty message box", () => {
  const calls = [];
  assert.equal(O.sendAnswer({ send: (t) => calls.push(t) }, {}, "Yes."), true);
  assert.deepEqual(calls, ["Yes."]);

  const input = { value: "", dispatchEvent() {} }, clicked = [];
  const doc = { getElementById: (id) => (id === "task-input" ? input : { click: () => clicked.push(input.value) }) };
  assert.equal(O.sendAnswer({}, doc, "No, keep them."), true);
  assert.deepEqual(clicked, ["No, keep them."]);

  input.value = "half-written note";
  const toasts = [];
  assert.equal(O.sendAnswer({ toast: (m) => toasts.push(m) }, doc, "Yes."), false);
  assert.equal(input.value, "half-written note");
  assert.match(toasts[0], /Clear the message box/);
});

test("the footer asks the server and adds the box only when there is an offer on the newest card", async () => {
  const node = fakeDoc.createElement("div");
  node.className = "run-card";
  node.querySelector = () => null;
  global.window = { document: fakeDoc };
  const asked = [];
  const ctx = { api: (m, p) => { asked.push(m + " " + p); return Promise.resolve({ offer: OFFER }); }, toast() {} };
  // the module read `window` when it was loaded, so call through its own document: give the footer the fake one
  const real = O.cardFooter;
  assert.equal(typeof real, "function");
  // a card that is neither finished nor needs_you is skipped before any request
  real(node, { state: "failed" }, ctx);
  assert.deepEqual(asked, []);
  real(node, { state: "needs_you" }, ctx);
  assert.deepEqual(asked, ["GET /api/offers"]);
  delete global.window;
});

test("the menu item flips the switch through the server and names its state", async () => {
  let on = false;
  const toasts = [];
  const ctx = {
    api: (m, p, body) => {
      if (m === "PUT") on = body.on;
      return Promise.resolve({ on });
    },
    toast: (t) => toasts.push(t),
  };
  assert.equal(O.menuItem.label, "Check with me first");
  O.menuItem.onClick(ctx);
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(on, true);
  assert.match(O.menuItem.label, /on for the next task/);
  assert.match(toasts[0], /asks before/);
  O.menuItem.onClick(ctx);
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(on, false);
  assert.equal(O.menuItem.label, "Check with me first");
});

test("register adds one footer and one menu item", () => {
  const T = {};
  O.register(T);
  assert.equal(T.cardFooter.length, 1);
  assert.equal(T.composerMenu.length, 1);
  assert.equal(T.composerMenu[0].id, "check-first");
});
