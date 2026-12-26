"use strict";
/* Build 125: the page and the other machines. The approval card of remote_edit_file shows the old and the new text (part D); step lines,
   cards and Activity rows name the machine a call went to, always as text (part F).
   Run with: node --test tests/js/build125_machine.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fakeDoc, walk } = require("./fake_dom.js");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const A = require(path.join(STATIC, "activity.js"));
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8").replace(/\r\n/g, "\n");
function between(a, b) { const i = SRC.indexOf(a), j = SRC.indexOf(b, i); assert.ok(i >= 0 && j > i, a); return SRC.slice(i, j); }
const DOM = between("  function h(tag, props) {", "  function pick(o, keys) {") + between("  function clip(s, n)", "\n");

/* the page's own card builder, on a pretend document */
const buildCard = new Function("document", "window", "S", "SETTING_LABELS", "answer", "askConfirm", "renderDiff",
  DOM + between("  function buildConfirmCard(", "  function answerChoice(") + "; return buildConfirmCard;")(
  fakeDoc, { TrigamiActivity: A }, {}, {}, () => {}, () => {}, () => null);
function card(tool, args, more) {
  const c = Object.assign({ id: "c1", tool, args_text: typeof args === "string" ? args : JSON.stringify(args), reason: "sandbox as claude: change part of /work/a.py",
    rule: "remote.ask", machine: "sandbox as claude" }, more || {});
  const node = buildCard({ id: "c1", c, expiresAt: 0 }, true);
  const seen = [];
  walk(node, (n) => { if (n.tagName) seen.push([n.tagName, n.className || "", n.textContent]); });
  return { node, seen, boxes: seen.filter((x) => x[0] === "pre").map((x) => x[2]), text: node.textContent,
    title: seen.find((x) => x[0] === "h3")[2] };
}
const EDIT = { host: "sandbox", path: "/work/a.py", old_text: "a = 1\r\n<b>x</b>", new_text: "a = 2" };

test("the card of an edit on another machine shows the old and the new text, line by line", () => {
  const c = card("remote_edit_file", EDIT);
  assert.deepEqual(c.boxes, ["a = 1\n<b>x</b>", "a = 2"]);
  assert.match(c.text, /host: sandbox; path: \/work\/a\.py/);
  assert.match(c.text, /Old text.*New text/s);
  assert.doesNotMatch(c.text, /hidden characters/);   /* a Windows line ending is not one */
  assert.ok(!c.seen.some((x) => x[0] === "b"));
  assert.match(c.text, /If only spaces or indentation differ, the matching lines are changed and the new text is indented to fit\. With "replace all: true", every match is changed\./);
  assert.match(card("remote_edit_file", Object.assign({ replace_all: true }, EDIT)).text, /replace all: true; host: sandbox; path: \/work\/a\.py/);
  assert.doesNotMatch(card("remote_write_file", { host: "sandbox", path: "/work/a.py", content: "x" }).text, /indented to fit/);
});

test("nothing is hidden: odd characters are marked, a removal is said, long text is not cut", () => {
  const c = card("remote_edit_file", { host: "sandbox", path: "/work/a.py", old_text: "a", new_text: "b\u202Ec" });
  assert.deepEqual(c.boxes, ["a", "b[U+202E]c"]);
  assert.match(c.text, /This change contains hidden characters\./);
  const gone = card("remote_edit_file", { host: "sandbox", path: "/work/a.py", old_text: "a", new_text: "" });
  assert.deepEqual(gone.boxes, ["a"]);
  assert.match(gone.text, /Nothing: the old text is removed\./);
  const long = card("remote_edit_file", { host: "sandbox", path: "/work/a.py", old_text: "\u200b".repeat(9000), new_text: "\u200b".repeat(9000) + "END" });
  assert.ok(long.boxes[1].endsWith("END"));
});

test("arguments the card cannot read are shown as they came, and other tools keep their card", () => {
  assert.deepEqual(card("remote_edit_file", "{broken").boxes, ["{broken"]);
  assert.deepEqual(card("remote_edit_file", { host: "sandbox", path: "/work/a.py", old_text: 5, new_text: "x" }).boxes.length, 1);
  const w = { host: "sandbox", path: "/work/a.py", content: "x" };
  assert.deepEqual(card("remote_write_file", w).boxes, [JSON.stringify(w)]);
  assert.deepEqual(card("shell", { command: "dir", timeout: 5 }, { machine: "" }).boxes, ["dir"]);
  assert.deepEqual(A.commandOf('{"command":"dir","timeout":5}'), { command: "dir", rest: ["timeout: 5"], hidden: false });
  assert.equal(A.commandOf("[1]"), null);
});

test("an edit has the words of a write", () => {
  for (const t of ["TOOL_WORDS", "APPROVAL_WORDS"]) assert.deepEqual(A[t].remote_edit_file, A[t].remote_write_file);
  assert.equal(A.plainTool("remote_edit_file", true), A.plainTool("remote_write_file", true));
});

/* ---- part F: step lines and cards name the machine ---- */
const line = (name, args, output, status) => A.describe({ name, args, output, status: status || "ok" }).text;
const OTHER = "another computer";

test("a step line in the Simple view names the machine", () => {
  assert.equal(line("remote_run", { host: "sandbox", command: "python -m pytest -q tests/a.py tests/b.py" }, "Machine 'sandbox' ..."),
    "Ran a command on sandbox: python -m pytest -q tests/a.py");
  assert.equal(line("remote_read_file", { host: "sandbox", path: "C:\\app\\main.py" }, "x"), "Read main.py on sandbox");
  assert.equal(line("remote_write_file", { host: "sandbox", path: "/work/a.py", content: "x" }, "wrote 1 bytes to /work/a.py on sandbox"), "Wrote a.py on sandbox");
  assert.equal(line("remote_edit_file", { host: "sandbox", path: "/work/a.py" }, "Edited /work/a.py on sandbox: line 2 (+1 -3)\nMachine"), "Edited a.py on sandbox +1 -3");
  assert.equal(line("remote_list_dir", { host: "nas-2", path: "/work" }, "x"), "Listed a folder on nas-2");
  assert.equal(line("remote_search", { host: "nas-2", pattern: "x" }, "x"), "Searched files on nas-2");
  assert.equal(line("remote_job_start", { host: "nas-2", command: "make all" }, "x"), "Started a job on nas-2: make all");
  assert.equal(line("remote_job_check", { host: "nas-2", job: "j1" }, "x"), "Checked a job on nas-2");
  assert.equal(line("remote_job_stop", { host: "nas-2", job: "j1" }, "x"), "Stopped a job on nas-2");
  assert.equal(line("remote_run", { host: "sandbox", command: "dir" }, null, "running"), "Running a command on sandbox: dir");
  assert.equal(line("remote_edit_file", { host: "sandbox", path: "/work/a.py" }, "error: old_text was not found in /work/a.py on sandbox; nothing was changed."),
    "Could not edit a.py on sandbox: old_text was not found in /work/a.py on sandbox; nothing was changed.");
  assert.equal(line("remote_write_file", { host: "sandbox", path: "/etc/x" }, "DENIED: this machine is read only", "denied"),
    "Blocked: wanted to write x on sandbox (this machine is read only)");
});

test("the plain names, the Activity rows and the approval titles name it too", () => {
  const all = Object.keys(A.TOOL_WORDS).filter((t) => t.startsWith("remote_"));
  assert.equal(all.length, 9);
  for (const t of all) {
    assert.equal(A.plainTool(t), A.TOOL_WORDS[t]);   /* no call known: the words as they were */
    assert.ok(A.TOOL_WORDS[t].endsWith(" on " + OTHER), t);
    assert.equal(A.plainTool(t, false, { host: "sandbox" }), A.TOOL_WORDS[t].replace(OTHER, "sandbox"));
    assert.equal(A.approvalWords({ tool: t, args_text: '{"host": "sandbox"}' }).title, A.APPROVAL_WORDS[t][0].replace(OTHER, "sandbox"));
    assert.equal(A.approvalWords({ tool: t, args_text: "{" }).title, A.APPROVAL_WORDS[t][0]);
    assert.ok(line(t, { host: "sandbox" }, "x").includes(" on sandbox"), t);
    assert.ok(line(t, {}, "x").includes(" on " + OTHER), t);
  }
  assert.equal(A.plainTool("remote_run", true, { host: "sandbox" }), "Wanted to run a command on sandbox");
  assert.equal(A.plainRow({ tool: "remote_run", verdict: "allow", args: { host: "sandbox", command: "dir" } }).label, "Ran a command on sandbox");
  assert.equal(A.plainRow({ tool: "remote_edit_file", verdict: "confirm", confirmed: false, args: { host: "sandbox" } }).label, "Wanted to change a file on sandbox");
  assert.equal(A.plainRow({ tool: "remote_run", verdict: "deny", args: { host: "nas" }, reason: "unknown machine; use one of the names in the tool description" }).label,
    "Wanted to run a command on " + OTHER);
  assert.equal(card("remote_edit_file", EDIT).title, "Change a file on sandbox?");
});

test("a host that is missing, unknown, this computer or not a machine's name keeps the old words", () => {
  const odd = [undefined, null, 5, "", "localhost", "local", "127.0.0.1", "this computer", "Sandbox", "<img src=x onerror=alert(1)>", "a b", "$&", "x".repeat(41), "a\nb", "sandbox\n", ["sandbox"], { a: 1 }];
  for (const host of odd) {
    assert.equal(line("remote_run", { host, command: "dir" }, "x"), "Ran a command on " + OTHER + ": dir", String(host));
    assert.equal(A.plainTool("remote_run", false, { host }), "Ran a command on " + OTHER);
  }
  assert.equal(line("remote_run", { host: "nas", command: "dir" }, "DENIED: unknown machine; use one of the names in the tool description", "denied"),
    "Blocked: wanted to run a command on " + OTHER + ": dir (unknown machine; use one of the names in the tool description)");
  assert.equal(A.machineOf("not json"), "");
  assert.equal(A.machineOf({ host: "sandbox" }, "Machine 'sandbox' ...\nunknown machine; use one of"), "sandbox");   /* only our own first line counts */
});

test("a refusal is judged by the first line only, not by what a file says further down", () => {
  const args = { host: "sandbox", path: "/work/a.py", old_text: "a", new_text: "b" };
  const says = "\n   2| raise Error('path is outside the project')";
  assert.doesNotMatch(line("remote_edit_file", args, "error: old_text was not found in /work/a.py on sandbox; nothing was changed." + says, "error"), /outside the project/);
  assert.doesNotMatch(line("read_file", { path: "a.py" }, "error: a.py could not be read" + says, "error"), /outside the project/);
  assert.match(line("write_file", { path: "C:\\x\\a.py", content: "x" }, "DENIED: the path is outside the project\nmore", "denied"), /outside the project/);
});

test("steps on this computer read as before, whatever their arguments hold", () => {
  assert.equal(line("shell", { host: "sandbox", command: "dir" }, "x"), "Ran a command: dir");
  assert.equal(A.plainTool("shell", false, { host: "sandbox" }), "Ran a command");
  assert.equal(A.plainRow({ tool: "read_file", args: { host: "sandbox" } }).label, "Read a file");
  assert.equal(line("mcp__x__do_it", { host: "sandbox" }, "x"), "Used mcp  x  do it");
});

/* the page's own step row and card (toolEvent), on a pretend document */
function steps() {
  const act = fakeDoc.createElement("div"), lines = [];
  const S = { tools: {}, toolOrder: [], pendingDetails: [], fileDelta: {} };
  const f = new Function("document", "window", "S", "$", "SLOG", "uid", "currentGroup", "trimSimple", "pushStep", "stepUpdate", "followScroll", "safeImagePath", "pretty",
    DOM + between("  function pick(o, keys) {", "\n  }\n") + "\n  }\n" + between("  function summarizeCall(", "  function renderDiff(") + between("  function plainToolName(", "\n")
    + between("  function toolEvent(d) {", "    followScroll();\n  }\n") + "  }\n; return toolEvent;")(
    fakeDoc, { TrigamiActivity: A }, S, () => act, null, 0, () => ({}), () => {}, (r) => lines.push(r), () => {}, () => {}, () => false, (v) => JSON.stringify(v));
  return { f, lines };
}
test("the step row says it in words, the step card in front of the command", () => {
  const s = steps();
  s.f({ id: "1", name: "remote_run", status: "running", args: { host: "sandbox", command: "dir C:\\app" } });
  s.f({ id: "1", name: "remote_run", status: "ok", output: "Machine 'sandbox' ..." });
  s.f({ id: "2", name: "remote_edit_file", status: "ok", args: { host: "sandbox", path: "/work/a.py" }, output: "Edited /work/a.py on sandbox: line 2 (+1 -3)" });
  s.f({ id: "3", name: "remote_run", status: "ok", args: { host: "<b>x</b>", command: "dir" }, output: "x" });
  s.f({ id: "4", name: "shell", status: "ok", args: { command: "dir" }, output: "x" });
  assert.deepEqual(s.lines.map((r) => [r.nameEl.textContent, r.sum.textContent, r.csum.textContent]), [
    ["Ran a command on sandbox", "dir C:\\app", "sandbox: dir C:\\app"],
    ["Changed a file on sandbox", "/work/a.py +1 -3", "sandbox: /work/a.py +1 -3"],
    ["Ran a command on " + OTHER, "dir", "dir"],
    ["Ran a command", "dir", "dir"]]);
  s.lines.forEach((r) => walk(r.card, (n) => assert.notEqual(n.tagName, "b")));
});
