"use strict";
/* Build 69 (package B7): trigami/ui/static/projectfiles.js (the @ word, completion, chip and settings text).
   Run with: node --test tests/js/projectfiles.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const P = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "projectfiles.js"));

test("the @ word before the caret", () => {
  assert.deepEqual(P.atWord("read @src/ma", 12), { start: 5, query: "src/ma" });
  assert.deepEqual(P.atWord("@", 1), { start: 0, query: "" });
  assert.equal(P.atWord("mail bob@example.com", 20), null, "an @ inside a word is not a reference");
  assert.equal(P.atWord("no at sign", 10), null);
  assert.equal(P.atWord("read @a b", 9), null, "the caret is past the word");
});

test("choosing a row completes the word and keeps the rest", () => {
  let r = P.complete("read @sr and more", 8, "src/main.py");
  assert.equal(r.text, "read @src/main.py and more");
  assert.equal(r.caret, 17);
  r = P.complete("read @sr", 8, "src/");
  assert.equal(r.text, "read @src/ ");
  r = P.complete("plain", 5, "x");
  assert.equal(r.text, "plain");
});

test("chip and settings words are plain", () => {
  assert.equal(P.chipText({ token: "a.py", kind: "file", path: "a.py", chars: 12, cut: false }), "@a.py adds a.py (12 characters)");
  assert.match(P.chipText({ token: "x", kind: "file", path: "x", chars: 4000, cut: true }), /cut/);
  assert.equal(P.chipText({ token: "diff", kind: "diff", chars: 5, cut: false }), "@diff adds git diff (5 characters)");
  assert.match(P.chipText({ token: ".env", kind: "refused", refused: "that path may hold secrets" }), /not added \(that path may hold secrets\)/);
  assert.match(P.settingsText({ instructions: false }), /^Off/);
  assert.match(P.settingsText({ instructions: true, found: [{ name: "AGENTS.md" }] }), /AGENTS\.md/);
  assert.match(P.settingsText({ instructions: true, found: [] }), /None of the files/);
});
