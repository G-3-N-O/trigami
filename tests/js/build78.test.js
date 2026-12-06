"use strict";
/* Build 78 (W2): the approval card words for the browse tool, and the "filled by Trigami" sign on masked saved-login boxes.
   The fill function is run in a vm over a tiny stand-in page. Run with: node --test tests/js/build78.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const A = require(path.join(STATIC, "activity.js"));
const VF = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "browser_ext", "vault_fill.js"), "utf8");

/* ---------- item 4: approval card words ---------- */
const LAB_REASON = "The assistant wants to send a sign-in or password form on login.example.test. This always needs your OK.";

test("the sign-in card from the lab is titled for sending a sign-in form", () => {
  const w = A.approvalWords({ tool: "browse", rule: "browse.ext_sensitive", reason: LAB_REASON, args_text: '{"action":"click","control":2}' });
  assert.deepEqual(w, { title: "Send this sign-in form?", yes: "Send it", no: "Don't send" });
});

test("browse words follow the action", () => {
  const t = (args) => A.approvalWords({ tool: "browse", args_text: JSON.stringify(args) });
  assert.equal(t({ action: "open", url: "https://a.example.test" }).title, "Open this page in a browser?");
  assert.equal(t({ action: "link" }).yes, "Open it");
  assert.deepEqual(t({ action: "click", control: 3 }), { title: "Press this on the page?", yes: "Press it", no: "Don't press" });
  assert.deepEqual(t({ action: "submit" }), { title: "Send this form?", yes: "Send it", no: "Don't send" });
  assert.deepEqual(t({ action: "fill" }), { title: "Fill in this field?", yes: "Fill it in", no: "Don't fill in" });
  assert.deepEqual(t({ action: "search" }), { title: "Search the web for this?", yes: "Search", no: "Don't search" });
  assert.deepEqual(t({ action: "download" }), { title: "Download this file?", yes: "Download", no: "Don't download" });
  assert.deepEqual(t({ action: "login" }), { title: "Sign in with a saved login?", yes: "Allow", no: "Don't allow" });
});

test("browse words fall back to the old words when the arguments cannot be read", () => {
  const old = { title: "Open this page in a browser?", yes: "Open it", no: "Don't open" };
  for (const a of ["not json", "", "[1]", "null", '{"action": 5}', '{"action": "teleport"}', undefined]) {
    assert.deepEqual(A.approvalWords({ tool: "browse", args_text: a }), old);
  }
  assert.deepEqual(A.approvalWords({ tool: "browse" }), old);
});

test("other tools keep their words", () => {
  assert.equal(A.approvalWords({ tool: "shell", args_text: '{"action":"click"}', reason: LAB_REASON }).title, "Run this command?");
  assert.equal(A.approvalWords({ tool: "fetch_url" }).title, "Open this web address?");
  assert.equal(A.approvalWords({ tool: "other", server: "s" }).title, "Use this tool?");
  assert.equal(A.approvalWords({ tool: "other" }).title, "Allow this action?");
  assert.equal(A.APPROVAL_WORDS.browse[0], "Open this page in a browser?");
});

/* ---------- item 5: the sign on masked boxes ---------- */
function makeWorld() {
  const observers = [];
  class Style {
    constructor() { this.m = new Map(); }
    setProperty(k, v, pr) { this.m.set(k, { v, pr }); }
    removeProperty(k) { this.m.delete(k); }
    get(k) { const x = this.m.get(k); return x ? x.v : ""; }
    important(k) { const x = this.m.get(k); return !!x && x.pr === "important"; }
  }
  class El {
    constructor(attrs) { this.attrs = Object.assign({}, attrs); this.style = new Style(); this.val = ""; this.isConnected = true; this.disabled = false; this.readOnly = false; this.tagName = "INPUT"; this.form = null; }
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); this.changed(k); }
    removeAttribute(k) { delete this.attrs[k]; }
    changed(k) { for (const o of observers) if (o.el === this && o.filter.indexOf(k) >= 0) o.cb(); }
    focus() {} dispatchEvent() {} scrollIntoView() {}
    getBoundingClientRect() { return { width: 100, height: 20, left: 10, top: 10 }; }
  }
  class Form {
    constructor(els) { this.attrs = { method: "post", action: "/login" }; this.els = els; els.forEach((e) => { e.form = this; }); }
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  }
  const pw = new El({ type: "password", autocomplete: "current-password" });
  const user = new El({ type: "text", autocomplete: "username" });
  const form = new Form([user, pw]);
  const code = new El({ type: "text", autocomplete: "one-time-code", name: "otp" });
  const codeForm = new Form([code]);
  const doc = { readyState: "complete", baseURI: "https://login.example.test/", querySelector: (s) => (s === "iframe" ? null : null), querySelectorAll: () => [] };
  doc.elementFromPoint = () => doc.hit;
  const win = { };
  win.top = win;
  const sandbox = {
    window: win, document: doc, location: { origin: "https://login.example.test", protocol: "https:", href: "https://login.example.test/" },
    getComputedStyle: () => ({ display: "block", visibility: "visible" }), innerWidth: 1000, innerHeight: 800, URL, Event: class { constructor(t) { this.type = t; } },
    HTMLInputElement: { prototype: {} }, HTMLFormElement: { prototype: {} }, Element: { prototype: {} }, CSSStyleDeclaration: { prototype: {} },
    MutationObserver: class { constructor(cb) { this.cb = cb; } observe(el, o) { this.rec = { el, cb: this.cb, filter: o.attributeFilter }; observers.push(this.rec); } disconnect() { const i = observers.indexOf(this.rec); if (i >= 0) observers.splice(i, 1); } },
    Array, Map, Object,
  };
  Object.defineProperty(sandbox.HTMLInputElement.prototype, "form", { get() { return this.form_; } });
  Object.defineProperty(sandbox.HTMLInputElement.prototype, "value", { set(v) { this.val = v; }, get() { return this.val; } });
  Object.defineProperty(sandbox.HTMLFormElement.prototype, "elements", { get() { return this.els; } });
  // route the page-side accessors to the stand-ins
  Object.defineProperty(El.prototype, "form_", { get() { return this.form; } });
  Object.setPrototypeOf(El.prototype, sandbox.HTMLInputElement.prototype);
  Object.setPrototypeOf(Form.prototype, sandbox.HTMLFormElement.prototype);
  sandbox.Element.prototype.getAttribute = El.prototype.getAttribute;
  sandbox.Element.prototype.setAttribute = El.prototype.setAttribute;
  sandbox.Element.prototype.removeAttribute = El.prototype.removeAttribute;
  sandbox.CSSStyleDeclaration.prototype.setProperty = Style.prototype.setProperty;
  sandbox.CSSStyleDeclaration.prototype.removeProperty = Style.prototype.removeProperty;
  // the function reads FELEMS/SETV from the prototypes above; El inherits value's setter through HTMLInputElement.prototype
  const ctx = vm.createContext(sandbox);
  vm.runInContext(VF, ctx);
  return { ctx, doc, pw, user, form, code, codeForm };
}

const SIGN_PROPS = ["background-image", "background-repeat", "background-position", "background-color", "outline", "outline-offset"];
const hasSign = (e) => SIGN_PROPS.every((p) => e.style.m.has(p)) && e.getAttribute("title") === "Filled by Trigami";
const noSign = (e) => SIGN_PROPS.every((p) => !e.style.m.has(p)) && e.getAttribute("title") === null;

function runLogin(persist) {
  const w = makeWorld();
  const inputs = [w.user, w.pw];
  w.doc.querySelectorAll = () => inputs;
  // the element under the center point is whichever box is being checked: scrollIntoView records it
  for (const e of inputs) e.scrollIntoView = () => { w.doc.hit = e; };
  const r = vm.runInContext("TRIGAMI_VAULT_FILL", w.ctx)("https://login.example.test", "login", "alice", "pw-made-up-78", "123456", persist);
  return { w, r };
}

test("persist fill: the password box has the sign, stays transparent, and keeps its value", () => {
  const { w, r } = runLogin(true);
  assert.deepEqual(JSON.parse(JSON.stringify(r)), { ok: true, filled: ["username", "password"] });
  assert.equal(w.pw.val, "pw-made-up-78");
  assert.ok(hasSign(w.pw));
  assert.equal(w.pw.style.get("color"), "transparent");
  assert.ok(w.pw.style.important("color") && w.pw.style.important("outline") && w.pw.style.important("background-image") && w.pw.style.important("background-color"));
  assert.equal(w.pw.style.get("-webkit-text-security"), "disc");
  assert.match(w.pw.style.get("outline"), /^2px solid #/);
  const img = w.pw.style.get("background-image");
  assert.ok(img.startsWith('url("data:image/svg+xml,'));
  assert.equal((img.match(/circle/g) || []).length, 8);
  assert.ok(!img.includes("pw-made-up-78"));
  assert.equal(w.pw.getAttribute("data-trigami-vault"), "filled");
});

test("the username box has no mask and no sign", () => {
  const { w } = runLogin(true);
  assert.equal(w.user.val, "alice");
  assert.ok(noSign(w.user));
  assert.equal(w.user.style.m.size, 0);
  assert.equal(w.user.getAttribute("data-trigami-vault"), "filled");
});

test("without persist there is no mask and no sign", () => {
  const { w } = runLogin(false);
  assert.equal(w.pw.style.m.size, 0);
  assert.ok(noSign(w.pw));
});

test("show-password toggle: value cleared, sign gone, marker revealed, mask stays", () => {
  const { w } = runLogin(true);
  w.pw.setAttribute("type", "text");
  assert.equal(w.pw.val, "");
  assert.ok(noSign(w.pw));
  assert.equal(w.pw.getAttribute("data-trigami-vault"), "revealed");
  assert.equal(w.pw.style.get("color"), "transparent");
  assert.equal(w.pw.style.get("-webkit-text-security"), "disc");
});

test("the code box gets the sign too", () => {
  const w = makeWorld();
  w.doc.querySelectorAll = () => [w.code];
  w.code.scrollIntoView = () => { w.doc.hit = w.code; };
  const r = vm.runInContext("TRIGAMI_VAULT_FILL", w.ctx)("https://login.example.test", "code", "", "", "123456", true);
  assert.deepEqual(JSON.parse(JSON.stringify(r)), { ok: true, filled: ["code"] });
  assert.equal(w.code.val, "123456");
  assert.ok(hasSign(w.code));
  assert.equal(w.code.style.get("color"), "transparent");
});
