"use strict";
/* Build 78: the extension's document ids. snapshot answers the id of the document it read, vault_fill answers the id of the document that
   received the fill, and act (with args.doc) refuses when the tab shows another document than the one that was read. The harness is the
   one of ext_vault.test.js (background.js in a vm with a stubbed chrome.*), copied so this file stands alone.
   Run with: node --test tests/js/build78_ext_doc.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const EXT = path.join(__dirname, "..", "..", "trigami", "browser_ext");
const BG = fs.readFileSync(path.join(EXT, "background.js"), "utf8");
const VF = fs.readFileSync(path.join(EXT, "vault_fill.js"), "utf8");
const VEC = JSON.parse(fs.readFileSync(path.join(__dirname, "ext_vault_vector.json"), "utf8"));
const PW = VEC.plain.password;
const USER = VEC.plain.username;
const CODE = VEC.plain.code;
const HOST = "login.example.test";
const hex = (h) => Uint8Array.from(h.match(/../g), (b) => parseInt(b, 16));

async function load(opts = {}) {
  const spy = { fetch: [], storage: [], idbPut: [], console: [], exec: [], imported: [], captured: 0 };
  const state = {
    sites: opts.sites || [HOST], tabUrl: opts.tabUrl || `https://${HOST}/signin`, doc: "DOC-1", marked: "clear",
    execFail: false, fillResult: { ok: true, filled: ["username", "password"] }, shots: opts.shots !== false,
  };
  const kv = new Map();
  const key = await globalThis.crypto.subtle.importKey("raw", hex(VEC.key_hex), { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
  kv.set("key", key);
  const noop = () => {};
  const ev = () => ({ addListener: noop, removeListener: noop });
  const chrome = {
    runtime: { getManifest: () => ({ version: "1.16.0", version_name: "1.16.0 (build 77)" }), id: "x", getURL: (p) => p, onMessage: ev(), onStartup: ev(), onInstalled: ev(), getPlatformInfo: noop },
    alarms: { create: noop, onAlarm: ev() },
    action: { setBadgeText: async () => {}, setBadgeBackgroundColor: async () => {} },
    windows: { onRemoved: ev(), create: async () => { throw new Error("no windows in this test"); }, remove: async () => {} },
    permissions: { remove: async () => {} },
    tabGroups: { update: async () => {} },
    tabs: {
      onCreated: ev(), onRemoved: ev(), onUpdated: ev(),
      get: async (id) => ({ id, url: state.tabUrl }),
      update: async () => ({}),
      captureVisibleTab: async () => { spy.captured += 1; throw new Error("capture-reached"); },
    },
    storage: {
      local: {
        get: async () => ({ cfg: { server: "http://127.0.0.1:1", device: VEC.device, enabled: false, shots: state.shots }, sites: state.sites }),
        set: async (o) => { spy.storage.push(JSON.stringify(o)); }, clear: async () => {},
      },
      session: { get: async () => ({ tab: { tabId: 7, windowId: 1 } }), set: async (o) => { spy.storage.push(JSON.stringify(o)); }, remove: async () => {} },
    },
    scripting: {
      executeScript: async (o) => {
        spy.exec.push({ target: JSON.stringify(o.target), world: o.world, func: o.func, args: o.args, argsAtCall: JSON.stringify(o.args || null), files: o.files });
        if (state.execFail) throw new Error("exec failed " + JSON.stringify(o.args || []));
        if (o.files) return [{ documentId: state.doc }];
        if (o.func === ctx.TRIGAMI_VAULT_FILL) return [{ documentId: state.doc, result: state.fillResult }];
        return [{ documentId: state.doc, result: { r: state.marked } }];   // the guarded page call (vault_marked)
      },
    },
  };
  const fakeIdb = {
    open: () => {
      const r = {};
      setTimeout(() => {
        const db = {
          transaction: () => {
            const store = {
              get: (k) => { const q = {}; setTimeout(() => { q.result = kv.get(k); q.onsuccess && q.onsuccess(); }, 0); return q; },
              put: (v, k) => { spy.idbPut.push(k); kv.set(k, v); },
              delete: (k) => { kv.delete(k); },
            };
            const t = { objectStore: () => store };
            setTimeout(() => t.oncomplete && t.oncomplete(), 0);
            return t;
          },
        };
        r.result = db;
        r.onsuccess && r.onsuccess();
      }, 0);
      return r;
    },
  };
  const con = {};
  for (const m of ["log", "info", "warn", "error", "debug", "trace"]) con[m] = (...a) => { spy.console.push(a.map((x) => { try { return typeof x === "string" ? x : JSON.stringify(x); } catch (e) { return String(x); } }).join(" ")); };
  const sandbox = {
    chrome, indexedDB: fakeIdb, crypto: globalThis.crypto, TextEncoder, TextDecoder, URL, atob, btoa, setTimeout, clearTimeout, setInterval, clearInterval, console: con,
    fetch: async (u, o) => { spy.fetch.push(String(u) + " " + String((o && o.body) || "")); throw new Error("no network in this test"); },
    OffscreenCanvas: class {}, createImageBitmap: async () => ({}), Uint8Array, JSON, Promise, Map, Set, Error, Array, Object, String, Number,
  };
  sandbox.importScripts = (name) => { spy.imported.push(name); assert.equal(name, "vault_fill.js"); vm.runInContext(VF, ctx); };
  const ctx = vm.createContext(sandbox);
  vm.runInContext(BG, ctx);
  const get = (expr) => vm.runInContext(expr, ctx);
  return { ctx, spy, state, kv, get, ops: get("OPS") };
}


const argsFor = (over = {}) => Object.assign({ origin: VEC.origin, part: VEC.part, enc: VEC.enc }, over);
const cx = () => ({ challenge: VEC.challenge, cnonce: VEC.cnonce });

// the guarded page calls (snapshot, act, banner, vault_marked) answer by name; the fill itself keeps the harness answer
function pageCalls(t, acts) {
  const orig = t.ctx.chrome.scripting.executeScript;
  t.ctx.chrome.scripting.executeScript = async (o) => {
    if (o.files || o.func === t.ctx.TRIGAMI_VAULT_FILL) return orig(o);
    const name = o.args && o.args[1];
    const doc = t.state.doc;
    if (name === "snapshot") return [{ documentId: doc, result: { r: JSON.stringify({ url: t.state.tabUrl, title: "t", text: "x", links: [], fields: [], controls: [], forms: [] }) } }];
    if (name === "act") { acts.push(o.args[2]); return [{ documentId: doc, result: { r: "ok" } }]; }
    if (name === "vault_marked") return [{ documentId: doc, result: { r: "clear" } }];
    return [{ documentId: doc, result: { r: "ok" } }];
  };
}

test("snapshot answers the id of the document it read", async () => {
  const t = await load();
  pageCalls(t, []);
  const a = await t.ops.snapshot({ tg: "data-tg-a", prev: "" }, 0);
  assert.equal(a.doc, "DOC-1");
  assert.equal(typeof a.page, "string");
  t.state.doc = "DOC-2";
  assert.equal((await t.ops.snapshot({ tg: "data-tg-b", prev: "data-tg-a" }, 0)).doc, "DOC-2");
});

test("vault_fill answers the id of the document that received the fill", async () => {
  const t = await load();
  const res = await t.ops.vault_fill(argsFor(), 0, cx());
  assert.deepEqual(JSON.parse(JSON.stringify(res)), { ok: true, doc: "DOC-1", filled: ["username", "password"] });
  assert.ok(!JSON.stringify(res).includes(PW));
});

test("vault_fill answers an empty doc when the browser names none", async () => {
  const t = await load();
  t.state.doc = "";
  assert.equal((await t.ops.vault_fill(argsFor(), 0, cx())).doc, "");
});

test("act with a doc that is not the tab's current document refuses and does nothing", async () => {
  const t = await load();
  const acts = [];
  pageCalls(t, acts);
  t.state.doc = "DOC-2";
  await assert.rejects(t.ops.act({ kind: "click", tg: "data-tg-a", tag: "c1", sig: "s", doc: "DOC-1" }, 0),
    (e) => e.user === true && e.changed === true && /changed since it was read, so nothing was done/.test(e.message));
  assert.deepEqual(acts, []);
});

test("act refuses when the document cannot be told (the page named none)", async () => {
  const t = await load();
  const acts = [];
  pageCalls(t, acts);
  t.state.doc = "";
  await assert.rejects(t.ops.act({ kind: "fill", tg: "data-tg-a", tag: "f1", sig: "s", text: "x", doc: "DOC-1" }, 0), /changed since it was read/);
  assert.deepEqual(acts, []);
});

test("act with the matching doc goes ahead (a fill, which does not wait for a page load)", async () => {
  const t = await load();
  const acts = [];
  pageCalls(t, acts);
  await t.ops.act({ kind: "fill", tg: "data-tg-a", tag: "f1", sig: "s", text: "x", doc: "DOC-1" }, 0);
  assert.equal(acts.length, 1);
});

test("act without a doc behaves as before and asks nothing about the document", async () => {
  const t = await load();
  const acts = [];
  pageCalls(t, acts);
  t.state.doc = "DOC-9";
  const names = [];
  const inner = t.ctx.chrome.scripting.executeScript;
  t.ctx.chrome.scripting.executeScript = async (o) => { if (o.args && typeof o.args[1] === "string") names.push(o.args[1]); return inner(o); };
  await t.ops.act({ kind: "fill", tg: "data-tg-a", tag: "f1", sig: "s", text: "x" }, 0);
  await t.ops.act({ kind: "fill", tg: "data-tg-a", tag: "f1", sig: "s", text: "x", doc: 5 }, 0);   // not a string: ignored
  assert.equal(acts.length, 2);
  assert.ok(!names.includes("vault_marked"));
});
