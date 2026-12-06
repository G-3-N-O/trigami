"use strict";
/* Pausing the settings Braveheart overrides (trigami/ui/static/pause.js).
   Run by tests/test_meters.py, or: node --test tests/js/pause.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const P = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "pause.js"));
const { fakeDoc } = require("./fake_dom.js");

function el(tag, props) { const n = fakeDoc.createElement(tag); Object.assign(n, props || {}); return n; }
function row() {
  // a settings row: a wrapper holding a select and a checkbox, as switchRow/selectField build them
  const sel = el("select", { value: "allow-all" });
  const cb = el("input", { checked: true });
  const wrap = el("div", { className: "field" });
  wrap.appendChild(sel); wrap.appendChild(cb);
  return { wrap, sel, cb };
}

test("pausing disables every control under the node, dims it, and keeps the values", () => {
  const a = row(), b = row();
  P.pause([a.wrap, b.wrap]);
  [a, b].forEach((r) => {
    assert.equal(r.sel.disabled, true);
    assert.equal(r.cb.disabled, true);
    assert.equal(r.sel.value, "allow-all");
    assert.equal(r.cb.checked, true);
    assert.match(r.wrap.className, /\bpaused\b/);
    assert.equal(r.wrap.getAttribute("aria-disabled"), "true");
  });
});

test("a control that is itself the node (a button) is disabled too", () => {
  const btn = el("button");
  P.pause([btn]);
  assert.equal(btn.disabled, true);
});

test("Braveheart on, then off: the saved values come back unchanged and the controls work again", () => {
  const a = row();
  a.sel.value = "ask"; a.cb.checked = false;       // the saved (underlying) values
  P.pause([a.wrap]);
  P.resume([a.wrap]);
  assert.equal(a.sel.value, "ask");
  assert.equal(a.cb.checked, false);
  assert.equal(a.sel.disabled, false);
  assert.equal(a.cb.disabled, false);
  assert.doesNotMatch(a.wrap.className, /paused/);
  assert.equal(a.wrap.getAttribute("aria-disabled"), null);
});

test("resume leaves a control that was disabled for another reason disabled", () => {
  const a = row();
  a.cb.disabled = true;
  P.pause([a.wrap]);
  P.resume([a.wrap]);
  assert.equal(a.cb.disabled, true);
  assert.equal(a.sel.disabled, false);
});

test("controls outside the paused nodes stay active (models, spending cap, worker approval)", () => {
  const paused = row(), other = row();
  P.pause([paused.wrap]);
  assert.equal(other.sel.disabled, undefined);
  assert.doesNotMatch(other.wrap.className, /paused/);
});

test("the notice line says exactly what Braveheart does", () => {
  const n = P.notice(fakeDoc);
  assert.equal(n.textContent, "Braveheart is on: these settings are paused until you turn it off.");
  assert.equal(n.getAttribute("role"), "status");
});

test("a save reads the controls: a paused control still reports its saved value, never an overlay", () => {
  // The Safety screen fills controls from the settings under the overlay and a save copies control values.
  const saved = { shell: "allowlist", sandbox: "on" };
  const shell = el("select", { value: saved.shell }), sandbox = el("select", { value: saved.sandbox });
  const wrap = el("div"); wrap.appendChild(shell); wrap.appendChild(sandbox);
  P.pause([wrap]);
  const next = { shell: shell.value, sandbox: sandbox.value };
  assert.deepEqual(next, saved);
});

test("the Web card: Braveheart pauses the browsing level, not the page cap or the search engine (build 36)", () => {
  // the Safety tab's Web card holds the reading and sending controls and a Web browsing sub-block; Braveheart sets
  // Full, so only the level control is handed to pause() (the cap and the engine are not overlaid by it)
  const card = el("section", { className: "panel" });
  const level = row(), engine = row(), cap = el("input", { type: "number", value: "30" });
  const sub = el("div", { className: "subpanel" });
  sub.appendChild(level.wrap); sub.appendChild(engine.wrap); sub.appendChild(cap);
  card.appendChild(sub);
  level.sel.value = "look";            // the saved level, read from the settings under the overlay
  P.pause([level.wrap]);
  assert.equal(level.sel.disabled, true);
  assert.equal(level.sel.value, "look");
  assert.equal(engine.sel.disabled, undefined);
  assert.equal(cap.disabled, undefined);
  P.resume([level.wrap]);
  assert.equal(level.sel.disabled, false);
  assert.equal(level.sel.value, "look");
});

test("pausing a whole sub-block (the auto-allow switches) disables every switch inside it", () => {
  const block = el("div", { className: "subpanel" });
  const rows = [row(), row(), row()];
  rows.forEach((r) => block.appendChild(r.wrap));
  P.pause([block]);
  rows.forEach((r) => { assert.equal(r.cb.disabled, true); assert.equal(r.cb.checked, true); });
  P.resume([block]);
  rows.forEach((r) => assert.equal(r.cb.disabled, false));
});

test("the Braveheart strip and pill are present while it is on and gone when it turns off (build 36)", () => {
  const parts = { strip: el("div"), pill: el("button"), panel: el("div") };
  const lines = ["!!! BRAVEHEART IS ON: Trigami allows everything except the restrictions you kept !!!", "Commands run exactly as you."];
  assert.equal(P.isBraveheartLines(lines), true);
  assert.equal(P.isBraveheartLines(["!!! AUTO-ALLOW IS ON !!!"]), false);
  let off = 0;
  P.bravebar(parts, { doc: fakeDoc, on: true, lines, canTurnOff: true, onTurnOff: () => { off++; } });
  assert.equal(parts.strip.hidden, false);
  assert.equal(parts.pill.hidden, false);
  assert.match(parts.strip.textContent, /BRAVEHEART IS ON: Trigami allows everything except the restrictions you kept/);
  assert.match(parts.pill.getAttribute("aria-label"), /BRAVEHEART IS ON/);
  // the server's PROTECTIONS OFF line stays visible in the panel
  const warn = ["!!! BRAVEHEART IS ON: Trigami allows everything except the restrictions you kept !!!", "PROTECTIONS OFF: Trigami's program files"];
  const wparts = { strip: el("div"), pill: el("button"), panel: el("div") };
  P.bravebar(wparts, { doc: fakeDoc, on: true, lines: warn, canTurnOff: true });
  assert.ok(wparts.panel.children.some((c) => /PROTECTIONS OFF/.test(c.textContent)));
  const btn = parts.panel.children.find((c) => c.tagName === "button");
  assert.equal(btn.textContent, "Turn Braveheart off");
  btn.fire("click");
  assert.equal(off, 1);
  P.bravebar(parts, { doc: fakeDoc, on: false, lines: [] });
  assert.equal(parts.strip.hidden, true);
  assert.equal(parts.pill.hidden, true);
  assert.equal(parts.panel.hidden, true);
  assert.equal(parts.strip.textContent, "");
});

test("a Braveheart set by config.toml shows no turn-off button", () => {
  const parts = { strip: el("div"), pill: el("button"), panel: el("div") };
  P.bravebar(parts, { doc: fakeDoc, on: true, lines: [], canTurnOff: false });
  assert.equal(parts.panel.children.some((c) => c.tagName === "button"), false);
  assert.match(parts.panel.textContent, /config\.toml/);
});
