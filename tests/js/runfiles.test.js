"use strict";
/* Build 73 (item 135): trigami/ui/static/runfiles.js (size label, which files get Open, URLs, the block under an answer).
   Run with: node --test tests/js/runfiles.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { fakeDoc, walk } = require("./fake_dom.js");

const R = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "runfiles.js"));

test("size labels are short and plain", () => {
  assert.equal(R.sizeLabel(0), "0 B");
  assert.equal(R.sizeLabel(900), "900 B");
  assert.equal(R.sizeLabel(2048), "2.0 KB");
  assert.equal(R.sizeLabel(50 * 1024), "50 KB");
  assert.equal(R.sizeLabel(3 * 1024 * 1024), "3.0 MB");
  assert.equal(R.sizeLabel(250 * 1024 * 1024), "250 MB");
  assert.equal(R.sizeLabel("junk"), "0 B");
});

test("Open is offered for a PDF or a picture only", () => {
  for (const ok of ["a.pdf", "A.PDF", "x/y/p.png", "p.JPG", "p.jpeg", "p.gif", "p.webp"]) assert.equal(R.canOpen(ok), true, ok);
  for (const no of ["a.docx", "a.html", "a.svg", "a.js", "a.txt", "a.pdf.exe", "pdf", "", null]) assert.equal(R.canOpen(no), false, String(no));
});

test("the download address encodes the path", () => {
  assert.equal(R.url("a b/c&d#e.pdf", false), "/api/files/download?path=a%20b%2Fc%26d%23e.pdf");
  assert.equal(R.url("x.png", true), "/api/files/download?path=x.png&inline=1");
});

test("the full path uses the folder's own slash", () => {
  assert.equal(R.fullPath("C:\\Work\\proj", "sub/a.pdf"), "C:\\Work\\proj\\sub\\a.pdf");
  assert.equal(R.fullPath("/home/me/proj/", "a.pdf"), "/home/me/proj/a.pdf");
  assert.equal(R.fullPath("", "a.pdf"), "a.pdf");
});

test("nothing to show gives no block", () => {
  assert.equal(R.node(null), null);
  assert.equal(R.node({ root: "C:\\p", items: [] }), null);
});

test("the block lists each file with Download, and Open only for a PDF or picture", () => {
  global.document = fakeDoc;
  try {
    const box = R.node({ root: "C:\\p", more: 2, items: [
      { path: "AI_Dangers_Essay.docx", name: "AI_Dangers_Essay.docx", size: 2048, mtime: 1 },
      { path: "AI_Dangers_Essay.pdf", name: "AI_Dangers_Essay.pdf", size: 4096, mtime: 2, open: true }] });
    const links = [], texts = [];
    walk(box, (n) => { if (n.tagName === "a") links.push(n); if (n.isText || n.tagName === "span" || n.tagName === "p") texts.push(n.textContent); });
    const all = texts.join("|");
    assert.ok(all.includes("C:\\p\\AI_Dangers_Essay.docx"));
    assert.ok(all.includes("C:\\p\\AI_Dangers_Essay.pdf"));
    assert.match(all, /and 2 more/);
    const names = links.map((a) => a.textContent);
    assert.deepEqual(names, ["Download", "Download", "Open"]);
    const open = links.find((a) => a.textContent === "Open");
    assert.equal(open.getAttribute("target"), "_blank");
    assert.equal(open.getAttribute("rel"), "noopener noreferrer");
    assert.equal(open.getAttribute("href"), "/api/files/download?path=AI_Dangers_Essay.pdf&inline=1");
    assert.equal(links[0].getAttribute("href"), "/api/files/download?path=AI_Dangers_Essay.docx");
    assert.equal(links[0].getAttribute("download"), "");
  } finally {
    delete global.document;
  }
});
