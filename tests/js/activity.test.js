"use strict";
/* Live work helpers (trigami/ui/static/activity.js): envelope hiding, the Simple templates, the plan checklist,
   the remembered choices. Run by tests/test_live_work.py, or: node --test tests/js/activity.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const A = require(path.join(STATIC, "activity.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

/* ---------- envelope hiding ---------- */
test("envelope: a reply that is only a tool envelope shows nothing", () => {
  const r = A.hideEnvelopes('{"tool":"shell","args":{"command":"python -m pytest -q"}}');
  assert.equal(r.text, "");
  assert.equal(r.hidden, true);
});

test("envelope: whitespace, pretty printing and a tool_calls envelope are caught too", () => {
  assert.equal(A.hideEnvelopes('\n  {\n "tool": "read_file",\n "args": {"path": "a.py"}\n}\n').text, "");
  assert.equal(A.hideEnvelopes('{"tool_calls":[{"name":"shell","arguments":{"command":"dir"}}]}').text, "");
});

test("envelope: braces and quotes inside the command do not end it early", () => {
  const env = '{"tool":"shell","args":{"command":"echo \\"}}\\" && echo {x}"}}';
  assert.equal(A.hideEnvelopes(env).text, "");
  assert.equal(A.hideEnvelopes("Running it now.\n" + env).text, "Running it now.");
});

test("envelope: a half-streamed envelope stays hidden while it arrives", () => {
  for (const part of ['{', '{"to', '{"tool"', '{"tool":"she', '{"tool":"shell","args":{"command":"pip inst']) {
    assert.equal(A.hideEnvelopes(part).text, "", part);
  }
});

test("envelope: only the tail of one (the end of a JSON string) is hidden", () => {
  const tail = '..._app.py 2>&1 | Select-Object -Last 12 }"}}';
  const r = A.hideEnvelopes(tail);
  assert.equal(r.text, "");
  assert.equal(r.hidden, true);
  assert.equal(A.hideEnvelopes('2>&1 | Select-Object -Last 12"}}').text, "");
});

test("envelope: real prose before or after an envelope is kept", () => {
  const r = A.hideEnvelopes('I will run the tests first.\n\n{"tool":"shell","args":{"command":"pytest"}}\n\nThen I will fix what fails.');
  assert.match(r.text, /^I will run the tests first\./);
  assert.match(r.text, /Then I will fix what fails\.$/);
  assert.doesNotMatch(r.text, /"tool"/);
  assert.equal(r.hidden, true);
});

test("envelope: a fenced envelope leaves no empty code fence behind", () => {
  const r = A.hideEnvelopes('Checking.\n```json\n{"tool":"read_file","args":{"path":"x"}}\n```');
  assert.equal(r.text, "Checking.");
});

test("envelope: ordinary replies, JSON examples and code are untouched", () => {
  for (const t of ["All 13 tests pass.", 'Use {"name": "x", "value": 1} as the payload.', "const a = {b: {c: 1}};\nfoo();",
    "The set {1, 2} has two elements.", 'He said "ok" and left.}', "Done."]) {
    const r = A.hideEnvelopes(t);
    assert.equal(r.text, t);
    assert.equal(r.hidden, false);
  }
  assert.equal(A.hideEnvelopes(null).text, "");
});

test("the context warning is recognized, other warnings are not", () => {
  assert.equal(A.isBudgetWarning("history is within 10% of the model's input budget; older turns will be summarized soon"), true);
  assert.equal(A.isBudgetWarning("The model server is slow"), false);
});

/* ---------- Simple templates, one per tool ---------- */
const line = (name, args, output, status) => A.describe({ name, args, output, status: status || "ok" }).text;

test("simple: write_file", () => {
  assert.equal(line("write_file", { path: "src/app.py", content: "x".repeat(15 * 1024) }, "wrote 15360 bytes to src/app.py"), "Wrote app.py (15 KB)");
  assert.equal(line("write_file", { path: "a.txt", content: "hello" }, ""), "Wrote a.txt (5 bytes)");
  assert.equal(line("write_file", { path: "log.txt", content: "more", append: true }, "wrote 4 bytes to log.txt"), "Added to log.txt");
});

test("simple: read_file", () => {
  assert.equal(line("read_file", { path: "docs/README.md" }, "# Title"), "Read README.md");
});

test("simple: test runner, passed and failed", () => {
  assert.equal(line("shell", { command: "python -m pytest -q" }, "exit code 0\n13 passed in 2.1s"), "Ran the tests: 13 passed");
  assert.equal(line("shell", { command: "python -m pytest" }, "exit code 1\n2 failed, 11 passed in 3s"), "Ran the tests: 2 failed");
  assert.equal(line("shell", { command: "python -m pytest -q" }, "exit code 1\nE  AssertionError: POST /orders gave 400 failed validation\n1 failed, 14 passed in 3s"), "Ran the tests: 1 failed");
  assert.equal(line("shell", { command: "python -m unittest discover" }, "exit code 0\nRan 13 tests in 0.5s\n\nOK"), "Ran the tests: 13 passed");
  assert.equal(line("shell", { command: "npm test" }, "exit code 0\n"), "Ran the tests");
});

test("simple: build tools", () => {
  assert.equal(line("shell", { command: "pyinstaller --onefile app.py" }, "exit code 0\nBuilding EXE ... dist/app.exe 36.2 MB"), "Built the exe (36 MB)");
  assert.equal(line("shell", { command: "pyinstaller app.spec" }, "exit code 0\ndone"), "Built the exe");
  assert.equal(line("shell", { command: "dotnet build -c Release" }, "exit code 0\nBuild succeeded."), "Built the project");
  assert.equal(line("shell", { command: "npm run build" }, "exit code 0\n"), "Built the project");
});

test("simple: pip install", () => {
  assert.equal(line("shell", { command: "pip install pypdfium2 Pillow" }, "exit code 0\n"), "Installed pypdfium2, Pillow");
  assert.equal(line("shell", { command: "python -m pip install --upgrade requests==2.31 && echo ok" }, "exit code 0"), "Installed requests");
  assert.equal(line("shell", { command: "pip install -r requirements.txt" }, "exit code 0"), "Installed the project's requirements");
});

test("simple: web tools", () => {
  assert.equal(line("web_search", { query: "pypdfium2 render page to png" }, "1. ..."), "Searched the web: pypdfium2 render page to png - 1 result");
  assert.equal(line("fetch_url", { url: "https://www.example.com/docs/x" }, "<html><title>Example Docs</title>"), "Read a web page: Example Docs");
  assert.equal(line("fetch_url", { url: "https://www.example.com/docs/x" }, "plain text"), "Read a web page: example.com");
  assert.equal(line("view_page", { url: "http://localhost:8000", width: 1280 }, "ok"), "Looked at the page (1280 wide)");
  assert.equal(line("view_page", { url: "http://localhost:8000" }, "ok"), "Looked at the page");
  assert.equal(line("view_document", { path: "docs\\report.docx", pages: "1-3" }, "ok"), "Looked at the pages of report.docx");
  assert.equal(line("view_document", { path: "out/plan.pdf" }, "ok"), "Looked at the pages of plan.pdf");
});

test("simple: browse", () => {
  assert.equal(line("browse", { action: "open", url: "https://www.python.org/downloads" }, ""), "Opened python.org");
  assert.equal(line("browse", { action: "search", engine: "bing", query: "python 3.13 release date" }, ""), "Searched Bing for python 3.13 release date");
  assert.equal(line("browse", { action: "read", url: "https://python.org/x" }, "Title: Download Python"), "Read Download Python");
});

test("simple: browse at the Full level never shows what was typed", () => {
  assert.equal(line("browse", { action: "click", control: 3 }, ""), "Clicked on a page");
  assert.equal(line("browse", { action: "fill", field: 2, text: "hunter2 secret" }, ""), "Filled in a form field");
  assert.equal(line("browse", { action: "submit", field: 2 }, ""), "Sent a form");
  assert.equal(line("browse", { action: "download", url: "https://files.example.com/a.zip" }, ""), "Downloaded a file from files.example.com");
});

test("simple: an unknown shell command shows its first words", () => {
  assert.equal(line("shell", { command: "git status --short --branch -uno extra words here" }, "exit code 0"), "Ran a command: git status --short --branch -uno");
});

test("simple: refusals and errors are in plain words", () => {
  assert.equal(line("write_file", { path: "C:/Windows/x.txt" }, "error: path is outside the project folder", "denied"), "Blocked: wanted to write outside the project");
  assert.equal(line("shell", { command: "rm -rf /" }, "denied", "denied"), "Blocked: wanted to run a command: rm -rf /");
  assert.equal(line("write_file", { path: "app.py" }, "", "waiting_approval"), "Needs your approval: write app.py");
  assert.equal(line("read_file", { path: "nope.txt" }, "error: file not found"), "Could not read nope.txt: file not found");
  assert.equal(A.describe({ name: "read_file", args: { path: "a" }, output: "error: x" }).tone, "bad");
  assert.equal(A.describe({ name: "write_file", args: { path: "a" }, output: "ok" }).tone, "ok");
  assert.equal(A.describe({ name: "write_file", args: { path: "a" }, status: "running" }).text, "Writing a");
});

test("simple: file sizes read like a person would say them", () => {
  assert.equal(A.formatSize(1), "1 byte");
  assert.equal(A.formatSize(900), "900 bytes");
  assert.equal(A.formatSize(15360), "15 KB");
  assert.equal(A.formatSize(36 * 1024 * 1024), "36 MB");
  assert.equal(A.formatSize(2.5 * 1024 * 1024), "2.5 MB");
});

/* ---------- Simple log grouping ---------- */
test("simple log: lines group under the plan step and repaint on update", () => {
  const host = fakeDoc.createElement("div");
  const log = A.createSimpleLog(host, fakeDoc);
  const a = log.addLine("0:Write the code", "Write the code", { name: "write_file", args: { path: "a.py", content: "x" }, status: "running" });
  log.addLine("0:Write the code", "Write the code", { name: "read_file", args: { path: "b.py" }, status: "ok" });
  log.addLine("1:Run the tests", "Run the tests", { name: "shell", args: { command: "pytest" }, output: "3 passed", status: "ok" });
  assert.equal(host.children.length, 2);
  assert.equal(host.children[0].children[0].textContent, "Write the code");
  assert.equal(host.children[0].children.length, 3);          // heading plus two lines
  assert.match(a.textContent, /Writing a\.py/);
  log.update(a, { name: "write_file", args: { path: "a.py", content: "x" }, output: "wrote 1 bytes to a.py", status: "ok" });
  assert.match(a.textContent, /Wrote a\.py \(1 byte\)/);
  assert.equal(a.className, "sline ok");
  log.addNote("Summarized older steps to make room");
  log.addLine("1:Run the tests", "Run the tests", { name: "read_file", args: { path: "c" }, status: "ok" });
  assert.equal(host.children.length, 4);                      // the note closes the group, so a new heading follows
});

/* ---------- folded constrain and gate lines ---------- */
test("fold: constrain and gate become one short detail line each", () => {
  assert.equal(A.foldDetail("constrain", { step: 3 }), "Held to the tool format (step 3)");
  assert.match(A.foldDetail("gate", { decision: "review_ok", step: "Write the code" }), /^Gate: decision review_ok, step Write the code$/);
  assert.equal(A.foldDetail("other", {}), "");
});

/* ---------- the plan checklist (fixed top) ---------- */
function planOf(texts, doneCount) {
  return { steps: texts.map((t, i) => ({ text: t, done: i < doneCount })), done: doneCount, total: texts.length };
}
function find(node, pred) { const out = []; walk(node, (n) => { if (pred(n)) out.push(n); }); return out; }

test("checklist: one line per step, the current step highlighted", () => {
  const host = fakeDoc.createElement("div");
  A.renderChecklist(host, planOf(["Write", "Test", "Package"], 1), fakeDoc, {});
  const lis = find(host, (n) => n.tagName === "li");
  assert.equal(lis.length, 3);
  assert.equal(lis[0].className, "done");
  assert.match(lis[1].className, /current/);
  assert.equal(lis[1].getAttribute("aria-current"), "step");
  assert.equal(lis[2].className, "");
  assert.equal(find(host, (n) => n.className === "plan-count")[0].textContent, "1/3");
  assert.equal(find(host, (n) => n.tagName === "button").length, 0);   // short plans have no fold control
});

test("checklist (build 88): the step the work is on is highlighted, the boxes stay as set", () => {
  const host = fakeDoc.createElement("div");
  const plan = planOf(["Write", "Test", "Package", "Ship"], 1);
  plan.active = 2;   // the work is on step 3 while step 2 is still open
  A.renderChecklist(host, plan, fakeDoc, {});
  const lis = find(host, (n) => n.tagName === "li");
  assert.equal(lis[0].className, "done");
  assert.equal(lis[1].className, "");   // open, not current, not ticked
  assert.match(lis[2].className, /current/);
  assert.equal(lis[2].getAttribute("aria-current"), "step");
  assert.equal(lis[1].getAttribute("aria-current"), null);
  assert.equal(find(host, (n) => n.className === "plan-count")[0].textContent, "1/4");
  plan.active = 0;   // an active step that is already done is ignored
  const host2 = fakeDoc.createElement("div");
  A.renderChecklist(host2, plan, fakeDoc, {});
  assert.match(find(host2, (n) => n.tagName === "li")[1].className, /current/);
});

test("checklist: a long plan folds to the current step and opens with the toggle", () => {
  const texts = ["a", "b", "c", "d", "e", "f", "g", "h"];
  const host = fakeDoc.createElement("div");
  const state = { open: false, rerender: null };
  state.rerender = () => A.renderChecklist(host, planOf(texts, 3), fakeDoc, state);
  state.rerender();
  assert.deepEqual(find(host, (n) => n.tagName === "li").map((n) => n.textContent), ["d"]);
  const btn = find(host, (n) => n.tagName === "button")[0];
  assert.equal(btn.getAttribute("aria-expanded"), "false");
  btn.fire("click");
  assert.equal(find(host, (n) => n.tagName === "li").length, 8);
  assert.equal(find(host, (n) => n.tagName === "button")[0].getAttribute("aria-expanded"), "true");
  assert.equal(A.renderChecklist(fakeDoc.createElement("div"), null, fakeDoc).children.length, 0);
});

/* ---------- remembered choices ---------- */
function memStore() { const m = {}; return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); }, m }; }

test("prefs: Simple is the default and follow is on by default", () => {
  const p = A.createPrefs(memStore());
  assert.equal(p.mode(), "simple");
  assert.equal(p.follow(), true);
});

test("prefs: the choices are remembered per viewer", () => {
  const store = memStore();
  const p = A.createPrefs(store);
  p.setMode("detailed"); p.setFollow(false);
  const again = A.createPrefs(store);
  assert.equal(again.mode(), "detailed");
  assert.equal(again.follow(), false);
  assert.equal(store.m[A.KEY_FOLLOW], "0");
  again.setMode("simple"); again.setFollow(true);
  assert.equal(A.createPrefs(store).mode(), "simple");
  assert.equal(A.createPrefs(store).follow(), true);
});

test("prefs: storage that throws or is missing never breaks the page", () => {
  const boom = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } };
  for (const st of [boom, null, undefined]) {
    const p = A.createPrefs(st);
    assert.doesNotThrow(() => { p.setMode("detailed"); p.setFollow(false); });
    assert.equal(p.mode(), "simple");
    assert.equal(p.follow(), true);
  }
});

test("module has no HTML sinks", () => {
  const src = fs.readFileSync(path.join(STATIC, "activity.js"), "utf8");
  assert.doesNotMatch(src, /innerHTML|insertAdjacentHTML|document\.write/);
});

test("a shell step with a non-zero exit code reads as failed", () => {
  const r = A.describe({ name: "shell", args: { command: "dir nowhere" }, output: "exit code 1\nnot found", status: "ok" });
  assert.equal(r.tone, "bad");
  assert.match(r.text, /^Failed: /);
  assert.equal(A.describe({ name: "shell", args: { command: "dir" }, output: "exit code 0\nok", status: "ok" }).tone, "ok");
});

test("a test run with failures is a bad step; one that passed is not", () => {
  const bad = A.describe({ name: "shell", args: { command: "pytest -q" }, output: "exit code 1\n3 failed, 9 passed", status: "ok" });
  assert.equal(bad.text, "Ran the tests: 3 failed");
  assert.equal(bad.tone, "bad");
  assert.equal(A.describe({ name: "shell", args: { command: "pytest -q" }, output: "exit code 0\n12 passed", status: "ok" }).tone, "ok");
});

test("an event that carries the backend envelope field is trusted, not guessed", () => {
  const prose = 'Here is the format: {"tool": "x", "args": {}} as an example.';
  assert.equal(A.hideEnvelopes(prose).hidden, true);                       // no field: the heuristic hides it
  assert.equal(A.hideEnvelopes(prose, "").text, prose);                    // backend says it is prose
  assert.equal(A.hideEnvelopes(prose, "final").hidden, false);
  assert.deepEqual(A.hideEnvelopes('{"tool":"shell"', true), { text: "", hidden: true });
  assert.equal(A.hideEnvelopes("Running it.", "call").hidden, true);
});
