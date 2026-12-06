"use strict";
/* The Microsoft 365 Settings section (trigami/ui/static/graph.js). Run by: node --test tests/js/graph.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const G = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "graph.js"));

test("the status line says what is going on in plain words", () => {
  assert.match(G.stateLine({ secure_store: false }), /no secure store/);
  assert.match(G.stateLine({ secure_store: true, connected: false, flow: {} }), /Not signed in/);
  assert.match(G.stateLine({ secure_store: true, connected: true, account: "sam@contoso.test", flow: {} }), /Signed in as sam@contoso.test/);
  assert.match(G.stateLine({ secure_store: true, connected: true, reconnect_needed: true, flow: {} }), /sign in again/);
  assert.match(G.stateLine({ secure_store: true, connected: false, flow: { state: "waiting" } }), /Waiting/);
  assert.equal(G.stateLine({ secure_store: true, connected: false, flow: { state: "failed", message: "The sign-in was declined." } }), "The sign-in was declined.");
});

test("the status line tells the person to save again when the stored settings could not be verified", () => {
  const msg = "The saved Microsoft 365 settings could not be verified. Type them and press Save again.";
  assert.equal(G.stateLine({ secure_store: true, settings_problem: msg, connected: false, flow: {} }), msg);
});

test("the rules say there is no delete tool and ships no client ID", () => {
  const all = G.RULES.join(" ");
  assert.match(all, /no delete/i);
  assert.match(all, /ships no client ID/);
});

test("the rules are true about privacy: what it reads goes to the model in use, like a file the assistant reads", () => {
  const all = G.RULES.join(" ");
  assert.doesNotMatch(all, /stays on this computer/);
  assert.doesNotMatch(all, /not sent to a cloud/);
  assert.match(all, /goes to the model you are using, like a file the assistant reads/);
  assert.match(all, /cloud model it is sent to that cloud/);
  assert.match(all, /Private mode, the helper-model fallback and the advisor treat it exactly like/);
});

test("the rules say what each safety profile does with a write", () => {
  const all = G.RULES.join(" ");
  assert.doesNotMatch(all, /every write asks you first\./);
  assert.match(all, /normal profile asks for every write/);
  assert.match(all, /trusted-machine profile and Braveheart do not ask/);
  assert.match(all, /asks after the assistant has read a page in your own browser/);
});

test("the rules explain why the permissions end in .All", () => {
  const all = G.RULES.join(" ");
  assert.match(all, /Files\.Read\.All/);
  assert.match(all, /Files\.ReadWrite\.All/);
  assert.match(all, /shared with you/);
  assert.match(all, /personal Microsoft account can grant/);
});

test("it exposes a render function for the Connections tab", () => {
  assert.equal(typeof G.render, "function");
});
