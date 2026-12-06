"use strict";
/* Build 89 (item 248 j): the phone plan header is ONE header, the "not ticked yet" note comes before the step text and is never cut off,
   the header stays at the top of the sheet, and the active step is marked. Source checks, like the build 88 layout tests.
   node --test tests/js/build89_plan_header.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
const CSS = fs.readFileSync(path.join(STATIC, "app.css"), "utf8");

const rule = (sel) => {   /* the body of a one-line CSS rule whose selector is exactly sel */
  const at = CSS.indexOf("\n" + sel + " {");
  assert.ok(at >= 0, sel + " is in app.css");
  return CSS.slice(at, CSS.indexOf("}", at));
};

test("the header text puts the not-ticked note in the lead, before the step text", () => {
  const lead = /var lead = "Plan: "[^\n]*not ticked yet: [^\n]*\n/.exec(SRC);
  assert.ok(lead, "the lead holds the note");
  assert.ok(!/cur\.text[^\n]*not ticked yet/.test(lead[0]), "the step text does not come before the note");
  assert.ok(/cls: "plan-fold-lead", text: lead/.test(SRC) && /cls: "plan-fold-step", text: ": " \+ cur\.text/.test(SRC), "lead and step text are separate parts");
});

test("the header line wraps (no ellipsis) so the note is whole", () => {
  const r = rule(".plan-fold-line");
  assert.ok(!/nowrap|ellipsis/.test(r), "no nowrap or ellipsis on the header line");
  assert.ok(/white-space:\s*normal/.test(r));
});

test("one header on a phone: the 'Plan 3/7' head is hidden there and the header line is sticky", () => {
  const phone = CSS.slice(CSS.indexOf("build 89 (item 248 j)"));
  assert.ok(/\.plan-fold > \.plan-head \{ display: none; \}/.test(phone));
  assert.ok(/\.plan-fold-line \{[^}]*position: sticky;[^}]*top:/.test(phone));
  assert.ok(/min-width: 721px\) \{ \.plan-fold-line \{ display: none; \} \}/.test(CSS), "wide screens keep the Plan head only");
});

test("the active step has a tint and a bar from theme tokens", () => {
  const r = rule(".plan-simple li.current");
  assert.ok(/background:\s*var\(--accent-soft\)/.test(r) && /box-shadow:\s*inset[^;]*var\(--accent\)/.test(r));
});

test("the old Show all button style no longer leaks onto the plan details", () => {
  assert.ok(/\nbutton\.plan-fold \{/.test(CSS));
  assert.ok(!/\n\.plan-fold \{/.test(CSS));
});

test("the chat stays pinned to its last line when the plan box changes height", () => {
  assert.ok(/wasStuck = !!lg0 && stick\(lg0\)/.test(SRC) && /wasStuck && lg3\) lg3\.scrollTop = lg3\.scrollHeight/.test(SRC));
  assert.ok(/foldStuck/.test(SRC));
});
