"use strict";
/* Build 81 (1.18.0): the live files line and list in trigami/ui/static/runfiles.js (size and growth labels, the quiet-minutes thresholds,
   "just changed", the sort order, the painted list). Run with: node --test tests/js/runfiles_live.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { fakeDoc, walk } = require("./fake_dom.js");

const R = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "runfiles.js"));
global.document = fakeDoc;

const KB = 1024;

test("list sizes always carry one decimal for KB and MB", () => {
  assert.equal(R.sizeLabel1(0), "0 B");
  assert.equal(R.sizeLabel1(1023), "1023 B");
  assert.equal(R.sizeLabel1(12.3 * KB), "12.3 KB");
  assert.equal(R.sizeLabel1(50 * KB), "50.0 KB");
  assert.equal(R.sizeLabel1(3 * KB * KB), "3.0 MB");
  assert.equal(R.sizeLabel1("junk"), "0 B");
});

test("growth since the run started: new, plus, minus, nothing", () => {
  assert.equal(R.growthLabel({ size: 4096, grew: 4096 }), "new");
  assert.equal(R.growthLabel({ size: 30 * KB, grew: Math.round(12.3 * KB) }), "+12.3 KB");
  assert.equal(R.growthLabel({ size: 1 * KB, grew: -1 * KB }), "-1.0 KB");
  assert.equal(R.growthLabel({ size: 900, grew: 0 }), "");
  assert.equal(R.growthLabel({ size: 900, grew: 300 }), "+300 B");
  assert.equal(R.growthLabel(null), "");
});

test("line counts: plural, one, none for binary or too big", () => {
  assert.equal(R.lineLabel({ lines: 1203 }), "1,203 lines");
  assert.equal(R.lineLabel({ lines: 1 }), "1 line");
  assert.equal(R.lineLabel({ lines: 0 }), "0 lines");
  assert.equal(R.lineLabel({ lines: null }), "");
  assert.equal(R.lineLabel({}), "");
  assert.equal(R.lineLabel({ lines: -3 }), "");
});

test("just changed means within the last 10 seconds", () => {
  assert.equal(R.justChanged({ changed: 1000 }, 1000), true);
  assert.equal(R.justChanged({ changed: 1000 }, 1010), true);
  assert.equal(R.justChanged({ changed: 1000 }, 1011), false);
  assert.equal(R.justChanged({ changed: 1001 }, 1000), true);   // a clock a second behind is still "just now"
  assert.equal(R.justChanged({ changed: 1010 }, 1000), false);  // far in the future is not
  assert.equal(R.justChanged({}, 1000), false);
});

test("newest first, ties by name, the input is left alone", () => {
  const items = [{ path: "b.py", changed: 5 }, { path: "a.py", changed: 5 }, { path: "old.py", changed: 1 }, { path: "new.py", changed: 9 }];
  const got = R.sortLive(items).map((x) => x.path);
  assert.deepEqual(got, ["new.py", "a.py", "b.py", "old.py"]);
  assert.equal(items[0].path, "b.py");
  assert.deepEqual(R.sortLive(null), []);
});

test("the quiet clock starts at the last change, or at the start of the run", () => {
  const live = { count: 3, last_change: 1000 };
  assert.equal(R.quietMinutes(live, 1000 + 179, 0), 0);
  assert.equal(R.quietMinutes(live, 1000 + 180, 0), 3);
  assert.equal(R.quietMinutes(live, 1000 + 6 * 60 + 5, 0), 6);
  assert.equal(R.quietMinutes(null, 5000 + 179, 5000), 0);   // nothing changed at all: counted from the start of the run
  assert.equal(R.quietMinutes(null, 5000 + 200, 5000), 3);
  assert.equal(R.quietMinutes(null, 5000 + 200, 0), 0);      // no clock to count from
  assert.equal(R.quietMinutes({ last_change: 0 }, 5000 + 400, 5000), 6);
  assert.equal(R.quietMinutes({ last_change: 100 }, 5000 + 200, 5000), 3); // the later of the two counts
});

test("the compact line, in its three forms", () => {
  const live = { count: 10, bytes: 121 * KB, recent_bytes: 25 * KB, last_change: 2000 };
  const L = (t, q) => ({ text: t, full: t, quiet: q });
  assert.deepEqual(R.liveLine(live, 2010, 1000), L("Files: 10 changed, 121.0 KB (+25.0 KB in the last 5 min)", false));
  assert.deepEqual(R.liveLine({ ...live, recent_bytes: 0 }, 2010, 1000), L("Files: 10 changed, 121.0 KB", false));
  assert.deepEqual(R.liveLine(live, 2000 + 6 * 60, 1000), L("Files: 10 changed, 121.0 KB. No file changes for 6 min", true));
  assert.deepEqual(R.liveLine(null, 1000 + 100, 1000), L("", false));
  assert.deepEqual(R.liveLine({ count: 0 }, 1000 + 190, 1000), L("No file changes for 3 min", true));
  assert.equal(R.liveLine({ count: 1, bytes: 900, recent_bytes: 0, last_change: 50 }, 60, 0).text, "Files: 1 changed, 900 B");
});

test("the phone form is shorter, the full wording stays in `full`, and the desktop text does not change", () => {
  const live = { count: 2, bytes: 16.7 * KB, recent_bytes: 16.7 * KB, last_change: 2000 };
  const full = "Files: 2 changed, 16.7 KB (+16.7 KB in the last 5 min)";
  const p = R.liveLine(live, 2010, 1000, true);
  assert.equal(p.text, "Files: 2 · 16.7 KB · +16.7 KB / 5 min");
  assert.equal(p.full, full);
  assert.ok(p.text.length < full.length - 10);
  assert.equal(R.liveLine(live, 2010, 1000, false).text, full);
  assert.equal(R.liveLine({ ...live, recent_bytes: 0 }, 2010, 1000, true).text, "Files: 2 · 16.7 KB");
  const q = R.liveLine(live, 2000 + 6 * 60, 1000, true);
  assert.deepEqual([q.text, q.quiet], ["Files: 2 · 16.7 KB. No changes for 6 min", true]);
  assert.equal(q.full, "Files: 2 changed, 16.7 KB. No file changes for 6 min");
  assert.equal(R.liveLine({ count: 0 }, 1000 + 190, 1000, true).text, "No changes for 3 min");
  assert.equal(R.liveLine(null, 1100, 1000, true).text, "");
});

test("with no phone argument the screen width decides (matchMedia, 600 px)", () => {
  const live = { count: 2, bytes: 16.7 * KB, recent_bytes: 1 * KB, last_change: 2000 };
  const saved = global.window;
  try {
    global.window = { matchMedia: (q) => { assert.equal(q, "(max-width: 600px)"); return { matches: true }; } };
    assert.match(R.liveLine(live, 2010, 1000).text, /^Files: 2 · 16\.7 KB · \+1\.0 KB \/ 5 min$/);
    global.window = { matchMedia: () => ({ matches: false }) };
    assert.match(R.liveLine(live, 2010, 1000).text, /changed/);
  } finally { if (saved === undefined) delete global.window; else global.window = saved; }
});

function panel() {
  const p = fakeDoc.createElement("div");
  p.hidden = false;
  return p;
}
function texts(node) {
  const out = [];
  walk(node, (n) => { if (n.isText) out.push(n.textContent); });
  return out;
}

test("the list shows name, size, lines and growth, newest first, with a mark for a file that just changed", () => {
  const live = { count: 2, bytes: 30 * KB, grew_bytes: 25 * KB, recent_bytes: 25 * KB, last_change: 998, now: 1000, capped: false,
    items: [{ path: "src/old.py", size: 5 * KB, lines: 120, grew: 0, changed: 700 },
            { path: "src/executor.py", size: 25 * KB, lines: 1203, grew: 12 * KB + 307, changed: 998 }] };
  const p = panel();
  R.paintLive(p, live, 1000, 900);
  const rows = [];
  walk(p, (n) => { if (n.attrs && n.attrs["data-file"]) rows.push(n); });
  assert.deepEqual(rows.map((r) => r.attrs["data-file"]), ["src/executor.py", "src/old.py"]);
  const first = rows[0].textContent;
  assert.match(first, /src\/executor\.py/);
  assert.match(first, /25\.0 KB, 1,203 lines, \+12\.3 KB/);
  assert.match(first, /just changed/);
  assert.doesNotMatch(rows[1].textContent, /just changed/);
  assert.match(rows[1].textContent, /5\.0 KB, 120 lines/);
  assert.doesNotMatch(rows[1].textContent, /\+0/);
});

test("a repaint with nothing new on screen leaves the list alone; a change or an expired mark repaints it", () => {
  const live = { count: 1, bytes: 4 * KB, recent_bytes: 0, last_change: 1000, now: 1000, items: [{ path: "a.py", size: 4 * KB, lines: 10, grew: 4 * KB, changed: 1000 }] };
  const p = panel();
  R.paintLive(p, live, 1001, 900);
  const kids = p.children.slice();
  R.paintLive(p, live, 1002, 900);
  assert.deepEqual(p.children, kids, "same children: nothing was rebuilt");
  R.paintLive(p, live, 1012, 900);   // the "just changed" mark ran out
  assert.notEqual(p.children[1], kids[1]);
  assert.doesNotMatch(p.textContent, /just changed/);
  R.paintLive(p, { ...live, items: [{ ...live.items[0], size: 5 * KB, grew: 5 * KB }] }, 1012, 900);
  assert.match(p.textContent, /5\.0 KB/);
});

test("file names reach the page as text, never as markup", () => {
  const evil = '<img src=x onerror=alert(1)>.py';
  const p = panel();
  R.paintLive(p, { count: 1, bytes: 10, items: [{ path: evil, size: 10, lines: 1, grew: 10, changed: 5 }] }, 100, 0);
  let tags = 0;
  walk(p, (n) => { if (n.tagName === "img") tags++; });
  assert.equal(tags, 0);
  assert.ok(texts(p).concat(p.children.map((c) => c.textContent)).join("").includes(evil));
});

test("more files than the event carries, and the capped note", () => {
  const items = [{ path: "a", size: 1, lines: 1, grew: 1, changed: 1 }];
  const p = panel();
  R.paintLive(p, { count: 150, bytes: 150, items, capped: true }, 10, 0);
  assert.match(p.textContent, /and 149 more\./);
  const q = panel();
  R.paintLive(q, { count: 1, bytes: 1, items, capped: true }, 10, 0);
  assert.match(q.textContent, /Only the most recently changed files are followed\./);
  const e = panel();
  R.paintLive(e, { count: 0, bytes: 0, items: [] }, 10, 0);
  assert.match(e.textContent, /No file has been made or changed yet\./);
});
