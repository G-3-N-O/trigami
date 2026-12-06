"use strict";
/* Build 82 (item 194): after a click, submit or search the extension watches for a navigation instead of waiting out the 25 second load
   timeout. The harness is the one of build78_ext_doc.test.js (background.js in a vm with a stubbed chrome.*) with a tabs.onUpdated that
   really delivers events. Run with: node --test tests/js/build82_ext_nav.test.js */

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
  const spy = { fetch: [], storage: [], idbPut: [], console: [], exec: [], imported: [], captured: 0, updates: [] };
  const state = {
    sites: opts.sites || [HOST], tabUrl: opts.tabUrl || `https://${HOST}/signin`, doc: "DOC-1", marked: "clear",
    listeners: new Set(), status: "complete", execFail: false, fillResult: { ok: true, filled: ["username", "password"] }, shots: opts.shots !== false,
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
      onCreated: ev(), onRemoved: ev(), onUpdated: { addListener: (f) => state.listeners.add(f), removeListener: (f) => state.listeners.delete(f) },
      get: async (id) => ({ id, url: state.tabUrl, status: state.status }),
      update: async (id, o) => { spy.updates.push(o); if (o && o.url === "about:blank") state.tabUrl = "about:blank"; return {}; },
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

function pageCalls(t) {
  t.ctx.chrome.scripting.executeScript = async (o) => {
    if (o.files) return [{ documentId: t.state.doc }];
    const name = o.args && o.args[1];
    if (name === "act" && t.onAct) t.onAct();
    return [{ documentId: t.state.doc, result: { r: "ok" } }];
  };
}
const emit = (t, id, info) => { const tab = { id, url: t.state.tabUrl, status: t.state.status }; for (const f of [...t.state.listeners]) f(id, info, tab); };
const click = (t) => t.ops.act({ kind: "click", tg: "data-tg-a", tag: "c1", sig: "s" }, 0);

test("a click on a page that does not navigate returns in about two seconds, not 25", async () => {
  const t = await load();
  pageCalls(t);
  const t0 = Date.now();
  await click(t);
  const dt = Date.now() - t0;
  assert.ok(dt >= 1400 && dt < 5000, "took " + dt + " ms");
  assert.equal(t.state.listeners.size, 1);   // only the worker's own permanent listener is left
});

test("a click that starts a load waits for complete, then checks the new address", async () => {
  const t = await load();
  pageCalls(t);
  t.onAct = () => setTimeout(() => { t.state.status = "loading"; emit(t, 7, { status: "loading", url: t.state.tabUrl }); }, 50);
  setTimeout(() => { t.state.status = "complete"; emit(t, 7, { status: "complete" }); }, 1800);   // later than the 1.5 s start window
  const t0 = Date.now();
  await click(t);
  const dt = Date.now() - t0;
  assert.ok(dt >= 1700 && dt < 5000, "took " + dt + " ms");
  assert.equal(t.state.listeners.size, 1);   // only the worker's own permanent listener is left
});

test("a complete that fired before the click is ignored, and a complete that fires before the settle is not missed", async () => {
  const t = await load();
  pageCalls(t);
  t.onAct = () => setTimeout(() => emit(t, 7, { status: "complete" }), 10);   // stale: no load was seen before it
  const t0 = Date.now();
  await click(t);
  assert.ok(Date.now() - t0 >= 1400);
  const t2 = await load();
  pageCalls(t2);
  t2.onAct = () => { t2.state.status = "loading"; emit(t2, 7, { status: "loading" }); t2.state.status = "complete"; emit(t2, 7, { status: "complete" }); };   // fast page: both events before act returns
  const s = Date.now();
  await click(t2);
  assert.ok(Date.now() - s < 1500, "a finished load did not wait for the timeout");
});

test("a click that lands on a site that is not allowed is stopped and the tab cleared", async () => {
  const t = await load();
  pageCalls(t);
  t.onAct = () => setTimeout(() => { t.state.tabUrl = "https://evil.example.test/x"; t.state.status = "loading"; emit(t, 7, { status: "loading", url: t.state.tabUrl }); }, 20);
  setTimeout(() => { t.state.status = "complete"; emit(t, 7, { status: "complete" }); }, 300);
  await assert.rejects(click(t), (e) => e.user === true && /not allowed/.test(e.message));
  assert.ok(t.spy.updates.some((u) => u && u.url === "about:blank"));
  // later ops still refuse the tab
  await assert.rejects(t.ops.snapshot({ tg: "a", prev: "" }, 0), (e) => e.user === true);
  await assert.rejects(click(t), (e) => e.user === true);
});

test("search_box does the same", async () => {
  const t = await load();
  pageCalls(t);
  const t0 = Date.now();
  await t.ops.search_box({ selector: "input", query: "x" }, 0);
  assert.ok(Date.now() - t0 < 5000);
  assert.equal(t.state.listeners.size, 1);   // only the worker's own permanent listener is left
});

test("goto still waits for the load, and a complete that comes right away is not missed", async () => {
  const t = await load();
  pageCalls(t);
  t.ctx.chrome.tabs.update = async (id, o) => { t.state.status = "loading"; emit(t, id, { status: "loading" }); t.state.status = "complete"; emit(t, id, { status: "complete" }); return {}; };
  const t0 = Date.now();
  await t.ops.goto({ url: "https://" + HOST + "/x" }, 0);
  assert.ok(Date.now() - t0 < 4000);
});
