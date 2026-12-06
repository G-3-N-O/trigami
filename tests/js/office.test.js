"use strict";
/* The "Open with Office without asking" Settings section (trigami/ui/static/office.js). Run by: node --test tests/js/office.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const O = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "office.js"));

test("the section says when Trigami asks and when it does not, in plain words", () => {
  const all = O.RULES.join(" ");
  assert.match(all, /asks you before it opens a Word, Excel or PowerPoint file/);
  assert.match(all, /file the assistant made itself in this task/);
  assert.match(all, /Under Braveheart, the choice below decides/);
  assert.match(all, /a file that does not pass the check is never opened/);
  assert.match(all, /another computer, a whole drive, your whole user folder and Trigami's own folders cannot be added/);
});

test("it exposes a render function for the Safety tab", () => {
  assert.equal(typeof O.render, "function");
});

test("the Braveheart choice has three plain options and a note under Open all", () => {
  assert.deepEqual(O.MODES.map((m) => m[0]), ["open_all", "scan_pass", "ask"]);
  assert.deepEqual(O.MODES.map((m) => m[1]), ["Open all (default)", "Open only files that pass the safety check", "Always ask"]);
  assert.equal(O.OPEN_ALL_NOTE, "A file from the internet could make Office contact a web address when it opens; macros stay off.");
});
