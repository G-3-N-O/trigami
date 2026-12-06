"use strict";
/* Build 69 (C1): the clean shell. The pure parts of app.js (layout choice, status line, stop label, run id, header menu, banner memory)
   plus checks that index.html and app.css carry the pieces. node --test tests/js/build69_c1.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
const HTML = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
const CSS = fs.readFileSync(path.join(STATIC, "app.css"), "utf8");
const A9 = SRC.slice(SRC.indexOf("/* A9-PURE-BEGIN"), SRC.indexOf("/* A9-PURE-END */"));
const C1 = SRC.slice(SRC.indexOf("/* C1-PURE-BEGIN"), SRC.indexOf("/* C1-PURE-END */"));
const P = new Function(A9 + C1 + "; return { layoutName, layoutStore, stopLabel, statusLineView, runIdOf, headerMenuItems, noticeFlag, integrityView, cancelView };")();

function memory(initial) { const m = Object.assign({}, initial); return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); }, removeItem: (k) => { delete m[k]; }, dump: () => m }; }

test("layout: Clean is the default, Classic stays reachable", () => {
  assert.equal(P.layoutName(undefined), "clean");
  assert.equal(P.layoutName(null), "clean");
  assert.equal(P.layoutName("anything"), "clean");
  assert.equal(P.layoutName("classic"), "classic");
  const st = P.layoutStore(memory());
  assert.equal(st.get(), "clean");
  assert.equal(st.set("classic"), true);
  assert.equal(st.get(), "classic");
  st.set("clean");
  assert.equal(st.get(), "clean");
});
test("layout: storage that is missing or throws never breaks the page", () => {
  assert.equal(P.layoutStore(null).get(), "clean");
  assert.equal(P.layoutStore(null).set("classic"), false);
  const bad = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } };
  assert.equal(P.layoutStore(bad).get(), "clean");
  assert.equal(P.layoutStore(bad).set("classic"), false);
});
test("layout: index.html starts Clean and carries both layouts' pieces; every clean rule is scoped", () => {
  assert.match(HTML, /<body[^>]*data-layout="clean"/);
  for (const id of ["btn-more", "composer-opts", "statusline", "sl-model", "sl-meters", "nav-more", "nav-more-btn", "hdr-model", "hdr-menu-btn", "hdr-menu", "opt-queue"]) assert.ok(HTML.includes('id="' + id + '"'), id);
  const block = CSS.slice(CSS.indexOf("Build 69 (C1): the clean shell"));
  const rules = block.split("\n").filter((l) => /^\s*body\[data-layout="clean"\]/.test(l));
  assert.ok(rules.length > 40);
  assert.ok(!/^\s*(\.statusline|\.composer-opts|\.more-btn)\b[^{]*\{[^}]*display:\s*(flex|grid)/m.test(block.replace(/body\[data-layout="clean"\][^{]*\{[^}]*\}/g, "")), "no unscoped rule may show a clean piece");
});
test("layout: the old layout's controls are all still in the page", () => {
  for (const id of ["model-select", "model-pin", "reasoning-select", "composer-extra", "btn-attach", "btn-cancel", "btn-hint", "btn-send", "adv-toggle", "bh-pill", "topsearch-btn", "btn-chats-phone", "btn-newchat-phone", "btn-newproject-phone"]) assert.ok(HTML.includes('id="' + id + '"'), id);
});
test("Stop: only the clean layout renames Cancel run; Force stop stays", () => {
  assert.equal(P.stopLabel("Cancel run", "clean"), "Stop");
  assert.equal(P.stopLabel("Cancel run", "classic"), "Cancel run");
  assert.equal(P.stopLabel("Force stop", "clean"), "Force stop");
  assert.equal(P.cancelView({ running: true }).label, "Cancel run");   /* the A9 view itself is unchanged */
  assert.equal(P.cancelView({ running: true, stopping: true }).label, "Force stop");
});
test("status line: the next model and plug-in words", () => {
  assert.deepEqual(P.statusLineView("qwen3-coder", []), { model: "Next: qwen3-coder", extra: "", hasExtra: false });
  assert.equal(P.statusLineView("", null).model, "Next: no model yet");
  assert.equal(P.statusLineView(undefined, undefined).model, "Next: no model yet");
  const v = P.statusLineView("m", ["a", "", "  b  ", 7, null]);
  assert.equal(v.extra, "a | b"); assert.equal(v.hasExtra, true);
  assert.equal(P.statusLineView("m", "x".repeat(200)).extra.length, 60);
});
test("status line: it is always in the page, outside the hidden meters host, and the meters host class is the one renderMeters fills", () => {
  assert.match(HTML, /id="statusline"/);
  assert.match(HTML, /id="sl-meters" class="meters meters-host/);
  assert.ok(SRC.includes('querySelectorAll(".meters-host")'));
  assert.match(CSS, /body\[data-layout="clean"\] \.statusline \{ display: flex/);
});
test("banner memory: closed stays closed until Braveheart is next switched on", () => {
  const mem = memory();
  const flag = P.noticeFlag(mem);
  const note = "Braveheart is on from your last session. Turn it off under Settings > Safety if you do not want that.";
  assert.equal(P.integrityView([note], flag).lines.length, 1);   /* shown */
  flag.close();
  assert.equal(P.integrityView([note], flag).lines.length, 0);   /* closed: stays hidden on later looks */
  assert.equal(P.integrityView([note, "Program files changed."], flag).lines.length, 1);   /* other notices are not hidden */
  assert.equal(P.integrityView([], flag).hasNotice, false);      /* Braveheart off: the marker is dropped */
  assert.equal(P.integrityView([note], flag).lines.length, 1);   /* switched on again: shown again */
});
test("banner memory: no storage means the notice just shows", () => {
  const flag = P.noticeFlag(null);
  flag.close();
  assert.equal(flag.closed(), false);
  const note = "Braveheart is on from your last session.";
  assert.equal(P.integrityView([note], flag).lines.length, 1);
});
test("banner: a close button and a short line for a phone", () => {
  assert.ok(SRC.includes('"notice-x"'));
  assert.ok(SRC.includes("Braveheart is still on from last time."));
  assert.match(CSS, /\.notice \.bh-short \{ display: none; \}/);
  assert.match(CSS, /@media \(max-width: 720px\)[\s\S]*\.notice \.bh-long \{ display: none; \}/);
});
test("phone: one header row; the menu holds what left it; toast is not over the header or Chats", () => {
  const phone = P.headerMenuItems(true, { eyes: true }).map((i) => i.id);
  for (const id of ["eyes", "settings", "help", "search", "chats", "newchat", "newproject"]) assert.ok(phone.includes(id), id);
  assert.deepEqual(P.headerMenuItems(false, { eyes: true }).map((i) => i.id), ["eyes"]);
  assert.ok(!P.headerMenuItems(true, { eyes: false }).some((i) => i.id === "eyes"));
  assert.ok(!P.headerMenuItems(true, { live: false }).some((i) => i.id === "live"));
  const phoneBlock = CSS.slice(CSS.indexOf("/* phones: one compact header row"));
  assert.match(phoneBlock, /\.side-brand[^{]*\.side-foot \{ display: none; \}/);
  assert.match(CSS, /\.toast \{ top: auto; bottom: calc\(72px/);   /* Classic phone: bottom, above the tabs */
  assert.match(phoneBlock, /\.toast \{ top: 58px; bottom: auto; \}/);   /* Clean phone: under the one header row, no Chats row to cover */
});
test("history cards carry the run id", () => {
  assert.equal(P.runIdOf({ run: "abc123" }), "abc123");
  assert.equal(P.runIdOf({ run_id: "r-9_x" }), "r-9_x");
  assert.equal(P.runIdOf({ card: { run: "fromcard" } }), "fromcard");
  assert.equal(P.runIdOf({ run: "bad id!", run_id: "good1" }), "good1");
  assert.equal(P.runIdOf({}), "");
  assert.equal(P.runIdOf(null), "");
  assert.ok(SRC.includes('n.setAttribute("data-run"'));
  assert.ok(SRC.includes("runIdOf(t)"));
});
