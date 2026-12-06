"use strict";
/* Build 69 (C2): steps and panels for the clean layout. The pure parts of app.js (step groups, panel memory, headings, the notes line)
   plus checks that index.html and app.css carry the pieces. node --test tests/js/build69_c2.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
const HTML = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
const CSS = fs.readFileSync(path.join(STATIC, "app.css"), "utf8");
const C2 = SRC.slice(SRC.indexOf("/* C2-PURE-BEGIN"), SRC.indexOf("/* C2-PURE-END */"));
const P = new Function(C2 + "; return { panelSections, panelStore, setSectionState, stepsLabel, stepGroup, projectNotesLine, localServerSteps };")();

function memory(initial) { const m = Object.assign({}, initial); return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); }, dump: () => m }; }
function fakeEl() { const a = {}; return { hidden: false, setAttribute: (k, v) => { a[k] = String(v); }, getAttribute: (k) => (k in a ? a[k] : null) }; }

test("steps: one plain line per group, with the failures counted", () => {
  assert.equal(P.stepsLabel([]), "No steps yet");
  assert.equal(P.stepsLabel([{ name: "shell", cls: "ok" }]), "Ran 1 command");
  assert.equal(P.stepsLabel([{ name: "shell", cls: "ok" }, { name: "run_command", cls: "bad" }]), "Ran 2 commands, 1 failed");
  assert.equal(P.stepsLabel([{ name: "read_file", cls: "ok" }, { name: "shell", cls: "ok" }, { name: "write_file", cls: "ok" }]), "Ran 3 steps");
  assert.equal(P.stepsLabel([{ name: "shell", cls: "run" }, { name: "shell", cls: "ok" }]), "Running 2 commands");
  assert.equal(P.stepsLabel(null), "No steps yet");
});
test("steps: a group starts collapsed, expands and collapses, and follows its steps", () => {
  const g = P.stepGroup();
  assert.equal(g.isOpen(), false);
  const a = g.add("shell", "run"), b = g.add("shell", "run");
  assert.equal(g.label(), "Running 2 commands");
  g.set(a, "ok"); g.set(b, "bad");
  assert.equal(g.label(), "Ran 2 commands, 1 failed");
  assert.equal(g.failed(), true);
  assert.equal(g.toggle(), true);
  assert.equal(g.isOpen(), true);
  assert.equal(g.toggle(), false);
  assert.equal(g.size(), 2);
  g.set(99, "ok");   /* an unknown step is ignored */
  assert.equal(g.size(), 2);
});
test("panels: the headings are Plan, Steps, Speed and context, Next run, Tools, Tuning, in that order", () => {
  assert.deepEqual(P.panelSections().map((s) => s.title), ["Plan", "Steps", "Speed and context", "Next run", "Tools", "Tuning"]);
  assert.deepEqual(P.panelSections().map((s) => s.id), ["plan", "steps", "speed", "next", "tools", "tuning"]);
  for (const s of P.panelSections()) {
    assert.ok(HTML.includes('data-sec="' + s.id + '"'), s.id);
    assert.ok(new RegExp('class="psec-btn"[^>]*>' + s.title + "</button>").test(HTML), s.title);
  }
});
test("panels: closed by default, one click opens, the choice is remembered; headings open as designed first", () => {
  const mem = memory();
  const st = P.panelStore(mem);
  assert.equal(st.isOpen("live"), false);
  assert.equal(st.setOpen("live", true), true);
  assert.equal(P.panelStore(mem).isOpen("live"), true);   /* a new page load reads it back */
  st.setOpen("live", false);
  assert.equal(P.panelStore(mem).isOpen("live"), false);
  assert.equal(st.secOpen("plan"), true);
  assert.equal(st.secOpen("steps"), true);
  assert.equal(st.secOpen("speed"), true);
  assert.equal(st.secOpen("next"), false);
  assert.equal(st.secOpen("tools"), false);
  assert.equal(st.secOpen("tuning"), false);
  assert.equal(st.secOpen("nonsense"), false);
  st.setSec("tools", true); st.setSec("plan", false);
  const again = P.panelStore(mem);
  assert.equal(again.secOpen("tools"), true);
  assert.equal(again.secOpen("plan"), false);
  assert.equal(again.isOpen("live"), false);   /* a heading never opens a panel */
});
test("panels: storage that is missing, broken or throws never breaks the page", () => {
  assert.equal(P.panelStore(null).isOpen("live"), false);
  assert.equal(P.panelStore(null).setOpen("live", true), false);
  assert.equal(P.panelStore(null).secOpen("plan"), true);
  assert.equal(P.panelStore(memory({ "trigami.panels": "{not json" })).isOpen("live"), false);
  assert.equal(P.panelStore(memory({ "trigami.panels": "null" })).secOpen("steps"), true);
  const bad = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } };
  assert.equal(P.panelStore(bad).isOpen("live"), false);
  assert.equal(P.panelStore(bad).setSec("plan", false), false);
});
test("panels: a heading collapses and expands its body", () => {
  const btn = fakeEl(), body = fakeEl();
  assert.equal(P.setSectionState(btn, body, true), true);
  assert.equal(btn.getAttribute("aria-expanded"), "true");
  assert.equal(body.hidden, false);
  assert.equal(P.setSectionState(btn, body, false), false);
  assert.equal(btn.getAttribute("aria-expanded"), "false");
  assert.equal(body.hidden, true);
});
test("the run card says which instruction files were read, in one plain line", () => {
  assert.equal(P.projectNotesLine({}), "");
  assert.equal(P.projectNotesLine({ project_notes: [] }), "");
  assert.equal(P.projectNotesLine({ project_notes: "CLAUDE.md" }), "");
  assert.equal(P.projectNotesLine({ project_notes: ["CLAUDE.md"] }), "Read your project notes: CLAUDE.md.");
  assert.equal(P.projectNotesLine({ project_notes: ["AGENTS.md", "CLAUDE.md"] }), "Read your project notes: AGENTS.md and CLAUDE.md.");
  assert.equal(P.projectNotesLine({ project_notes: ["a", "b", "c", "d", "e"] }), "Read your project notes: a, b, c and 2 more.");
  assert.equal(P.projectNotesLine({ project_notes: [5, "", null, "x.md"] }), "Read your project notes: x.md.");
  assert.ok(SRC.includes("projectNotesLine(c)"), "addRunCard uses it");
});
test("add a local server: three numbered plain steps", () => {
  const s = P.localServerSteps({ label: "LM Studio (local server)", note: "Start the server in LM Studio (Developer tab).", entry: { base_url: "http://127.0.0.1:1234/v1" } });
  assert.equal(s.length, 3);
  s.forEach((line, i) => assert.ok(line.startsWith(i + 1 + ". "), line));
  assert.ok(s[1].includes("http://127.0.0.1:1234/v1"));
  assert.equal(P.localServerSteps(null).length, 3);
  assert.ok(SRC.includes('"Add a local server"'));
  assert.ok(SRC.includes("r.local_servers"));
});
test("layout: the panel and the steps are Clean only; Classic keeps its live pane", () => {
  for (const id of ["panel-btn", "panel-close", "live", "live-scroll", "activity", "activity-simple", "plan-adv", "live-meters", "tools-fold", "details-fold", "tools-body", "details-body", "next-run-line", "adv-toggle", "chat-seg"]) assert.ok(HTML.includes('id="' + id + '"'), id);
  const block = CSS.slice(CSS.indexOf("Build 69 (C2): steps and panels"), CSS.indexOf("Build 69 (C4)"));
  const lines = block.split("\n").map((l) => l.trim()).filter((l) => /\{.*\}/.test(l) && !/^@media|^\}/.test(l));
  for (const l of lines) {
    if (/^body\[data-layout="clean"\]/.test(l)) continue;
    assert.match(l, /^(\.psec, \.psec-body \{ display: contents; \}|body:not\(\[data-layout="clean"\]\) \.psec-body|\.psec-h, \.panel-bar)/, "unscoped C2 rule: " + l);
  }
  assert.match(block, /body\[data-layout="clean"\]\[data-panel="open"\] aside\.live/);
  assert.ok(!/body\[data-layout="clean"\] aside\.live \{ display: (flex|block)/.test(block), "closed by default");
  assert.match(block, /@media \(max-width: 720px\)[\s\S]*position: fixed; inset: 0/);   /* a sheet on a phone */
  assert.ok(SRC.includes("setPanel(!isPhoneWidth() && panelSt.isOpen"), "state is read on load, a phone never opens a sheet by itself");
});

/* ---- build 69 (C4) ---- */
test("C4: panel rules are scoped to the panel element, the speed gauge span is not matched", () => {
  const bad = CSS.split("\n").filter((l) => /^\s*(@media[^{]*\{\s*)?body\[data-layout="clean"\](\[data-panel="open"\])? \.live \{/.test(l));
  assert.deepEqual(bad, []);
  assert.ok(/\[data-panel="open"\] aside\.live \{ position: fixed/.test(CSS));
});
test("C4: the plan folds to one line on a phone and the panel has one name", () => {
  assert.ok(SRC.includes("\"Plan: \"") && SRC.includes("plan-fold"));
  assert.ok(/@media \(min-width: 721px\) \{ \.plan-fold-line \{ display: none; \} \}/.test(CSS));
  assert.ok(!/Live work/.test(HTML));
  assert.ok(SRC.includes("[\"live\", \"Steps and details\", true]"));
  assert.ok(SRC.includes("function setTaskPlaceholder"));
  assert.ok(!/\bcancelled\b/.test(SRC));
});
