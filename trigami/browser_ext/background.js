// Trigami browser extension - background service worker (Manifest V3).
//
// What this does, and what it cannot do:
//  * It connects OUT to your Trigami app (long poll) only after you paired it with a one-time code AND switched it on.
//  * It proves who it is to Trigami, and checks that the answer comes from Trigami, with a key made at pairing (a non-extractable
//    HMAC key). The key is never sent again. An answer without a valid proof is ignored, so another program that takes over
//    Trigami's address cannot drive this browser.
//  * It works in ONE tab it made itself (its own window, grouped "Trigami"). It never lists, reads or touches your other tabs:
//    there is no "tabs" permission. Each site is a separate host permission that you grant, and the allow list is checked again
//    in this code before every read and every action.
//  * It runs a FIXED set of operations (open, back, read page, click, fill, submit, search box, scroll, screenshot). It never
//    runs code that Trigami sends; the page script is in page.js, in this package.
//  * It never reads or types a password field's value, never exports cookies or storage, and has no access to history,
//    saved passwords or autofill.
//  * The one exception is the fixed vault_fill operation (build 77): Trigami sends a saved sign-in encrypted under a key that only
//    this paired browser and that one poll can make; it is opened here, typed by vault_fill.js into the top frame of the Trigami tab
//    (isolated world, a site you allowed, exact address), and the values are overwritten right after. They are never stored,
//    logged or reported, and a page that received them is never photographed.
'use strict';

importScripts('vault_fill.js');   // defines TRIGAMI_VAULT_FILL (byte-identical to the copy the app runs over CDP)

const MANIFEST = chrome.runtime.getManifest();
const VERSION_TEXT = MANIFEST.version_name || MANIFEST.version;
const REALM = 'trigami-ext-v1';
const ASK_TIMEOUT_MS = 110000;
const SETTLE_MS = 600;
const SETTLE_AFTER_ACT_MS = 400;
const LOAD_TIMEOUT_MS = 25000;
const NAV_START_MS = 1500;   // build 82: after a click or submit, how long to watch for a navigation to start before deciding there is none
const MAX_AUTH_FAILS = 5;
const enc = new TextEncoder();

let running = false;     // the poll loop is going
let busy = false;        // a command is being done now
let epoch = null;        // Trigami's stop counter (it goes up when someone presses Stop); kept in session storage across worker restarts
let stopGen = 0;         // goes up on every Stop: a command that started earlier notices between its steps and ends
let keepTimer = null;
let currentCancel = null;
let challenges = [];     // single-use challenges Trigami handed out in its last answers
const pendingAsk = new Map(); // id -> {finish, winId}
const filledDocs = new Map(); // tabId -> documentId of the document that received a vault fill ('' = not known): service-worker memory only, never stored
const FILLED_PICTURE_REFUSAL = 'a saved sign-in was typed into this page, so a picture of it cannot be taken. Read the page text, or look at the next page after the sign-in';

// ---- storage -------------------------------------------------------------------------------------------------------
async function getCfg() {
  const r = await chrome.storage.local.get(['cfg', 'sites']);
  return { cfg: r.cfg || null, sites: Array.isArray(r.sites) ? r.sites : [] };
}
async function setCfg(patch) {
  const { cfg } = await getCfg();
  await chrome.storage.local.set({ cfg: Object.assign({}, cfg || {}, patch) });
}
async function setStatus(text, kind) {
  await chrome.storage.session.set({ status: { text, kind: kind || 'info', at: Date.now() } });
  try {
    if (kind === 'busy') { await chrome.action.setBadgeText({ text: 'AI' }); await chrome.action.setBadgeBackgroundColor({ color: '#c2410c' }); }
    else if (kind === 'ok') { await chrome.action.setBadgeText({ text: 'ON' }); await chrome.action.setBadgeBackgroundColor({ color: '#15803d' }); }
    else { await chrome.action.setBadgeText({ text: '' }); }
  } catch (e) { /* no badge support */ }
}

// ---- the pairing key: a non-extractable HMAC key kept in IndexedDB (the raw bytes are dropped after import) ------
function idb() {
  return new Promise((res, rej) => {
    const r = indexedDB.open('trigami', 1);
    r.onupgradeneeded = () => r.result.createObjectStore('kv');
    r.onsuccess = () => res(r.result);
    r.onerror = () => rej(r.error);
  });
}
async function idbGet(k) {
  const db = await idb();
  return new Promise((res, rej) => { const q = db.transaction('kv').objectStore('kv').get(k); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
}
async function idbSet(k, v) {
  const db = await idb();
  return new Promise((res, rej) => { const t = db.transaction('kv', 'readwrite'); t.objectStore('kv').put(v, k); t.oncomplete = () => res(); t.onerror = () => rej(t.error); });
}
async function idbDel(k) {
  const db = await idb();
  return new Promise((res, rej) => { const t = db.transaction('kv', 'readwrite'); t.objectStore('kv').delete(k); t.oncomplete = () => res(); t.onerror = () => rej(t.error); });
}
const hexToBytes = (h) => Uint8Array.from(h.match(/../g) || [], (b) => parseInt(b, 16));
const bytesToHex = (b) => Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
const randomHex = (n) => bytesToHex(crypto.getRandomValues(new Uint8Array(n)));
async function sha256Hex(bytes) { return bytesToHex(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))); }
async function hmacHex(key, msg) { return bytesToHex(new Uint8Array(await crypto.subtle.sign('HMAC', key, enc.encode(msg)))); }

// ---- talking to Trigami --------------------------------------------------------------------------------------------
function authErr(message) { const e = new Error(message); e.auth = true; return e; }

// Plain http is for this computer only; anything else must be https.
function okServer(server) {
  try {
    const u = new URL(server);
    if (u.protocol === 'https:') return true;
    return u.protocol === 'http:' && (u.hostname === '127.0.0.1' || u.hostname === 'localhost' || u.hostname === '[::1]');
  } catch (e) { return false; }
}

async function plainPost(server, path, obj) {
  if (!okServer(server)) throw authErr('Trigami must be at an https address, or on this computer.');
  const res = await fetch(server + path, { method: 'POST', credentials: 'omit', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(obj || {}) });
  let data = null;
  try { data = await res.json(); } catch (e) { /* not json */ }
  return { status: res.status, data };
}

async function nextChallenge(cfg) {
  if (challenges.length) return challenges.pop();
  const r = await plainPost(cfg.server, '/api/ext/hello', { device: cfg.device });
  if (!r.data || !r.data.challenge) throw authErr((r.data && r.data.error) || 'Trigami did not give a challenge');
  return r.data.challenge;
}

// A signed call. Nothing from the answer is used unless its MAC (over OUR nonce, the status and the exact bytes) is valid.
async function api(path, obj, signal, retry = true, meta = null) {
  const { cfg } = await getCfg();
  const key = await idbGet('key');
  if (!cfg || !cfg.server || !cfg.device || !key) throw authErr('not paired');
  if (!okServer(cfg.server)) throw authErr('Trigami must be at an https address, or on this computer.');
  const bodyText = JSON.stringify(obj || {});
  const challenge = await nextChallenge(cfg);
  const cnonce = randomHex(16);
  if (meta) { meta.challenge = challenge; meta.cnonce = cnonce; }   // the poll's own proof values: the key of a vault_fill payload comes from them
  const mac = await hmacHex(key, [REALM, 'req', cfg.device, challenge, cnonce, 'POST', path, await sha256Hex(enc.encode(bodyText))].join('|'));
  // credentials: omit, so an open Trigami window in this browser can never lend this call its own session cookie
  const res = await fetch(cfg.server + path, { method: 'POST', credentials: 'omit', cache: 'no-store', signal, body: bodyText,
    headers: { 'Content-Type': 'application/json', 'X-Trigami-Device': cfg.device, 'X-Trigami-Challenge': challenge, 'X-Trigami-Nonce': cnonce, 'X-Trigami-Mac': mac } });
  const text = await res.text();
  const theirs = res.headers.get('X-Trigami-Mac') || '';
  if (!/^[0-9a-f]{64}$/.test(theirs)) {
    // Unsigned: never acted on. An unsigned 401 may carry a fresh challenge (the app restarted): retry once with it.
    let d = null;
    try { d = JSON.parse(text); } catch (e) { /* not json */ }
    if (retry && res.status === 401 && d && typeof d.challenge === 'string') { challenges = [d.challenge]; return api(path, obj, signal, false, meta); }
    throw authErr('Trigami did not prove who it is (answer ' + res.status + ').');
  }
  const ok = await crypto.subtle.verify('HMAC', key, hexToBytes(theirs), enc.encode([REALM, 'resp', cfg.device, cnonce, String(res.status), await sha256Hex(enc.encode(text))].join('|')));
  if (!ok) throw authErr('The answer was not signed by your Trigami. Nothing was done.');
  const data = JSON.parse(text);
  if (typeof data.next_challenge === 'string') { challenges.push(data.next_challenge); if (challenges.length > 8) challenges.shift(); }
  if (!res.ok) { const err = new Error(data.error || ('Trigami answered ' + res.status)); err.status = res.status; throw err; }
  return data;
}
function report(kind, site, note) {
  api('/api/ext/event', { kind, site: site || '', note: note || '' }).catch(() => {});
}

// ---- site allow list -----------------------------------------------------------------------------------------------
// An entry is one exact host ("news.example.com") or, only when the person chose the whole domain, "*.example.com".
function hostOf(url) { try { return new URL(url).hostname.toLowerCase(); } catch (e) { return ''; } }
function matches(host, entry) { return entry.startsWith('*.') ? (host === entry.slice(2) || host.endsWith(entry.slice(1))) : host === entry; }
async function isAllowed(host) {
  const { sites } = await getCfg();
  return !!host && sites.some((s) => matches(host, s));
}
function originsFor(entry) { return entry.startsWith('*.') ? ['*://*.' + entry.slice(2) + '/*', '*://' + entry.slice(2) + '/*'] : ['*://' + entry + '/*']; }
function privateHost(h) {
  if (!h || h === 'localhost' || h.endsWith('.localhost') || h.endsWith('.local') || h.endsWith('.internal') || h.endsWith('.lan') || h.endsWith('.home.arpa')) return true;
  if (h.includes(':') || h.startsWith('[')) return true; // IPv6 literals are not opened
  const m = h.match(/^(\d+)\.(\d+)\.(\d+)\.(\d+)$/);
  if (m) {
    const a = +m[1], b = +m[2];
    return a === 0 || a === 10 || a === 127 || (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 100 && b >= 64 && b <= 127);
  }
  return !h.includes('.');
}
function userErr(message, extra) { const e = new Error(message); e.user = true; Object.assign(e, extra || {}); return e; }
function alive(gen) { if (gen !== stopGen) throw userErr('Stopped.'); }

function askSite(host) {
  return new Promise(async (resolve) => {
    const id = crypto.randomUUID();
    let winId = null;
    const finish = (ok) => { if (pendingAsk.delete(id)) { if (winId != null) chrome.windows.remove(winId).catch(() => {}); resolve(ok); } };
    pendingAsk.set(id, { finish, get winId() { return winId; } });
    setTimeout(() => finish(false), ASK_TIMEOUT_MS);
    try {
      const w = await chrome.windows.create({ url: chrome.runtime.getURL('allow.html') + '?id=' + id + '&host=' + encodeURIComponent(host),
                                              type: 'popup', width: 520, height: 400, focused: true });
      winId = w.id;
    } catch (e) { finish(false); }
  });
}
chrome.windows.onRemoved.addListener((closed) => {
  for (const [, p] of pendingAsk) { if (p.winId === closed) p.finish(false); }
});

async function ensureSite(host, gen) {
  if (await isAllowed(host)) return;
  await setStatus('Waiting for you to allow ' + host, 'busy');
  const ok = await askSite(host);
  alive(gen);
  if (!ok) { report('site_denied', host, 'not allowed or no answer'); throw userErr('The person did not allow Trigami to browse ' + host + ' in this browser (or did not answer). Ask them to allow the site in the extension, then try again.'); }
  report('site_allowed', host, '');
}

// ---- the Trigami tab -----------------------------------------------------------------------------------------------
async function ourTab(create) {
  const s = await chrome.storage.session.get(['tab']);
  if (s.tab) {
    try { const t = await chrome.tabs.get(s.tab.tabId); if (t) return s.tab; } catch (e) { /* closed */ }
  }
  if (!create) return null;
  const w = await chrome.windows.create({ url: 'about:blank', type: 'normal', focused: false, width: 1280, height: 900 });
  const tabId = w.tabs[0].id;
  try {
    const gid = await chrome.tabs.group({ tabIds: [tabId], createProperties: { windowId: w.id } });
    await chrome.tabGroups.update(gid, { title: 'Trigami', color: 'purple', collapsed: false });
  } catch (e) { /* tab groups are not available in every Chromium browser: the separate window still keeps it apart */ }
  const tab = { tabId, windowId: w.id };
  await chrome.storage.session.set({ tab });
  return tab;
}
chrome.tabs.onCreated.addListener(async (t) => {
  // a page in the Trigami tab that opens another tab or popup: close it, so the work stays in the one tab
  const s = await chrome.storage.session.get(['tab']);
  if (s.tab && t.openerTabId === s.tab.tabId) { chrome.tabs.remove(t.id).catch(() => {}); report('blocked', '', 'closed a popup opened by the Trigami tab'); }
});
chrome.tabs.onUpdated.addListener((id, info) => {
  if (info.status === 'loading' && filledDocs.get(id) === '') filledDocs.delete(id);   // a fill whose document is not known ends with the next load
});
chrome.tabs.onRemoved.addListener(async (id) => {
  filledDocs.delete(id);
  const s = await chrome.storage.session.get(['tab']);
  if (s.tab && s.tab.tabId === id) await chrome.storage.session.remove('tab');
});

// Build 82 (item 194). Watches ONE tab for a navigation, from before an action until it has settled. The listener is attached BEFORE the
// action, so an early event is not missed. settled(startMs): wait up to startMs for a load to start (tab status "loading", or the address
// changing); if one started, wait for "complete" (at most LOAD_TIMEOUT_MS); if none started, return at once. A "complete" that arrives
// with no load seen before it is stale and ignored. The caller runs placeCheck AFTER settled(), and every later op checks the tab's
// address again (requireAllowedTab, and the guard inside the page), so a move that commits after the watch ended is still refused.
function watchNav(tabId) {
  const w = { started: false, completed: false, wake: null, off: false };
  const ping = () => { const f = w.wake; w.wake = null; if (f) f(); };
  const onUp = (id, info, t) => {
    if (id !== tabId) return;
    if (info.status === 'loading') { w.started = true; w.completed = false; }
    else if (info.status === 'complete') { if (w.started) w.completed = true; }
    else if (info.url) { w.started = true; if (t && t.status === 'complete') w.completed = true; }   // an address change with no load (a script moved the page)
    ping();
  };
  chrome.tabs.onUpdated.addListener(onUp);
  w.stop = () => { if (!w.off) { w.off = true; try { chrome.tabs.onUpdated.removeListener(onUp); } catch (e) { /* ignore */ } } };
  // looks at the tab itself, for a state change whose event was not seen
  const poll = async () => {
    const seen = w.started;   // review: a "complete" read now only counts for a load that had started before the read was asked
    try {
      const t = await chrome.tabs.get(tabId);
      if (t && t.status === 'loading') { w.started = true; w.completed = false; }
      else if (t && t.status === 'complete' && seen && w.started) w.completed = true;
    } catch (e) { /* the tab is gone */ }
  };
  const until = async (pred, ms) => {
    const end = Date.now() + ms;
    while (!pred()) {
      const left = end - Date.now();
      if (left <= 0) return;
      await new Promise((r) => { w.wake = r; setTimeout(r, Math.min(300, left)); });
      await poll();
    }
  };
  w.settled = async (startMs) => {
    // review: one deadline for the whole wait: a short start window plus one load, or at most LOAD_TIMEOUT_MS when the start
    // window is itself that long (goto, back), never the two added together
    const end = Date.now() + (startMs >= LOAD_TIMEOUT_MS ? LOAD_TIMEOUT_MS : startMs + LOAD_TIMEOUT_MS);
    try {
      await poll();
      if (!w.started) await until(() => w.started, Math.min(startMs, end - Date.now()));
      if (w.started && !w.completed) await until(() => w.completed, end - Date.now());
    } finally { w.stop(); }
  };
  return w;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Where the Trigami tab is now, as far as this extension may know. The allow list is checked here, in code, whatever the
// browser would let the extension read (with the screenshot switch on it holds access to all sites).
async function tabHost(tabId) {
  const t = await chrome.tabs.get(tabId);
  return t.url ? hostOf(t.url) : '';
}
async function placeCheck(tab) {
  const host = await tabHost(tab.tabId);
  if (!host || !(await isAllowed(host))) {
    try { await chrome.tabs.update(tab.tabId, { url: 'about:blank' }); } catch (e) { /* ignore */ }
    report('blocked', host, 'the Trigami tab went to a site that is not allowed');
    throw userErr('The page moved to a site you have not allowed in the extension, so Trigami stopped there and the tab was cleared. Open the address you want directly (the extension asks once for each new site).');
  }
}
async function requireAllowedTab(tabId) {
  const host = await tabHost(tabId);
  if (!host || !(await isAllowed(host))) throw userErr('The Trigami tab is not on a site you allowed, so nothing was read or done.');
}

// The ONE place a script runs in a page. The allow list is checked here (the tab's address), and AGAIN inside the page by the
// injected guard (location.hostname against the same list), so a tab that moved between the check and the injection returns
// nothing. What runs is always a named function of page.js, never code passed in.
const GUARD = (allowed, name, args) => {
  const h = location.hostname.toLowerCase();
  const ok = allowed.some((e) => (e.startsWith('*.') ? (h === e.slice(2) || h.endsWith(e.slice(1))) : h === e));
  if (!ok || !globalThis.__trigamiPage || typeof globalThis.__trigamiPage[name] !== 'function') return { denied: true };
  return { r: globalThis.__trigamiPage[name].apply(null, args) };
};
async function pageCall(tabId, name, args, info) {
  await requireAllowedTab(tabId);
  const { sites } = await getCfg();
  const res = await chrome.scripting.executeScript({ target: { tabId }, func: GUARD, args: [sites, name, args || []] });
  const v = res && res[0] ? res[0].result : undefined;
  if (info && res && res[0]) info.documentId = res[0].documentId || '';
  if (!v || v.denied) throw userErr('The Trigami tab is not on a site you allowed, so nothing was read or done.');
  return v.r;
}
async function withPage(tab) {
  await placeCheck(tab);
  try { await chrome.scripting.executeScript({ target: { tabId: tab.tabId }, files: ['page.js'] }); }
  catch (e) { throw userErr('The extension could not read this page (' + (e.message || 'blocked') + ').'); }
}

async function banner(tab, on) {
  try { await pageCall(tab.tabId, 'banner', [on]); } catch (e) { /* the page may not allow it, or is not an allowed site */ }
}

// ---- the operations ------------------------------------------------------------------------------------------------
function validUrl(raw) {
  let u;
  try { u = new URL(String(raw)); } catch (e) { throw userErr('That is not a web address.'); }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') throw userErr('Only http and https addresses are opened.');
  if (u.username || u.password) throw userErr('Addresses with a name or password in them are not opened.');
  const host = u.hostname.toLowerCase();
  if (privateHost(host)) throw userErr('Only public web pages are opened (not this computer or your local network).');
  return { url: u.href, host };
}

// Trigami reads at most 60,000 characters of a page and 80 links; a larger page would be refused on the way (1 MB limit).
async function capPage(raw) {
  let page;
  try { page = JSON.parse(raw); } catch (e) { throw userErr('the page could not be read'); }
  if (!(await isAllowed(hostOf(String(page.url || ''))))) throw userErr('The page is on a site you have not allowed, so nothing from it was sent to Trigami.');
  page.text = String(page.text || '').slice(0, 60000);
  page.title = String(page.title || '').slice(0, 300);
  for (const k of ['links', 'fields', 'controls', 'forms']) page[k] = Array.isArray(page[k]) ? page[k].slice(0, k === 'links' ? 400 : 100) : [];
  page.links = page.links.map((l) => ({ href: String(l.href || '').slice(0, 500), text: String(l.text || '').slice(0, 120), sig: l.sig }));
  return JSON.stringify(page);
}

// A picture is refused when this worker remembers a fill on the tab's current document, or the page carries a vault marker
// (checked by the fixed page.js function vault_marked, never by code from the app). Any doubt (the check fails, the page
// is not answered, the document cannot be told apart) is a refusal.
async function vaultPictureGuard(tab) {
  const info = {};
  let mark = null;
  try { mark = await pageCall(tab.tabId, 'vault_marked', [], info); } catch (e) { mark = null; }
  const mem = filledDocs.get(tab.tabId);
  const sameDoc = mem !== undefined && (mem === '' || !info.documentId || mem === info.documentId);
  if (mark !== 'clear' || sameDoc) throw userErr(FILLED_PICTURE_REFUSAL);
}

const b64ToBytes = (t) => Uint8Array.from(atob(t), (c) => c.charCodeAt(0));

// Opens the encrypted login of ONE vault_fill command. Key: HMAC-SHA256(pairing key, "trigami-vault-wrap|device|challenge|cnonce")
// of the poll that delivered the command, used as an AES-256-GCM key; additional data origin|part|device. The pairing key stays
// non-extractable (it can sign). Throws on anything wrong; the caller answers only a reason.
async function vaultOpen(ctx, device, origin, part, encText) {
  const key = await idbGet('key');
  if (!key || !device || !ctx || !ctx.challenge || !ctx.cnonce) throw new Error('wrap');
  const raw = new Uint8Array(await crypto.subtle.sign('HMAC', key, enc.encode(['trigami-vault-wrap', device, ctx.challenge, ctx.cnonce].join('|'))));
  const aes = await crypto.subtle.importKey('raw', raw, { name: 'AES-GCM' }, false, ['decrypt']);
  raw.fill(0);
  const bytes = b64ToBytes(encText);
  const plain = new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: bytes.subarray(0, 12), additionalData: enc.encode([origin, part, device].join('|')) }, aes, bytes.subarray(12)));
  let obj;
  try { obj = JSON.parse(new TextDecoder().decode(plain)); } finally { plain.fill(0); }
  if (!obj || typeof obj.username !== 'string' || typeof obj.password !== 'string' || typeof obj.code !== 'string') throw new Error('wrap');
  return obj;
}

const OPS = {
  async hello() { return { version: VERSION_TEXT }; },

  async goto(args, gen) {
    const { url, host } = validUrl(args.url);
    await ensureSite(host, gen);
    const tab = await ourTab(true);
    alive(gen);
    const nav = watchNav(tab.tabId);   // attached before the navigation starts, so a fast "complete" is not missed
    try { await chrome.tabs.update(tab.tabId, { url, active: true }); } catch (e) { nav.stop(); throw e; }
    await nav.settled(LOAD_TIMEOUT_MS);
    alive(gen);
    await sleep(SETTLE_MS);
    alive(gen);
    await withPage(tab);
    await banner(tab, true);
    return {};
  },

  async back(args, gen) {
    const tab = await ourTab(false);
    if (!tab) throw userErr('There is no Trigami tab open yet.');
    await withPage(tab);
    alive(gen);
    const nav = watchNav(tab.tabId);
    try { await chrome.tabs.goBack(tab.tabId); } catch (e) { nav.stop(); throw userErr('There is no earlier page.'); }
    await nav.settled(LOAD_TIMEOUT_MS);
    alive(gen);
    await sleep(SETTLE_MS);
    await withPage(tab);
    await banner(tab, true);
    return {};
  },

  async snapshot(args, gen) {
    const tab = await ourTab(false);
    if (!tab) throw userErr('There is no Trigami tab open yet.');
    await withPage(tab);
    alive(gen);
    const info = {};
    const raw = await pageCall(tab.tabId, 'snapshot', [String(args.tg || ''), String(args.prev || '')], info);
    await banner(tab, true);
    // build 78: the id of the document that was read, so Trigami can tell a click on that very document from one on a later page
    return { page: await capPage(raw), doc: String(info.documentId || '') };
  },

  async act(args, gen) {
    const tab = await ourTab(false);
    if (!tab) throw userErr('There is no Trigami tab open yet.');
    await withPage(tab);
    alive(gen);
    const kind = args.kind;
    if (!['click', 'fill', 'submit'].includes(kind)) throw userErr('Unknown action.');
    if (typeof args.doc === 'string' && args.doc) {
      // build 78: Trigami read this very document (args.doc); if the tab shows another one now, nothing is done
      const cur = {};
      await pageCall(tab.tabId, 'vault_marked', [], cur);
      if (!cur.documentId || cur.documentId !== args.doc) throw userErr('the page changed since it was read, so nothing was done', { changed: true });
    }
    const nav = kind === 'fill' ? null : watchNav(tab.tabId);   // build 82: watching starts before the click, ends when the page has settled
    try {
      const got = await pageCall(tab.tabId, 'act', [String(args.tg), String(args.tag), String(args.sig), kind, String(args.text == null ? '' : args.text)]);
      if (got === 'changed') throw userErr('the page changed since it was read, so nothing was done', { changed: true });
      if (got === 'missing') throw userErr('that button, link or field is no longer on the page, so nothing was done', { changed: true });
      if (got === 'password') throw userErr('Trigami never types into a password field in your own browser. The person signs in themselves.');
      if (got === 'nooption') throw userErr('that choice is not one of the options of the list');
      if (got === 'file') throw userErr('file upload fields are not supported');
      if (got === 'noform') throw userErr('that field or button is not in a form');
      if (got !== 'ok') throw userErr('the field could not be filled in');
      if (nav) {
        await nav.settled(NAV_START_MS);
        alive(gen);
        await sleep(SETTLE_AFTER_ACT_MS);
        await placeCheck(tab); // a click or submit may have moved the tab to a site that is not allowed
        await banner(tab, true);
      }
    } finally { if (nav) nav.stop(); }
    return {};
  },

  async search_box(args, gen) {
    const tab = await ourTab(false);
    if (!tab) throw userErr('There is no Trigami tab open yet.');
    await withPage(tab);
    alive(gen);
    const nav = watchNav(tab.tabId);
    try {
      const got = await pageCall(tab.tabId, 'search_box', [String(args.selector), String(args.query)]);
      if (got !== 'ok') throw userErr('the search page has no search box this tool can use');
      await nav.settled(NAV_START_MS);
      alive(gen);
      await sleep(SETTLE_AFTER_ACT_MS);
      await placeCheck(tab);
      await banner(tab, true);
    } finally { nav.stop(); }
    return {};
  },

  async scroll(args, gen) {
    const tab = await ourTab(false);
    if (!tab) throw userErr('There is no Trigami tab open yet.');
    await withPage(tab);
    alive(gen);
    await pageCall(tab.tabId, 'scroll', [args.direction === 'up' ? 'up' : 'down']);
    return {};
  },

  async screenshot(args, gen) {
    const { cfg } = await getCfg();
    if (!cfg || !cfg.shots) throw userErr('Screenshots are switched off in the Trigami extension (it is a separate switch, because the browser needs access to all sites for it). The text of the page was read instead.');
    const tab = await ourTab(false);
    if (!tab) throw userErr('There is no Trigami tab open yet.');
    await withPage(tab);   // the allow list is checked here, before any picture of the page is taken
    alive(gen);
    try { await chrome.tabs.update(tab.tabId, { active: true }); } catch (e) { /* ignore */ }
    await placeCheck(tab);
    await vaultPictureGuard(tab);   // build 77: never a picture of a document that received a saved sign-in (fails closed)
    let dataUrl;
    try { dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, { format: 'png' }); }
    catch (e) { throw userErr('The picture could not be taken (' + String(e && e.message || e).slice(0, 120) + '). The text of the page was read instead.'); }
    await placeCheck(tab);   // the tab may have moved while the picture was taken: if it is not on an allowed site now, the picture is dropped
    const blob = await (await fetch(dataUrl)).blob();
    const bmp = await createImageBitmap(blob);
    let scale = Math.min(1, 1100 / bmp.width);
    for (let i = 0; i < 4; i++) {
      const w = Math.max(1, Math.round(bmp.width * scale)), h = Math.max(1, Math.round(bmp.height * scale));
      const canvas = new OffscreenCanvas(w, h);
      canvas.getContext('2d').drawImage(bmp, 0, 0, w, h);
      const out = await canvas.convertToBlob({ type: 'image/png' });
      if (out.size <= 600000 || i === 3) {
        const buf = new Uint8Array(await out.arrayBuffer());
        let bin = '';
        for (let j = 0; j < buf.length; j += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(j, j + 0x8000));
        return { png: btoa(bin), width: w, height: h };
      }
      scale *= 0.7;
    }
    throw userErr('The picture is too large.');
  },

  // Types a saved login (sent encrypted by Trigami) into the top frame of the Trigami tab. Answers only {ok, filled} or a reason;
  // the values never reach report(), storage, IndexedDB or the console, and are overwritten when the call is over.
  async vault_fill(args, gen, ctx) {
    let vals = null;
    let callArgs = null;
    try {
      const tab = await ourTab(false);
      if (!tab) throw userErr('There is no Trigami tab open yet.');
      await requireAllowedTab(tab.tabId);
      const origin = String(args.origin || ''), part = String(args.part || '');
      if (!/^https:\/\/[a-z0-9.-]+$/.test(origin) || (part !== 'sign_in' && part !== 'code') || typeof args.enc !== 'string') return { ok: false, reason: 'failed' };
      if (!(await isAllowed(hostOf(origin)))) return { ok: false, reason: 'failed' };
      const { cfg } = await getCfg();
      try { vals = await vaultOpen(ctx, cfg && cfg.device, origin, part, args.enc); }
      catch (e) { return { ok: false, reason: 'failed', wrap_bad: true }; }
      alive(gen);
      filledDocs.set(tab.tabId, '');   // before the call: even a half-done fill counts, and a throw leaves the tab marked
      callArgs = [origin, part, vals.username, vals.password, vals.code, true];
      const res = await chrome.scripting.executeScript({ target: { tabId: tab.tabId, frameIds: [0] }, world: 'ISOLATED', func: TRIGAMI_VAULT_FILL, args: callArgs });
      const r = res && res[0];
      if (r && r.documentId) filledDocs.set(tab.tabId, r.documentId);
      const v = r ? r.result : null;
      if (v && v.ok === true) return { ok: true, doc: (r && r.documentId) || '', filled: (Array.isArray(v.filled) ? v.filled : []).filter((x) => x === 'username' || x === 'password' || x === 'code').slice(0, 3) };
      return { ok: false, reason: v && typeof v.reason === 'string' && /^[a-z_]{1,20}$/.test(v.reason) ? v.reason : 'failed' };
    } catch (e) {
      if (e && e.user) throw e;   // our own sentences only (Stopped, no tab, tab not allowed): no value is ever in them
      return { ok: false, reason: 'failed' };   // anything else is not described: a parser or browser message could quote a value
    } finally {
      if (callArgs) callArgs.fill('');
      if (vals) { vals.username = ''; vals.password = ''; vals.code = ''; }
      vals = null;
      callArgs = null;
      if (ctx) { ctx.challenge = ''; ctx.cnonce = ''; }
    }
  },

  async release() {
    const tab = await ourTab(false);
    if (tab) await banner(tab, false);
    return {};
  },
};

// While a command runs, a second signed call waits for Trigami's stop counter to change, so Stop pressed in Trigami (or from
// a window of another browser) reaches a command in flight: it ends between its steps and any open allow-site window closes.
async function watchWhileBusy(gen) {
  while (busy && gen === stopGen && epoch !== null) {
    try {
      const r = await api('/api/ext/watch', { epoch });
      if (typeof r.epoch === 'number' && r.epoch !== epoch) {
        epoch = r.epoch;
        await chrome.storage.session.set({ epoch });
        await stopAll(false);
        return;
      }
    } catch (e) {
      if (e && e.auth) return;
      await sleep(1500);
    }
  }
}

async function runCommand(cmd, ctx) {
  busy = true;
  const gen = stopGen;
  await setStatus('Trigami is browsing', 'busy');
  watchWhileBusy(gen);
  let result;
  try {
    const fn = OPS[cmd.op];
    if (!fn) throw userErr('unknown operation');
    const data = await fn(cmd.args || {}, gen, ctx);
    alive(gen);
    result = { ok: true, data: data || {} };
  } catch (e) {
    result = { ok: false, error: String(e && e.message || e).slice(0, 300), changed: !!(e && e.changed) };
  } finally {
    busy = false;
  }
  try {
    await api('/api/ext/result', { id: cmd.id, result });
  } catch (e) {
    if (e && e.auth) throw e;
    // too large or refused: say so in a small result, so Trigami does not wait for the full time
    await api('/api/ext/result', { id: cmd.id, result: { ok: false, error: 'the result could not be sent to Trigami (' + String(e && e.message || e).slice(0, 120) + ')' } }).catch(() => {});
  }
  await setStatus('Connected to Trigami', 'ok');
}

// ---- stop ----------------------------------------------------------------------------------------------------------
async function stopAll(tellTrigami) {
  stopGen += 1;                                   // a command in flight ends at its next step
  for (const [, p] of pendingAsk) p.finish(false); // ... and an open "allow this site" window closes
  if (currentCancel) currentCancel.abort();
  const tab = await ourTab(false);
  if (tab) await banner(tab, false);
  busy = false;
  if (tellTrigami) {
    // the person's own Stop (popup or banner): tell Trigami, which ends the run's browsing and writes the audit row
    try { const r = await api('/api/ext/stop', {}); epoch = r.epoch; await chrome.storage.session.set({ epoch }); } catch (e) { /* offline */ }
  }
  const { cfg } = await getCfg();
  await setStatus(cfg && cfg.enabled ? 'Stopped. Connected to Trigami' : 'Switched off', cfg && cfg.enabled ? 'ok' : 'info');
}

// ---- the poll loop ---------------------------------------------------------------------------------------------------
async function loop() {
  if (running) return;
  running = true;
  const saved = await chrome.storage.session.get(['epoch']);
  epoch = typeof saved.epoch === 'number' ? saved.epoch : null;
  keepTimer = setInterval(() => { chrome.runtime.getPlatformInfo(() => {}); }, 15000); // an extension API call keeps the worker awake
  let fails = 0, authFails = 0;
  try {
    while (true) {
      const { cfg, sites } = await getCfg();
      if (!cfg || !cfg.device) { await setStatus('Not paired', 'info'); break; }
      if (!cfg.enabled) { await setStatus('Switched off', 'info'); break; }
      currentCancel = new AbortController();
      try {
        const meta = {};
        const r = await api('/api/ext/poll', { state: { sites, active: busy, paused: false, version: VERSION_TEXT } }, currentCancel.signal, true, meta);
        fails = 0; authFails = 0;
        if (typeof r.epoch === 'number' && r.epoch !== epoch) {
          // Trigami's stop counter moved (Stop was pressed in Trigami, or Trigami restarted). The first poll after this worker
          // woke up only learns the number; a change after that halts whatever is going on here.
          const first = epoch === null;
          epoch = r.epoch;
          await chrome.storage.session.set({ epoch });
          if (!first) await stopAll(false);
        }
        await setStatus(r.enabled ? 'Connected to Trigami' : 'Connected, but browsers are switched off in Trigami (Settings > Connections)', r.enabled ? 'ok' : 'info');
        if (r.command && r.enabled) await runCommand(r.command, meta);
      } catch (e) {
        if (e && e.name === 'AbortError') continue;
        if (e && e.auth) {
          // The answer was not from our Trigami (or no proof at all). Nothing was done. The key is NOT deleted for this.
          authFails += 1;
          if (authFails >= MAX_AUTH_FAILS) {
            await setCfg({ enabled: false });   // stays off (the wake-up alarm must not retry for ever) until the person switches it on again
            await setStatus('Cannot verify that this is your Trigami (' + String(e.message).slice(0, 120) + '). Stopped and switched off. Open Trigami to check its address, then switch the extension on again, or disconnect and pair again.', 'info');
            break;
          }
          await sleep(2000 * authFails);
          continue;
        }
        fails += 1;
        await setStatus(e && e.status === 403 ? String(e.message) : 'Cannot reach Trigami. Is it running?', 'info');
        await sleep(Math.min(15000, 2000 * fails));
      }
    }
  } finally {
    clearInterval(keepTimer);
    running = false;
  }
}

// ---- messages from the popup and the allow page -------------------------------------------------------------------
async function addSite(entry) {
  const { sites } = await getCfg();
  if (entry && !sites.includes(entry)) await chrome.storage.local.set({ sites: sites.concat([entry]).slice(0, 200) });
}
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  (async () => {
    if (sender.id !== chrome.runtime.id) return reply({ ok: false });
    switch (msg && msg.type) {
      case 'pair': {
        const server = String(msg.server || '').replace(/\/+$/, '');
        if (!okServer(server)) return reply({ ok: false, error: 'Use an https address, or http://127.0.0.1:PORT for a Trigami on this computer.' });
        const r = await plainPost(server, '/api/ext/pair', { code: String(msg.code || ''), name: String(msg.name || ''), browser: String(msg.browser || ''), version: VERSION_TEXT });
        if (r.status !== 200 || !r.data || !/^[0-9a-f]{64}$/.test(r.data.key || '') || !r.data.device) return reply({ ok: false, error: (r.data && r.data.error) || ('Trigami answered ' + r.status) });
        // the key becomes a non-extractable CryptoKey; the raw bytes are not kept anywhere
        await idbSet('key', await crypto.subtle.importKey('raw', hexToBytes(r.data.key), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign', 'verify']));
        challenges = typeof r.data.challenge === 'string' ? [r.data.challenge] : [];
        await chrome.storage.local.set({ cfg: { server, device: r.data.device, name: String(msg.name || ''), enabled: true, shots: false } });
        // build 52: pairing was the person's own deliberate act (they pasted the link or typed the code), so the browser is on right
        // away; the switch in the popup turns it off again. Screenshots stay off, and every site is still asked about once.
        await setStatus('Paired with ' + new URL(server).host + '. Trigami can now use this browser, only on sites you allow.', 'ok');
        loop();
        return reply({ ok: true });
      }
      case 'enable': {
        await setCfg({ enabled: !!msg.on });
        if (msg.on) { loop(); } else { await stopAll(false); if (currentCancel) currentCancel.abort(); }
        return reply({ ok: true });
      }
      case 'shots': {
        // The browser lets an extension take a picture of a page only with access to all sites. It is asked for here, only when
        // the person switches this on. Trigami still acts only on the sites in the allow list: that is checked in this code.
        if (msg.on) {
          const granted = !!msg.granted;
          await setCfg({ shots: granted });
          return reply({ ok: granted });
        }
        try { await chrome.permissions.remove({ origins: ['<all_urls>'] }); } catch (e) { /* ignore */ }
        await setCfg({ shots: false });
        return reply({ ok: true });
      }
      case 'stop': await stopAll(true); return reply({ ok: true });
      case 'site_decision': {
        const p = pendingAsk.get(msg.id);
        if (p && msg.allow && msg.granted) {
          const host = String(msg.host || '').toLowerCase();
          const entry = msg.scope === 'domain' ? '*.' + String(msg.domain || host).toLowerCase() : host;
          await addSite(entry);
          p.finish(true);
        } else if (p) p.finish(false);
        return reply({ ok: true });
      }
      case 'site_added': {
        const entry = String(msg.host || '').toLowerCase();
        await addSite(entry);
        report('site_allowed', entry, 'added in the extension');
        return reply({ ok: true });
      }
      case 'site_removed': {
        const entry = String(msg.host || '').toLowerCase();
        const { sites } = await getCfg();
        await chrome.storage.local.set({ sites: sites.filter((s) => s !== entry) });
        try { await chrome.permissions.remove({ origins: originsFor(entry) }); } catch (e) { /* ignore */ }
        report('site_removed', entry, '');
        return reply({ ok: true });
      }
      case 'unpair': {
        try { await api('/api/ext/unpair', {}); } catch (e) { /* offline: it is forgotten here anyway */ }
        await stopAll(false);
        const { sites } = await getCfg();
        for (const h of sites) { try { await chrome.permissions.remove({ origins: originsFor(h) }); } catch (e) { /* ignore */ } }
        try { await chrome.permissions.remove({ origins: ['<all_urls>'] }); } catch (e) { /* ignore */ }
        await idbDel('key');
        await chrome.storage.local.clear();
        challenges = [];
        await setStatus('Not paired', 'info');
        return reply({ ok: true });
      }
      default: return reply({ ok: false });
    }
  })().catch((e) => reply({ ok: false, error: String(e && e.message || e) }));
  return true;
});

// ---- wake-up -----------------------------------------------------------------------------------------------------
async function wake() {
  chrome.alarms.create('trigami-wake', { periodInMinutes: 0.5 });
  const { cfg } = await getCfg();
  if (cfg && cfg.device && cfg.enabled) loop();
}
chrome.runtime.onStartup.addListener(wake);
chrome.runtime.onInstalled.addListener(() => { chrome.alarms.create('trigami-wake', { periodInMinutes: 0.5 }); wake(); });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === 'trigami-wake') wake(); });
wake();
