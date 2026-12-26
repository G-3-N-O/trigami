"use strict";
/* Build 125, part B: "Works on" on the project page, and how the page words a tool of this computer that was refused because the project is on
   another machine. Run with: node --test tests/js/build125_works_on.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fakeDoc, walk } = require("./fake_dom.js");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const A = require(path.join(STATIC, "activity.js"));
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8").replace(/\r\n/g, "\n");
const CSS = fs.readFileSync(path.join(STATIC, "app.css"), "utf8").replace(/\r\n/g, "\n");
function between(a, b) { const i = SRC.indexOf(a), j = SRC.indexOf(b, i); assert.ok(i >= 0 && j > i, a); return SRC.slice(i, j); }
const DOM = between("  function h(tag, props) {", "  function pick(o, keys) {");

function panel(project, answer) {
  const sent = [], said = [], seen = { redrawn: 0 };
  const api = (method, url, body) => { sent.push([method, url, body]); return answer ? Promise.reject(new Error(answer)) : Promise.resolve({ ok: true }); };
  const make = new Function("document", "api", "toast", DOM + between("  function worksOnPanel(", "  function parentOf(") + "; return worksOnPanel;")(fakeDoc, api, (t) => said.push(t));
  const node = make(Object.assign({ id: "p1", machine: "", machine_folder: "", machines: [] }, project), () => { seen.redrawn += 1; });
  const all = [];
  walk(node, (n) => all.push(n));
  const by = (id) => all.find((n) => n.id === id);
  const sel = by("proj-machine"), dir = by("proj-machine-folder"), save = all.find((n) => n.tagName === "button");
  return { node, all, sel, dir, save, sent, said, seen, err: all.find((n) => n.attrs && n.attrs.role === "alert"),
    dirField: all.find((n) => (n.children || []).includes(dir)), options: sel.children.map((o) => [o.value, o.textContent]),
    choose(v) { sel.value = v; sel.fire("change"); }, type(v) { dir.value = v; dir.fire("input"); } };
}
const ON = [{ name: "sandbox", on: true }, { name: "nas", on: true }];
const settle = () => new Promise((r) => setTimeout(r, 0));

test("this computer is the default, and the folder box shows only for a machine", () => {
  const p = panel({ machines: ON });
  assert.deepEqual(p.options, [["", "This computer"], ["sandbox", "sandbox"], ["nas", "nas"]]);
  assert.deepEqual([p.sel.value, p.dirField.hidden, p.save.disabled], ["", true, true]);
  p.choose("sandbox");
  assert.deepEqual([p.dirField.hidden, p.save.disabled], [false, true]);   /* a machine needs a folder */
  p.type("  ");
  assert.equal(p.save.disabled, true);
  p.type("C:\\Apps\\EyeSpy");
  assert.equal(p.save.disabled, false);
  p.choose("");
  assert.deepEqual([p.dirField.hidden, p.save.disabled], [true, true]);
});

test("saving sends the two fields and nothing else, like the instructions are saved", async () => {
  const p = panel({ machines: ON });
  p.choose("sandbox"); p.type(" C:\\Apps\\EyeSpy ");
  p.save.fire("click"); await settle();
  assert.deepEqual(p.sent, [["PUT", "/api/projects/p1", { machine: "sandbox", machine_folder: "C:\\Apps\\EyeSpy" }]]);
  assert.deepEqual(p.said, ["Saved. It applies to the next task."]);
  assert.equal(p.seen.redrawn, 1);
  const back = panel({ machine: "sandbox", machine_folder: "/w", machines: ON });
  back.choose(""); back.save.fire("click"); await settle();
  assert.deepEqual(back.sent[0][2], { machine: "", machine_folder: "" });
});

test("a saved machine that is off still shows, marked as off", () => {
  const p = panel({ machine: "sandbox", machine_folder: "/work/app", machines: [{ name: "nas", on: true }, { name: "sandbox", on: false }] });
  assert.deepEqual(p.options, [["", "This computer"], ["nas", "nas"], ["sandbox", "sandbox (off)"]]);
  assert.deepEqual([p.sel.value, p.dir.value, p.dirField.hidden, p.save.disabled], ["sandbox", "/work/app", false, true]);
});

test("the server's answer stays in the panel, read out, and the choice is kept so it can be mended", async () => {
  const no = "Not saved: that machine is switched off. Turn it on under Network machines.";
  const p = panel({ machines: ON }, no);
  p.choose("nas"); p.type("/srv");
  p.save.fire("click"); await settle();
  assert.equal(p.err.textContent, no);
  assert.deepEqual([p.sel.value, p.dir.value, p.save.disabled, p.seen.redrawn], ["nas", "/srv", false, 0]);
});

test("every control has a name, one line of help, and names are only ever text", () => {
  const p = panel({ machine: "<b>x</b>", machine_folder: "<i>", machines: [{ name: "<b>x</b>", on: false }] });
  assert.equal(p.sel.attrs["aria-label"], "Works on");
  const hint = p.all.filter((n) => n.className === "hint");
  assert.equal(hint.length, 1);
  assert.equal(p.sel.attrs["aria-describedby"], hint[0].id);
  assert.ok(hint[0].textContent.length < 130);
  assert.equal(p.all.find((n) => n.tagName === "label").htmlFor, "proj-machine-folder");
  assert.ok(!p.all.some((n) => n.tagName === "b" || n.tagName === "i"));
  assert.equal(p.node.attrs["data-setting"], "projects.machine");
  assert.match(SRC, /"projects", "projects\.machine"/);   /* the settings search finds it */
});

test("at phone width both boxes fill the row, the button wraps, and a tap target is 44 pixels", () => {
  const p = panel({ machines: ON });
  assert.ok([p.sel, p.dir].every((c) => p.all.find((n) => (n.children || []).includes(c)).className === "field"));   /* the page's own field box, no fixed width */
  assert.ok(!p.all.some((n) => n.attrs && n.attrs.style));
  assert.match(CSS, /\.field select \{ width: 100%; \}/);
  assert.match(CSS, /\.field \{ min-width: 0; \}/);
  assert.match(CSS, /input\[type="text"\][^{]*select, textarea \{\n\s*width: 100%; min-height: var\(--ctl-h\)/);
  assert.match(CSS, /@media \(max-width: 720px\) \{ :root \{ --ctl-h: 44px/);
  assert.match(CSS, /\.row \{ display: flex;[^}]*flex-wrap: wrap/);
  assert.match(CSS, /\[hidden\] \{ display: none !important; \}/);   /* the folder box really goes away */
});

test("a refused tool of this computer never reads as done", () => {
  const out = "Not run: this project works on sandbox, use remote_run.";
  const r = A.describe({ name: "shell", args: { command: "dir" }, status: "held", output: out });
  assert.equal(r.tone, "warn");
  assert.match(r.text, /^Not run: wanted to .*\(this project works on sandbox, use remote_run\)$/);
  assert.equal(A.notHere("held", out), true);
  assert.equal(A.notHere("ok", out), false);                       /* a program that prints the same words */
  assert.equal(A.notHere("held", "something else"), false);
  assert.match(SRC, /rec\.cls = window\.TrigamiActivity && window\.TrigamiActivity\.notHere/);
});
