"use strict";
/* Build 76 (items 170 and 173): the shared Copy helper (trigami/ui/static/copy.js).
   Run by: node --test tests/js/copy.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const CP = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "copy.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

/* A document with a body that records the hidden text box and what execCommand("copy") saw selected. */
function execDoc(opts) {
  opts = opts || {};
  const log = { selected: [], added: 0, removed: 0, commands: [] };
  const body = {
    appendChild(n) { log.added++; n.parentNode = body; return n; },
    removeChild(n) { log.removed++; n.parentNode = null; return n; },
  };
  const doc = {
    body,
    activeElement: null,
    createElement() {
      const n = { value: "", attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, select() { log.selected.push(this.value); }, setSelectionRange() {} };
      return n;
    },
    execCommand(cmd) { log.commands.push(cmd); if (opts.throws) throw new Error("blocked"); return opts.ok !== false; },
  };
  return { doc, log };
}

test("with navigator.clipboard in a secure page it uses the clipboard and never the hidden text box", async () => {
  const wrote = [];
  const { doc, log } = execDoc();
  const win = { isSecureContext: true, navigator: { clipboard: { writeText: (t) => { wrote.push(t); return Promise.resolve(); } } }, document: doc };
  assert.equal(await CP.copyText("abc 123", { window: win, document: doc }), true);
  assert.deepEqual(wrote, ["abc 123"]);
  assert.equal(log.added, 0);
});

test("over plain http there is no navigator.clipboard: it selects a hidden text box and runs execCommand copy", async () => {
  const { doc, log } = execDoc();
  const win = { isSecureContext: false, navigator: {}, document: doc };
  assert.equal(await CP.copyText("https://microsoft.com/devicelogin", { window: win, document: doc }), true);
  assert.deepEqual(log.selected, ["https://microsoft.com/devicelogin"]);
  assert.deepEqual(log.commands, ["copy"]);
  assert.equal(log.added, 1);
  assert.equal(log.removed, 1, "the hidden text box is removed again");
});

test("a clipboard that rejects falls back to the selection route", async () => {
  const { doc, log } = execDoc();
  const win = { isSecureContext: true, navigator: { clipboard: { writeText: () => Promise.reject(new Error("denied")) } }, document: doc };
  assert.equal(await CP.copyText("code", { window: win, document: doc }), true);
  assert.deepEqual(log.commands, ["copy"]);
});

test("it says false when the browser refuses both routes", async () => {
  const refused = execDoc({ ok: false });
  assert.equal(await CP.copyText("x", { window: { navigator: {}, document: refused.doc }, document: refused.doc }), false);
  const thrown = execDoc({ throws: true });
  assert.equal(await CP.copyText("x", { window: { navigator: {}, document: thrown.doc }, document: thrown.doc }), false);
  assert.equal(await CP.copyText("x", { window: null, document: null }), false);
});

test("the Copy button shows Copied after a good copy and Not copied after a refusal", async () => {
  function h(tag, opts) {
    const el = fakeDoc.createElement(tag);
    opts = opts || {};
    if (opts.cls) el.className = opts.cls;
    if (opts.text != null) el.textContent = opts.text;
    Object.keys(opts.attrs || {}).forEach((k) => el.setAttribute(k, opts.attrs[k]));
    ["href", "target", "rel"].forEach((k) => { if (opts[k]) el[k] = opts[k]; });
    if (opts.on) Object.keys(opts.on).forEach((k) => el.addEventListener(k, opts.on[k]));
    for (let i = 2; i < arguments.length; i++) if (arguments[i]) el.appendChild(arguments[i]);
    return el;
  }
  const good = execDoc();
  const btn = CP.copyButton(h, "ABCD-EFGH", { env: { window: { navigator: {}, document: good.doc }, document: good.doc } });
  assert.equal(btn.textContent, "Copy");
  btn.fire("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(btn.textContent, "Copied");
  assert.deepEqual(good.log.selected, ["ABCD-EFGH"]);

  const bad = execDoc({ ok: false });
  const btn2 = CP.copyButton(h, "zzz", { env: { window: { navigator: {}, document: bad.doc }, document: bad.doc } });
  btn2.fire("click");
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(btn2.textContent, "Not copied");
});

test("a value row is one selectable piece with a Copy button; an address is a link that opens in a new tab", () => {
  function h(tag, opts) {
    const el = fakeDoc.createElement(tag);
    opts = opts || {};
    if (opts.cls) el.className = opts.cls;
    if (opts.text != null) el.textContent = opts.text;
    Object.keys(opts.attrs || {}).forEach((k) => el.setAttribute(k, opts.attrs[k]));
    ["href", "target", "rel"].forEach((k) => { if (opts[k]) el[k] = opts[k]; });
    if (opts.on) Object.keys(opts.on).forEach((k) => el.addEventListener(k, opts.on[k]));
    for (let i = 2; i < arguments.length; i++) if (arguments[i]) el.appendChild(arguments[i]);
    return el;
  }
  const link = CP.valueRow(h, "https://microsoft.com/devicelogin", { label: "Address", href: "https://microsoft.com/devicelogin", what: "the sign-in address" });
  const nodes = []; walk(link, (n) => nodes.push(n));
  const a = nodes.find((n) => n.tagName === "a");
  assert.ok(a, "the address is an anchor");
  assert.equal(a.attrs.href, "https://microsoft.com/devicelogin");
  assert.equal(a.attrs.target, "_blank");
  assert.equal(a.attrs.rel, "noopener noreferrer");
  assert.match(a.className, /copy-value/);
  assert.ok(nodes.some((n) => n.tagName === "button" && /copy-btn/.test(n.className)));

  const code = CP.valueRow(h, "ABCD1234", { label: "Code" });
  const cn = []; walk(code, (n) => cn.push(n));
  assert.ok(!cn.some((n) => n.tagName === "a"), "a code is not a link");
  const val = cn.find((n) => /copy-value/.test(n.className || ""));
  assert.match(val.className, /mono/);
  assert.equal(val.textContent, "ABCD1234");
});
