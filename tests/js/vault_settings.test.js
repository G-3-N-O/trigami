"use strict";
/* Build 77 (W6): the Settings > Safety > "Saved logins" section (trigami/ui/static/vault.js) on the fake DOM.
   Checks the per-login "How may Trigami use this login?" select, when the act tick shows, the four switches with their risk sentences, the
   "Unlock everything" confirmation text, "Recent sign-ins", and what a home-network device sees (widening controls disabled, password boxes
   hidden without https). Run by: node --test tests/js/vault_settings.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fakeDoc, walk } = require("./fake_dom.js");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "vault.js"), "utf8");

global.document = Object.assign(Object.create(fakeDoc), { title: "x" });
const realSetInterval = global.setInterval;
global.setInterval = () => 0;   // the title watcher is not needed here
global.clearInterval = () => {};
const V = require("../../trigami/ui/static/vault.js");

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

const SWITCHES = [
  { key: "vault_ext", label: "Use saved logins in my own browser (through the Trigami extension)", risk: "Your browser may offer to save or sync the password, and anyone watching your screen sees the signed-in page.", on: false },
  { key: "vault_visible", label: "Use saved logins in a visible Trigami browser window", risk: "The signed-in page shows on your screen, where a person or a screen recorder can see it (the password itself stays masked).", on: false },
  { key: "vault_unattended", label: "Use saved logins when nobody is watching (scheduled runs, worker mode, job loops)", risk: "Trigami can sign in and act as you on those sites with nobody there to stop a mistake.", on: false },
  { key: "vault_braveheart", label: "Use saved logins in Braveheart runs", risk: "With Braveheart the command sandbox is off, so a command the assistant runs could read your saved passwords straight out of Windows.", on: true },
];
const LEVELS = [{ id: "ask", label: "Ask me once per chat" }, { id: "present", label: "Use without asking while I am here" }, { id: "unattended", label: "Use without asking, even when nobody is watching" }];
const ACT = "May also post, send, delete and download when nobody is watching";

function entry(id, use, act) { return { id, ok: true, address: "https://example.com", host: "example.com", username: "sam", label: "", always: use !== "ask", use, act_unattended: !!act, source: "", has_totp: false, created: "2026-11-17" }; }

function setup(opts) {
  opts = opts || {};
  const calls = [];
  const status = Object.assign({ available: true, enabled: true, desktop_control: false, via: "screen", tls: true, switches: JSON.parse(JSON.stringify(SWITCHES)), levels: LEVELS, act_label: ACT }, opts.status || {});
  const entries = opts.entries || [entry("a1", "ask"), entry("b2", "unattended", false)];
  const toasts = [];
  const ctx = {
    h,
    toast: (t, bad) => toasts.push([t, !!bad]),
    api: (method, url, body) => {
      calls.push([method, url, body]);
      if (opts.fail && opts.fail(method, url)) return Promise.reject(new Error("refused"));
      if (url === "/api/vault/status") return Promise.resolve(status);
      if (url === "/api/vault/entries" && method === "GET") return Promise.resolve({ entries, enabled: true });
      if (url.indexOf("/api/vault/activity") === 0) return Promise.resolve({ rows: opts.rows || [] });
      if (method === "PUT" && /entries\/[^/]+$/.test(url)) {
        const id = decodeURIComponent(url.split("/").pop());
        const e = Object.assign({}, entries.find((x) => x.id === id), body.use ? { use: body.use, act_unattended: false } : { act_unattended: body.act_unattended });
        return Promise.resolve({ entry: e });
      }
      if (url === "/api/vault/switches") return Promise.resolve({ key: body.key, on: body.on });
      return Promise.resolve({ ok: true });
    },
  };
  const body = h("div");
  V.render(body, ctx);
  return { body, calls, toasts, ctx, flush };
}
const flush = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r)); };

function all(node, pred) { const out = []; walk(node, (n) => { if (!n.isText && pred(n)) out.push(n); }); return out; }
const byAttr = (node, k, v) => all(node, (n) => n.attrs && k in n.attrs && (v === undefined || n.attrs[k] === v));
const texts = (node) => node.textContent;
const buttons = (node, label) => all(node, (n) => n.tagName === "button" && n.textContent === label);

test("each login has the labeled select with the three level words, set to its current level", async () => {
  const t = setup(); await flush();
  const sels = byAttr(t.body, "data-use");
  assert.equal(sels.length, 2);
  for (const s of sels) {
    assert.deepEqual(s.children.map((o) => o.textContent), LEVELS.map((l) => l.label));
    assert.deepEqual(s.children.map((o) => o.value), ["ask", "present", "unattended"]);
  }
  assert.equal(sels[0].value, "ask");
  assert.equal(sels[1].value, "unattended");
  assert.equal(all(t.body, (n) => n.tagName === "span" && n.textContent === "How may Trigami use this login?").length, 2);
  assert.ok(texts(t.body).includes("Ask me once per chat"));
});

test("the act tick shows only for the top level, with its exact words, and follows a change of level", async () => {
  const t = setup(); await flush();
  const ticks = byAttr(t.body, "data-act-box");
  assert.equal(ticks.length, 1, "only the login at the top level has the tick");
  assert.ok(texts(t.body).includes(ACT));
  const [first] = byAttr(t.body, "data-use");
  first.value = "unattended"; first.fire("change"); await flush();
  assert.deepEqual(t.calls.find((c) => c[0] === "PUT")[2], { use: "unattended" });
  assert.equal(byAttr(t.body, "data-act-box").length, 2);
  const second = byAttr(t.body, "data-use")[1];
  second.value = "ask"; second.fire("change"); await flush();
  assert.equal(byAttr(t.body, "data-act-box").length, 1);
});

test("ticking the act box sends only act_unattended, and a refused change puts the box back", async () => {
  const t = setup({ fail: (m, u) => m === "PUT" }); await flush();
  const [cb] = byAttr(t.body, "data-act-box");
  cb.checked = true; cb.fire("change"); await flush();
  assert.deepEqual(t.calls.filter((c) => c[0] === "PUT")[0][2], { act_unattended: true });
  assert.equal(cb.checked, false);
  assert.equal(t.toasts.some((x) => x[1]), true);
});

test("the four switches show their label and their one risk sentence under it, in the shared switch style", async () => {
  const t = setup(); await flush();
  const keys = byAttr(t.body, "data-key").map((n) => n.attrs["data-key"]);
  assert.deepEqual(keys, ["vault_ext", "vault_visible", "vault_unattended", "vault_braveheart"]);
  for (const s of SWITCHES) {
    assert.ok(texts(t.body).includes(s.label), s.label);
    assert.equal(all(t.body, (n) => n.tagName === "p" && n.className === "hint" && n.textContent === s.risk).length, 1, s.risk);
  }
  assert.equal(all(t.body, (n) => n.className === "switch").length, 4);
  assert.equal(all(t.body, (n) => n.className === "track").length, 4);
  assert.equal(all(t.body, (n) => n.className === "setting-row").length, 4);
  assert.equal(byAttr(t.body, "data-key", "vault_braveheart")[0].checked, true);
});

test("turning a switch on posts the key and the choice; a refusal puts it back", async () => {
  const t = setup({ fail: (m, u) => u === "/api/vault/switches" }); await flush();
  const cb = byAttr(t.body, "data-key", "vault_ext")[0];
  cb.checked = true; cb.fire("change"); await flush();
  assert.deepEqual(t.calls.find((c) => c[1] === "/api/vault/switches").slice(0, 3), ["POST", "/api/vault/switches", { key: "vault_ext", on: true }]);
  assert.equal(cb.checked, false);
});

test("Unlock everything opens one confirmation that lists all four risk sentences, and only Yes calls the server", async () => {
  const t = setup(); await flush();
  const [unlock] = buttons(t.body, "Unlock everything");
  assert.equal(!!unlock.disabled, false);
  unlock.fire("click");
  const card = byAttr(t.body, "data-confirm")[0];
  const text = card.textContent;
  assert.ok(text.startsWith("Turn on all four? "));
  for (const s of SWITCHES) assert.ok(text.includes(s.risk), s.key);
  assert.equal(V.confirmText(SWITCHES), "Turn on all four? " + SWITCHES.map((s) => s.label + ": " + s.risk).join(" "));
  assert.equal(t.calls.some((c) => c[1] === "/api/vault/unlock-all"), false, "nothing is sent before the person says yes");
  const [no] = buttons(card, "Cancel");
  no.fire("click");
  assert.equal(byAttr(t.body, "data-confirm").length, 0);
  unlock.fire("click");
  buttons(byAttr(t.body, "data-confirm")[0], "Yes, turn on all four")[0].fire("click"); await flush();
  assert.equal(t.calls.filter((c) => c[1] === "/api/vault/unlock-all").length, 1);
});

test("Recent sign-ins asks for the last 50 and shows plain sentences", async () => {
  const rows = [{ time: "2026-11-17T10:30:00+00:00", kind: "vault_fill_result", login: "login: example.com (sam)", decision: "ok", path: "ext", level: "present", asked: "level", run_kind: "screen", via: "" },
                { time: "2026-11-17T10:29:00+00:00", kind: "vault_fill_result", login: "login: example.com (sam)", decision: "needs_ok", path: "", level: "ask", asked: "", run_kind: "schedule", via: "" }];
  const t = setup({ rows }); await flush();
  assert.ok(t.calls.some((c) => c[1] === "/api/vault/activity?limit=50"));
  const recent = byAttr(t.body, "data-recent")[0];
  assert.ok(recent.textContent.startsWith("Recent sign-ins"));
  const items = all(recent, (n) => n.tagName === "li").map((n) => n.textContent);
  assert.equal(items.length, 2);
  assert.match(items[0], /Signed in\. login: example\.com \(sam\)/);
  assert.match(items[0], /in your own browser/);
  assert.match(items[1], /did not go through \(needs_ok\)/);
  assert.match(items[1], /run: schedule/);
  assert.doesNotMatch(items.join(" "), /password:/i);
});

test("a step after sign-in with decision auto reads as allowed without asking, not stopped", () => {
  const auto = V.activityLine({ time: "2026-11-17T10:30:00+00:00", kind: "vault_after", login: "login: example.com (sam)", decision: "auto", run_kind: "schedule" });
  assert.match(auto, /went ahead without asking \(allowed for this login\)/);
  assert.doesNotMatch(auto, /stopped/);
  const deny = V.activityLine({ kind: "vault_after", login: "login: example.com (sam)", decision: "deny", run_kind: "schedule" });
  assert.match(deny, /stopped \(deny\)/);
});

test("Recent sign-ins says so when there is nothing yet", async () => {
  const t = setup(); await flush();
  assert.match(byAttr(t.body, "data-recent")[0].textContent, /Nothing yet/);
});

test("on a home device: widening controls are disabled with the sentence, lowering still works", async () => {
  const t = setup({ status: { via: "home", tls: true } }); await flush();
  assert.ok(texts(t.body).includes("Turn this on at the computer Trigami runs on."));
  const [unlock] = buttons(t.body, "Unlock everything");
  assert.equal(unlock.disabled, true);
  assert.equal(buttons(t.body, "Delete all saved logins")[0].disabled, true);
  assert.equal(byAttr(t.body, "data-key", "vault_ext")[0].disabled, true, "an off switch cannot be turned on from home");
  assert.equal(!!byAttr(t.body, "data-key", "vault_braveheart")[0].disabled, false, "an on switch can be turned off from home");
  const [askSel, topSel] = byAttr(t.body, "data-use");
  assert.deepEqual(askSel.children.map((o) => !!o.disabled), [false, true, true], "from ask, the higher levels are disabled");
  assert.deepEqual(topSel.children.map((o) => !!o.disabled), [false, false, false], "from the top, every level is a lowering or the same");
  const tick = byAttr(t.body, "data-act-box")[0];
  assert.equal(tick.disabled, true, "an unticked act box cannot be ticked from home");
  assert.equal(buttons(t.body, "Turn saved logins off").length, 1);
  assert.equal(!!buttons(t.body, "Turn saved logins off")[0].disabled, false);
});

test("on a home device without https the password boxes are gone and the page says why", async () => {
  const t = setup({ status: { via: "home", tls: false } }); await flush();
  assert.equal(all(t.body, (n) => n.tagName === "input" && n.attrs.type === "password").length, 0);
  assert.equal(buttons(t.body, "Save login").length, 0);
  assert.equal(buttons(t.body, "Replace password").length, 0);
  assert.ok(texts(t.body).includes("Saved passwords can be sent from another device only over a secure (https) connection."));
  assert.equal(buttons(t.body, "Delete").length, 2, "delete needs no password, so it stays");
});

test("on a home device over https the password boxes are there", async () => {
  const t = setup({ status: { via: "home", tls: true } }); await flush();
  assert.ok(all(t.body, (n) => n.tagName === "input" && n.attrs.type === "password").length >= 3);
  assert.equal(buttons(t.body, "Save login").length, 1);
});

test("at the computer's own screen nothing is disabled and the password boxes show", async () => {
  const t = setup(); await flush();
  assert.equal(!!buttons(t.body, "Unlock everything")[0].disabled, false);
  assert.equal(!!buttons(t.body, "Delete all saved logins")[0].disabled, false);
  assert.equal(byAttr(t.body, "data-key").some((n) => n.disabled), false);
  assert.ok(!texts(t.body).includes("Turn this on at the computer Trigami runs on."));
  assert.equal(buttons(t.body, "Save login").length, 1);
});

test("when saved logins are off, a home device is told to turn them on at the computer", async () => {
  const t = setup({ status: { enabled: false, via: "home" } }); await flush();
  assert.ok(texts(t.body).includes("Turn this on at the computer Trigami runs on."));
  assert.equal(buttons(t.body, "Turn saved logins on").length, 0);
});

test("the section keeps the 'password' window title, never uses innerHTML and has no show or copy button", () => {
  assert.match(V.TITLE.toLowerCase(), /password/);
  assert.doesNotMatch(SRC, /innerHTML/);
  assert.doesNotMatch(SRC, /text: "(Show|Copy|Reveal)/);
  assert.match(SRC, /autocomplete: "new-password"/);
  assert.doesNotMatch(SRC, /moatkey|1password|bitwarden|import/i);
});

test("the fallback words equal the server's", () => {
  assert.deepEqual(V.LEVELS, LEVELS);
  assert.equal(V.ACT_LABEL, ACT);
});
