"use strict";
/* Build 85 (item 233): the step list shows edit sizes ("Edited game.py +10 -15"), also on the finished card's file list.
   Run with: node --test tests/js/b85_edit.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const A = require(path.join(STATIC, "activity.js"));
const R = require(path.join(STATIC, "runfiles.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

const line = (name, args, output) => A.describe({ name, args, output, status: "ok" }).text;

test("edit_file label carries the sizes from the result", () => {
  assert.equal(line("edit_file", { path: "src/game.py" }, "Edited src/game.py: lines 40-52 (+13 -10)\n  37| a\n  38| b"), "Edited game.py +13 -10");
  assert.equal(line("edit_file", { path: "game.py" }, "Edited game.py: line 3 (+1 -1)"), "Edited game.py +1 -1");
});

test("edit_file label without sizes keeps the older wording", () => {
  assert.equal(line("edit_file", { path: "game.py" }, "Edited game.py: lines 4-6 (was 1 line, now 3)"), "Edited game.py (lines 4-6)");
  assert.equal(line("edit_file", { path: "game.py" }, ""), "Edited game.py");
});

test("write_file replacing a file shows sizes; a new file or an append does not", () => {
  assert.equal(line("write_file", { path: "game.py", content: "x" }, "wrote 812 bytes to game.py (+10 -15)"), "Edited game.py +10 -15");
  assert.equal(line("write_file", { path: "new.py", content: "hello" }, "wrote 5 bytes to new.py"), "Wrote new.py (5 bytes)");
  assert.equal(line("write_file", { path: "log.txt", content: "more", append: true }, "appended 4 bytes to the end of log.txt"), "Added to log.txt");
});

test("editSizes reads only our own first line", () => {
  assert.deepEqual(A.editSizes("Edited a.py: line 2 (+1 -1)"), { add: 1, rem: 1 });
  assert.equal(A.editSizes("error: nothing\n(+3 -4)"), null);
  assert.equal(A.editSizes(undefined), null);
});

test("the finished card's file list shows the run's added and removed lines", () => {
  global.document = fakeDoc;
  try {
    const n = R.node({ root: "C:\p", items: [{ path: "game.py", name: "game.py", size: 2048, mtime: 0 }, { path: "b.py", name: "b.py", size: 10, mtime: 0 }] },
      { "game.py": { add: 10, rem: 15 } });
    const texts = []; walk(n, (x) => { if (x.tagName === "span") texts.push(x.textContent); });
    assert.ok(texts.some((t) => /\+10 -15, 2\.0 KB/.test(t)), texts.join("|"));
    assert.ok(!texts.some((t) => /b\.py.*\+/.test(t)));
  } finally { delete global.document; }
});

test("app.js wires the sizes into the Detailed list and the card", () => {
  const src = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
  assert.match(src, /summarizeCall\(name, rec\.args, rec\.output\)/);
  assert.match(src, /window\.TrigamiRunFiles\.node\(p\.files, S\.fileDelta\)/);
});
