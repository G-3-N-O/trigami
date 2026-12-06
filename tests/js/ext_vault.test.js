"use strict";
/* Build 77 (W4): the extension's vault_fill op and the screenshot guard, run in a vm with a stubbed chrome.*.
   background.js is loaded as a classic service worker would load it (importScripts is stubbed and runs vault_fill.js in the same
   context). The made-up login is the one in tests/js/ext_vault_vector.json, which tests/test_build77_ext.py also opens in Python.
   Run with: node --test tests/js/ext_vault.test.js */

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
const nothingLeaks = (spy, extra = []) => {
  const all = [...spy.fetch, ...spy.storage, ...spy.console, ...spy.idbPut.map(String)].join("\n");
  for (const v of [PW, CODE, ...extra]) assert.ok(!all.includes(v), "a value reached a sink: " + v.slice(0, 3) + "...");
};

test("importScripts loads the shared fill function byte for byte", async () => {
  const t = await load();
  assert.deepEqual(t.spy.imported, ["vault_fill.js"]);
  assert.equal(typeof t.ctx.TRIGAMI_VAULT_FILL, "function");
  const m = /^var TRIGAMI_VAULT_FILL = /m.exec(VF);
  const text = VF.slice(m.index + m[0].length, VF.lastIndexOf("}") + 1);
  assert.equal(t.ctx.TRIGAMI_VAULT_FILL.toString(), text);
  assert.ok("vault_fill" in t.ops);
});

test("the Python test vector opens with the pairing key, the device, this poll's challenge and nonce", async () => {
  const t = await load();
  const got = await t.get("vaultOpen")(cx(), VEC.device, VEC.origin, VEC.part, VEC.enc);
  assert.deepEqual(JSON.parse(JSON.stringify(got)), VEC.plain);
  const open = (c, d, o, p, e) => t.get("vaultOpen")(c, d, o, p, e);
  await assert.rejects(open(cx(), "other-device", VEC.origin, VEC.part, VEC.enc));
  await assert.rejects(open({ challenge: "x" + VEC.challenge, cnonce: VEC.cnonce }, VEC.device, VEC.origin, VEC.part, VEC.enc));
  await assert.rejects(open({ challenge: VEC.challenge, cnonce: "ff" + VEC.cnonce.slice(2) }, VEC.device, VEC.origin, VEC.part, VEC.enc));
  await assert.rejects(open(cx(), VEC.device, "https://evil.example.test", VEC.part, VEC.enc));
  await assert.rejects(open(cx(), VEC.device, VEC.origin, "code", VEC.enc));
  await assert.rejects(open(null, VEC.device, VEC.origin, VEC.part, VEC.enc));
  const raw = Buffer.from(VEC.enc, "base64");
  raw[raw.length - 1] ^= 1;   // the tag
  await assert.rejects(open(cx(), VEC.device, VEC.origin, VEC.part, raw.toString("base64")));
  raw[raw.length - 1] ^= 1;
  raw[14] ^= 1;               // the ciphertext
  await assert.rejects(open(cx(), VEC.device, VEC.origin, VEC.part, raw.toString("base64")));
});

test("vault_fill decrypts and calls executeScript once: frame 0, isolated world, the shared function, persist true", async () => {
  const t = await load();
  const live = [];
  const orig = t.ctx.chrome.scripting.executeScript;
  t.ctx.chrome.scripting.executeScript = async (o) => { if (o.func === t.ctx.TRIGAMI_VAULT_FILL) live.push(o.args); return orig(o); };
  const c = cx();
  const res = await t.ops.vault_fill(argsFor(), 0, c);
  assert.deepEqual(JSON.parse(JSON.stringify(res)), { ok: true, doc: "DOC-1", filled: ["username", "password"] });   // build 78: the filled document's id
  const fills = t.spy.exec.filter((e) => e.func === t.ctx.TRIGAMI_VAULT_FILL);
  assert.equal(fills.length, 1);
  assert.equal(fills[0].target, JSON.stringify({ tabId: 7, frameIds: [0] }));
  assert.equal(fills[0].world, "ISOLATED");
  assert.deepEqual(JSON.parse(fills[0].argsAtCall), [VEC.origin, VEC.part, USER, PW, CODE, true]);
  // nothing but the fill itself ran in the page (no guard call, no files, no other function)
  assert.equal(t.spy.exec.length, 1);
  // overwritten afterwards: the args array and the proof values
  assert.equal(JSON.stringify(live[0].slice(2, 5)), JSON.stringify(["", "", ""]));
  assert.equal(c.challenge + c.cnonce, "");
  assert.ok(!JSON.stringify(res).includes(PW));
  nothingLeaks(t.spy, [USER]);
});

test("values never reach report(), storage, IndexedDB, fetch or the console, also when the page call throws", async () => {
  const t = await load();
  t.state.execFail = true;
  const res = await t.ops.vault_fill(argsFor(), 0, cx());
  assert.deepEqual(JSON.parse(JSON.stringify(res)), { ok: false, reason: "failed" });
  assert.ok(!JSON.stringify(res).includes(PW));
  nothingLeaks(t.spy, [USER]);
  assert.deepEqual(t.spy.idbPut, []);   // IndexedDB is written only when pairing
  assert.ok(!t.spy.storage.join("").includes("filledDocs"));
});

test("a payload that does not open answers failed with wrap_bad and never touches the page", async () => {
  const t = await load();
  const bad = Buffer.from(VEC.enc, "base64");
  bad[20] ^= 1;
  const res = await t.ops.vault_fill(argsFor({ enc: bad.toString("base64") }), 0, cx());
  assert.deepEqual(JSON.parse(JSON.stringify(res)), { ok: false, reason: "failed", wrap_bad: true });
  const res2 = await t.ops.vault_fill(argsFor(), 0, { challenge: "wrong", cnonce: VEC.cnonce });
  assert.equal(res2.wrap_bad, true);
  assert.equal(t.spy.exec.length, 0);
});

test("a tab or origin that is not on the allow list is refused before any decryption or page call", async () => {
  const t = await load({ tabUrl: "https://elsewhere.example.test/" });
  await assert.rejects(t.ops.vault_fill(argsFor(), 0, cx()), /not on a site you allowed/);
  assert.equal(t.spy.exec.length, 0);
  const t2 = await load({ sites: ["elsewhere.example.test"], tabUrl: "https://elsewhere.example.test/" });
  const r = await t2.ops.vault_fill(argsFor(), 0, cx());   // the tab is allowed, the origin the app named is not
  assert.deepEqual(JSON.parse(JSON.stringify(r)), { ok: false, reason: "failed" });
  assert.equal(t2.spy.exec.length, 0);
  const t3 = await load();
  for (const bad of [{ origin: "http://login.example.test" }, { origin: "https://login.example.test/x" }, { part: "evil" }, { enc: 5 }]) {
    const rr = await t3.ops.vault_fill(argsFor(bad), 0, cx());
    assert.equal(rr.ok, false);
  }
  assert.equal(t3.spy.exec.length, 0);
});

test("a reason from the page function is passed on, anything odd reads as failed", async () => {
  const t = await load();
  t.state.fillResult = { ok: false, reason: "no_field" };
  assert.deepEqual(JSON.parse(JSON.stringify(await t.ops.vault_fill(argsFor(), 0, cx()))), { ok: false, reason: "no_field" });
  t.state.fillResult = { ok: false, reason: "Bad Reason " + PW };
  assert.deepEqual(JSON.parse(JSON.stringify(await t.ops.vault_fill(argsFor(), 0, cx()))), { ok: false, reason: "failed" });
  t.state.fillResult = undefined;
  assert.equal((await t.ops.vault_fill(argsFor(), 0, cx())).reason, "failed");
});

test("screenshot: allowed before any fill, refused after a fill on the same document", async () => {
  const t = await load();
  await assert.rejects(t.ops.screenshot({}, 0), /picture could not be taken \(capture-reached\)/);   // got as far as the capture
  assert.equal(t.spy.captured, 1);
  await t.ops.vault_fill(argsFor(), 0, cx());
  await assert.rejects(t.ops.screenshot({}, 0), /a saved sign-in was typed into this page, so a picture of it cannot be taken/);
  assert.equal(t.spy.captured, 1);   // not again
  t.state.doc = "DOC-2";             // a later document in the tab (no marker) may be photographed
  await assert.rejects(t.ops.screenshot({}, 0), /capture-reached/);
  assert.equal(t.spy.captured, 2);
});

test("screenshot: refused when the page has any vault marker, even with no fill remembered", async () => {
  const t = await load();
  t.state.marked = "marked";
  await assert.rejects(t.ops.screenshot({}, 0), /cannot be taken/);
  assert.equal(t.spy.captured, 0);
});

test("screenshot: refused when the marker check cannot run (fail closed), and after a fill whose document is unknown", async () => {
  const t = await load();
  t.state.execFail = true;
  await assert.rejects(t.ops.screenshot({}, 0));
  assert.equal(t.spy.captured, 0);
  const u = await load();
  u.state.doc = "";                        // the browser gave no documentId
  await u.ops.vault_fill(argsFor(), 0, cx());
  await assert.rejects(u.ops.screenshot({}, 0), /cannot be taken/);
  assert.equal(u.spy.captured, 0);
});

test("the poll announces the extension version and passes the poll's own challenge and nonce to the op", async () => {
  assert.ok(BG.includes("version: VERSION_TEXT"));
  assert.ok(BG.includes("meta.challenge = challenge; meta.cnonce = cnonce"));
  assert.ok(BG.includes("await runCommand(r.command, meta)"));
  assert.ok(BG.includes("const data = await fn(cmd.args || {}, gen, ctx)"));
});
