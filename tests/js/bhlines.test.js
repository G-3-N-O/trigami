"use strict";
/* Build 84 (item 225): the Braveheart restriction lines in Settings > Safety, the card countdown and the resolved line.
   The pure block between B84-PURE-BEGIN and B84-PURE-END in app.js is cut out and run with a fake page.
   Run by: node --test tests/js/bhlines.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fakeDoc, walk } = require("./fake_dom.js");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
const CSS = fs.readFileSync(path.join(STATIC, "app.css"), "utf8");
const HTML = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
const BLOCK = SRC.slice(SRC.indexOf("/* B84-PURE-BEGIN"), SRC.indexOf("/* B84-PURE-END */"));
assert.ok(BLOCK.length > 1000, "the B84 block exists");
const P = new Function(BLOCK + "; return { bhCount, bhGroupOpen, bhOpenStore, bhCountdownText, bhResolvedText, bhProtectionsText, bhLinesRender, BH_LINES_WARNING, BH_OFF_NOTE, BH_OPEN_KEY };")();

/* the same builder as app.js's h(), over the fake page */
function h(tag, props) {
  const n = fakeDoc.createElement(tag);
  props = props || {};
  Object.keys(props).forEach((k) => {
    const v = props[k];
    if (v == null || v === false) return;
    if (k === "cls") n.className = v;
    else if (k === "text") n.textContent = String(v);
    else if (k === "on") Object.keys(v).forEach((ev) => n.addEventListener(ev, v[ev]));
    else if (k === "attrs") Object.keys(v).forEach((a) => { if (v[a] != null) n.setAttribute(a, String(v[a])); });
    else if (k === "for") n.htmlFor = v;
    else n[k] = v;
  });
  for (let i = 2; i < arguments.length; i++) add(n, arguments[i]);
  return n;
}
function add(parent, kid) {
  if (kid == null || kid === false) return;
  if (Array.isArray(kid)) { kid.forEach((k) => add(parent, k)); return; }
  parent.appendChild(typeof kid === "object" ? kid : fakeDoc.createTextNode(String(kid)));
}

const ITEMS = [
  ["ask_installs", "computer", "ask", false], ["ask_admin", "computer", "ask", false], ["ask_desktop", "computer", "ask", false], ["ask_office", "computer", "ask", false],
  ["ask_browser", "browser", "ask", false], ["ask_logins", "browser", "ask", false],
  ["ask_other_machines", "machines", "ask", false], ["ask_paid_model", "machines", "ask", true],
  ["protect_settings", "protections", "protect", true], ["protect_program", "protections", "protect", true], ["protect_destructive", "protections", "protect", true],
];
function payload(over) {
  const items = ITEMS.map((r) => ({ key: r[0], group: r[1], kind: r[2], label: "Label " + r[0], help: "Help " + r[0], on: r[3] }));
  const d = {
    items, groups: [{ id: "computer", title: "This computer" }, { id: "browser", title: "Browser and sign-ins" }, { id: "machines", title: "Other machines and models" }, { id: "protections", title: "Trigami's own protections" }],
    lines: {}, unanswered: "approve", wait_s: 60, wait_min: 10, wait_max: 600, protections_off: [], protections_off_labels: [],
  };
  return Object.assign(d, over || {});
}
function memory(initial) { const m = Object.assign({}, initial); return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); }, dump: () => m }; }
function find(root, pred) { const out = []; walk(root, (n) => { if (!n.isText && pred(n)) out.push(n); }); return out; }
const byId = (root, id) => find(root, (n) => n.id === id)[0];
const textOf = (n) => n.textContent;

function make(data, extra) {
  const calls = [];
  const o = Object.assign({
    braveOn: true, store: P.bhOpenStore(memory()),
    warn: (kind) => { calls.push(["warn", kind]); return Promise.resolve(true); },
    save: (patch) => { calls.push(["save", patch]); return Promise.resolve(Object.assign({}, data, { ok: true })); },
    allowAll: () => { calls.push(["allowAll"]); return Promise.resolve(data); },
    defaults: () => { calls.push(["defaults"]); return Promise.resolve(data); },
    fail: (e) => calls.push(["fail", e && e.message]), after: () => {},
  }, extra || {});
  const root = P.bhLinesRender(h, data, o);
  return { root, calls, o };
}
const tick = () => new Promise((r) => setImmediate(r));

test("counts: restricted of total, all allowed, all restricted", () => {
  const items = (a) => a.map((on) => ({ on }));
  assert.equal(P.bhCount(items([true, true, false])).text, "2 of 3 restricted");
  assert.equal(P.bhCount(items([false, false])).text, "All allowed");
  assert.equal(P.bhCount(items([true, true, true])).text, "All restricted");
  assert.equal(P.bhCount(items([true, false])).text, "1 of 2 restricted");
});

test("render: four groups, eleven lines, each with a label, a help sentence and a real checkbox", () => {
  const { root } = make(payload());
  assert.equal(find(root, (n) => n.tagName === "section").length, 4);
  const boxes = find(root, (n) => n.tagName === "input" && n.attrs["data-line"]);
  assert.equal(boxes.length, 11);
  boxes.forEach((b) => {
    assert.equal(b.attrs.type, "checkbox");
    const lab = find(root, (n) => n.tagName === "label" && n.htmlFor === b.id);
    assert.equal(lab.length, 1, b.id + " has a label");
    assert.ok(byId(root, b.attrs["aria-describedby"]), b.id + " is described by its help sentence");
  });
  assert.equal(boxes.find((b) => b.attrs["data-line"] === "protect_settings").checked, true);
  assert.equal(boxes.find((b) => b.attrs["data-line"] === "ask_installs").checked, false);
  assert.match(textOf(root), /Allow all/);
  assert.match(textOf(root), /Restore the defaults/);
  assert.match(textOf(root), /If nobody answers a card/);
});

test("render: the group header is a real button with aria-expanded and aria-controls, and the count text", () => {
  const { root } = make(payload());
  const btn = byId(root, "bh-grp-btn-machines");
  assert.equal(btn.tagName, "button");
  assert.equal(btn.attrs["aria-controls"], "bh-grp-body-machines");
  assert.ok(byId(root, "bh-grp-body-machines"));
  assert.match(textOf(btn), /Other machines and models/);
  assert.match(textOf(btn), /1 of 2 restricted/);
  assert.match(textOf(byId(root, "bh-grp-btn-computer")), /All allowed/);
  assert.match(textOf(byId(root, "bh-grp-btn-protections")), /All restricted/);
});

test("group open rule: collapsed unless a protect line is off; a remembered choice wins", () => {
  const all = payload().items;
  assert.equal(P.bhGroupOpen(all.filter((i) => i.group === "protections"), undefined), false);
  const off = payload().items.map((i) => (i.key === "protect_program" ? Object.assign({}, i, { on: false }) : i));
  assert.equal(P.bhGroupOpen(off.filter((i) => i.group === "protections"), undefined), true);
  assert.equal(P.bhGroupOpen(off.filter((i) => i.group === "protections"), false), false);
  assert.equal(P.bhGroupOpen(all.filter((i) => i.group === "computer"), true), true);
  const d = payload({ items: off });
  const { root } = make(d);
  assert.equal(byId(root, "bh-grp-btn-protections").attrs["aria-expanded"], "true");
  assert.equal(byId(root, "bh-grp-body-protections").hidden, undefined);
  assert.equal(byId(root, "bh-grp-btn-computer").attrs["aria-expanded"], "false");
  assert.equal(byId(root, "bh-grp-body-computer").hidden, true);
});

test("opening a group is remembered per device, and a click toggles it", () => {
  const mem = memory();
  const { root } = make(payload(), { store: P.bhOpenStore(mem) });
  const btn = byId(root, "bh-grp-btn-computer");
  btn.fire("click");
  assert.equal(btn.attrs["aria-expanded"], "true");
  assert.equal(byId(root, "bh-grp-body-computer").hidden, false);
  assert.deepEqual(JSON.parse(mem.dump()[P.BH_OPEN_KEY]), { computer: true });
  const again = make(payload(), { store: P.bhOpenStore(mem) });
  assert.equal(byId(again.root, "bh-grp-btn-computer").attrs["aria-expanded"], "true");
  btn.fire("click");
  assert.deepEqual(JSON.parse(mem.dump()[P.BH_OPEN_KEY]), { computer: false });
});

test("localStorage that throws or is missing never breaks the list", () => {
  const bad = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } };
  const s = P.bhOpenStore(bad);
  assert.deepEqual(s.all(), {});
  assert.equal(s.set("computer", true), false);
  assert.equal(P.bhOpenStore({ getItem: () => "not json", setItem() {} }).all().constructor, Object);
  const { root } = make(payload(), { store: s });
  assert.equal(find(root, (n) => n.tagName === "section").length, 4);
  byId(root, "bh-grp-btn-computer").fire("click");   /* must not throw */
  assert.equal(byId(root, "bh-grp-btn-computer").attrs["aria-expanded"], "true");
  const none = make(payload(), { store: null });
  assert.equal(find(none.root, (n) => n.tagName === "section").length, 4);
});

test("turning a protect line off asks the warning first; cancel changes nothing", async () => {
  const warned = make(payload(), { warn: (k) => { warned.calls.push(["warn", k]); return Promise.resolve(false); } });
  const cb = byId(warned.root, "bh-line-protect_settings");
  cb.checked = false; cb.fire("change");
  await tick();
  assert.deepEqual(warned.calls.map((c) => c[0]), ["warn"]);
  assert.equal(warned.calls[0][1], "protect");
  assert.equal(byId(warned.root, "bh-line-protect_settings").checked, true, "back to restricted");
  const ok = make(payload());
  const cb2 = byId(ok.root, "bh-line-protect_program");
  cb2.checked = false; cb2.fire("change");
  await tick(); await tick();
  assert.deepEqual(ok.calls.map((c) => c[0]), ["warn", "save"]);
  assert.deepEqual(ok.calls[1][1], { lines: { protect_program: false }, confirm: true });
});

test("an ask line changes with no warning; turning a protect line ON needs none", async () => {
  const m = make(payload());
  const a = byId(m.root, "bh-line-ask_installs");
  a.checked = true; a.fire("change");
  await tick();
  assert.deepEqual(m.calls, [["save", { lines: { ask_installs: true } }]]);
  const p = make(payload({ items: payload().items.map((i) => (i.key === "protect_program" ? Object.assign({}, i, { on: false }) : i)) }));
  const cb = byId(p.root, "bh-line-protect_program");
  cb.checked = true; cb.fire("change");
  await tick();
  assert.deepEqual(p.calls.map((c) => c[0]), ["save"]);
});

test("group switch: all on or all off in one save; the warning only when protections go off", async () => {
  const m = make(payload());
  const sw = byId(m.root, "bh-grp-sw-computer");
  assert.equal(sw.checked, false);
  sw.checked = true; sw.fire("change");
  await tick();
  assert.deepEqual(m.calls, [["save", { lines: { ask_installs: true, ask_admin: true, ask_desktop: true, ask_office: true } }]]);
  const m2 = make(payload());
  const sp = byId(m2.root, "bh-grp-sw-protections");
  assert.equal(sp.checked, true);
  sp.checked = false; sp.fire("change");
  await tick(); await tick();
  assert.deepEqual(m2.calls.map((c) => c[0]), ["warn", "save"]);
  assert.deepEqual(m2.calls[1][1], { lines: { protect_settings: false, protect_program: false, protect_destructive: false }, confirm: true });
  const mixed = byId(make(payload()).root, "bh-grp-sw-machines");
  assert.equal(mixed.checked, false);
  assert.equal(mixed.indeterminate, true);
});

test("Allow all asks the warning once, with the exact words; Restore the defaults asks nothing", async () => {
  assert.equal(P.BH_LINES_WARNING, "Trigami can then change its own settings, spending limits and activity record, and run commands that wipe a drive.");
  const m = make(payload());
  byId(m.root, "bh-allow-all").fire("click");
  await tick(); await tick();
  assert.deepEqual(m.calls.map((c) => c[0]), ["warn", "allowAll"]);
  assert.equal(m.calls[0][1], "all");
  const d = make(payload());
  byId(d.root, "bh-defaults").fire("click");
  await tick();
  assert.deepEqual(d.calls, [["defaults"]]);
  const no = make(payload(), { warn: () => Promise.resolve(false) });
  byId(no.root, "bh-allow-all").fire("click");
  await tick(); await tick();
  assert.deepEqual(no.calls, []);
});

test("a refused change (403 from another device) shows its own message and puts the switch back", async () => {
  const m = make(payload(), { save: () => Promise.reject(new Error("Changes to Braveheart need this computer's own screen.")) });
  const cb = byId(m.root, "bh-line-ask_admin");
  cb.checked = true; cb.fire("change");
  await tick(); await tick();
  assert.deepEqual(m.calls, [["fail", "Changes to Braveheart need this computer's own screen."]]);
  assert.equal(byId(m.root, "bh-line-ask_admin").checked, false);
  assert.ok(!byId(m.root, "bh-line-ask_admin").disabled);
});

test("the answer redraws the list with the new counts and keeps the focus on the same control", async () => {
  const d = payload();
  const after = payload({ items: d.items.map((i) => (i.key === "ask_installs" ? Object.assign({}, i, { on: true }) : i)) });
  const m = make(d, { save: () => Promise.resolve(after) });
  const cb = byId(m.root, "bh-line-ask_installs");
  cb.checked = true; cb.fire("change");
  await tick(); await tick();
  assert.match(textOf(byId(m.root, "bh-grp-btn-computer")), /1 of 4 restricted/);
  assert.equal(byId(m.root, "bh-line-ask_installs").focused, true);
});

test("If nobody answers: approve or refuse, and the seconds clamp to 10..600", async () => {
  const m = make(payload());
  const num = byId(m.root, "bh-wait-s");
  assert.equal(num.value, "60");
  assert.equal(num.attrs.min, "10"); assert.equal(num.attrs.max, "600");
  num.value = "5000"; num.fire("change");
  await tick();
  assert.deepEqual(m.calls[0], ["save", { wait_s: 600 }]);
  const r = make(payload());
  const refuse = byId(r.root, "bh-un-refuse");
  refuse.checked = true; refuse.fire("change");
  await tick();
  assert.deepEqual(r.calls[0], ["save", { unanswered: "refuse" }]);
  const refused = make(payload({ unanswered: "refuse" }));
  assert.equal(byId(refused.root, "bh-un-refuse").checked, true);
  assert.equal(byId(refused.root, "bh-wait-s").disabled, true, "no seconds to set while the answer is refuse");
});

test("Braveheart off: every control is disabled and the note says Trigami asks as usual", () => {
  const { root } = make(payload(), { braveOn: false });
  assert.match(textOf(root), /Braveheart is off: Trigami asks as usual\./);
  assert.match(root.className, /bh-lines-off/);
  const ctl = find(root, (n) => n.tagName === "input" || (n.tagName === "button" && !/bh-grp-btn/.test(n.id || "")));
  assert.ok(ctl.length > 15);
  ctl.forEach((c) => assert.equal(c.disabled, true, (c.id || c.tagName) + " is disabled"));
  const on = make(payload()).root;
  assert.doesNotMatch(textOf(on), /Braveheart is off/);
});

test("card countdown: the wait reads Approved in ... if nobody answers, and Nobody answered at zero; otherwise the deny wording", () => {
  const fmt = (s) => Math.floor(s / 60) + ":" + String(Math.round(s) % 60).padStart(2, "0");
  assert.equal(P.bhCountdownText(42, true, fmt), "Approved in 0:42 if nobody answers (Braveheart)");
  assert.equal(P.bhCountdownText(0, true, fmt), "Nobody answered: approved (Braveheart)");
  assert.equal(P.bhCountdownText(-3, true, fmt), "Nobody answered: approved (Braveheart)");
  assert.equal(P.bhCountdownText(42, false, fmt), "No answer in 0:42 means deny");
  assert.equal(P.bhCountdownText(0, false, fmt), "Timed out, denying");
});

test("resolved line: the Braveheart answers are named, the old ones are unchanged", () => {
  assert.equal(P.bhResolvedText(true, "braveheart-wait"), "Allowed (Braveheart, nobody answered)");
  assert.equal(P.bhResolvedText(true, "braveheart"), "Allowed (Braveheart)");
  assert.equal(P.bhResolvedText(true, "user"), "Allowed");
  assert.equal(P.bhResolvedText(false, "timeout"), "Denied (no answer in time)");
  assert.equal(P.bhResolvedText(false, "phone"), "Denied (phone)");
});

test("PROTECTIONS OFF line: only with Braveheart on and a protect line off", () => {
  assert.equal(P.bhProtectionsText(["Protect Trigami's program files"], true), "PROTECTIONS OFF: Protect Trigami's program files");
  assert.equal(P.bhProtectionsText(["A", "B"], true), "PROTECTIONS OFF: A; B");
  assert.equal(P.bhProtectionsText([], true), "");
  assert.equal(P.bhProtectionsText(["A"], false), "");
  assert.equal(P.bhProtectionsText(undefined, true), "");
});

test("wiring: app.js uses the pieces, index.html carries the banner, the CSS styles it", () => {
  assert.match(SRC, /bhLinesPanel\(on\)/);
  assert.match(SRC, /setProtectionsOff\(st\);/);
  assert.match(SRC, /bhResolvedText\(p\.approved, p\.by\)/);
  assert.match(SRC, /bhCountdownText\(left, bhWait, fmtClock\)/);
  assert.match(HTML, /id="bh-off"[^>]*role="alert"[^>]*hidden/);
  assert.doesNotMatch(SRC, /Approve installs too/);
  assert.doesNotMatch(SRC, /\/api\/braveheart\/installs/);
  ["bh-group-toggle", "bh-line", "bh-wait", "bh-off"].forEach((c) => assert.ok(CSS.includes("." + c), c));
  /* F3: the header is a no-wrap row (chevron, wrapping title block); the seconds box is narrow and beats the generic input width */
  assert.match(CSS, /\.bh-group-toggle \{[^}]*flex-wrap: nowrap/);
  assert.match(CSS, /\.bh-group-text \{[^}]*min-width: 0/);
  assert.match(CSS, /\.bh-wait input\.bh-wait-input \{ width: calc\(6ch/);
  assert.match(SRC, /Refuse after "/);
  assert.match(SRC, /Allow all for this chat/);
  assert.doesNotMatch(SRC, /text: "Allow everything"/);
});
