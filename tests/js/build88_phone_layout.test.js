"use strict";
/* Build 88 (problem 5): the phone screen during a long run. The files line sat beside the step text inside the plan checklist (a flex row),
   and seven plan items plus the status lines pushed the message box and the status lines under the bottom navigation bar.
   Layout needs a real browser (tests/b88_phone_shots.py draws it at 390x844, 412x915 and 412x610 and checks for overlaps);
   these tests pin the rules and the phrase-keeping text split. Run with: node --test tests/js/build88_phone_layout.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const css = fs.readFileSync(path.join(STATIC, "app.css"), "utf8");
const js = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");

function rule(selector) {
  const out = [];
  const re = new RegExp("(^|\\n)" + selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\s*\\{([^}]*)\\}", "g");
  let m;
  while ((m = re.exec(css))) out.push(m[2]);
  return out.join(" ");
}

test("a plan item is a two-column grid, so the files line takes its own row under the step text", () => {
  const li = rule(".plan-simple li");
  assert.match(li, /display:\s*grid/);
  assert.match(li, /grid-template-columns:\s*16px minmax\(0,\s*1fr\)/);
  assert.match(rule(".plan-simple li > .live-files-line"), /grid-column:\s*2/);
});

test("the plan sheet scrolls inside its own box and shrinks before the message box does", () => {
  const i = css.indexOf("build 88 (problem 5): the plan sheet above the message box");
  assert.ok(i > 0);
  const block = css.slice(i, i + 900);
  assert.match(block, /@media \(max-width: 720px\)/);
  assert.match(block, /\.plan-simple \{[^}]*overflow-y:\s*auto/);
  assert.match(block, /flex:\s*0 1 auto/);
  assert.match(block, /max-height:\s*min\(50dvh/);
});

test("the files figure is one unbreakable phrase", () => {
  assert.match(rule(".live-files-line .lf-head"), /white-space:\s*nowrap/);
});

class Node {
  constructor(tag, text) { this.tag = tag; this.className = ""; this.kids = []; this.text = text || ""; }
  get firstChild() { return this.kids[0] || null; }
  removeChild(c) { this.kids.splice(this.kids.indexOf(c), 1); }
  appendChild(c) { this.kids.push(c); return c; }
  set textContent(t) { this.kids = [new Node("#text", t)]; }
  get textContent() { return this.tag === "#text" ? this.text : this.kids.map((c) => c.textContent).join(""); }
}

function makeFill() {
  const src = /function lfFill\(b, text\) \{[\s\S]*?\r?\n  \}\r?\n/.exec(js);
  assert.ok(src, "lfFill is in app.js");
  const document = { createElement: (t) => new Node(t), createTextNode: (t) => new Node("#text", t) };
  return new Function("document", src[0] + "\nreturn lfFill;")(document);
}

test("lfFill keeps the text and wraps only the files phrase in .lf-head", () => {
  const fill = makeFill();
  const cases = [
    ["Files: 14 changed, 137.3 KB", "Files: 14 changed, 137.3 KB", ""],
    ["Files: 10 changed, 121 KB (+25 KB in the last 5 min)", "Files: 10 changed, 121 KB", " (+25 KB in the last 5 min)"],
    ["Files: 10 changed, 121 KB. No file changes for 6 min", "Files: 10 changed, 121 KB", ". No file changes for 6 min"],
    ["Files: 5 · 90.2 KB · +90.2 KB / 5 min", "Files: 5 · 90.2 KB", " · +90.2 KB / 5 min"],
    ["Files: 10 · 121 KB. No changes for 6 min", "Files: 10 · 121 KB", ". No changes for 6 min"],
  ];
  for (const [text, head, rest] of cases) {
    const b = new Node("button");
    b.appendChild(new Node("#text", "old text"));
    fill(b, text);
    assert.equal(b.textContent, text);
    assert.equal(b.kids[0].className, "lf-head");
    assert.equal(b.kids[0].textContent, head);
    assert.equal(b.kids.slice(1).map((c) => c.textContent).join(""), rest);
  }
  const plain = new Node("button");
  fill(plain, "No changes for 6 min");
  assert.equal(plain.textContent, "No changes for 6 min");
  assert.equal(plain.kids[0].tag, "#text");
});
