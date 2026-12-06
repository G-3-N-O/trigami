'use strict';
const $ = (id) => document.getElementById(id);
const send = (msg) => new Promise((res) => chrome.runtime.sendMessage(msg, (r) => res(r || { ok: false })));

function browserName() {
  const brands = (navigator.userAgentData && navigator.userAgentData.brands || []).map((b) => b.brand);
  for (const n of ['Microsoft Edge', 'Brave', 'Vivaldi', 'Opera', 'Google Chrome']) if (brands.includes(n)) return n.replace('Microsoft ', '').replace('Google ', '');
  const ua = navigator.userAgent;
  if (/Edg\//.test(ua)) return 'Edge';
  if (/OPR\//.test(ua)) return 'Opera';
  if (/Vivaldi/.test(ua)) return 'Vivaldi';
  return 'Chrome';
}
function originOf(text) {
  try {
    const u = new URL(text.includes('://') ? text : 'http://' + text);
    if (u.protocol === 'https:') return u.origin;
    if (u.protocol === 'http:' && (u.hostname === '127.0.0.1' || u.hostname === 'localhost' || u.hostname === '[::1]')) return u.origin;
    return '';
  } catch (e) { return ''; }
}
// "trigami-pair:ABCD-EFGH@https://host:8780" (the pairing link Trigami shows): the address and the one-time code in one string.
// The same address rule as the typed fields applies (originOf), so a link can never name a plain-http address that is not this computer.
function parseLink(text) {
  const m = /^\s*trigami-pair:([A-Za-z0-9-]{8,12})@(https?:\/\/[^\s@/?#]+)\s*$/.exec(text || '');
  if (!m) return null;
  const origin = originOf(m[2]);
  const code = m[1].replace(/[^A-Za-z0-9]/g, '').toUpperCase();
  return origin && origin === m[2] && code.length === 8 ? { origin, code } : null;
}
// "example.com" is that one host; "*.example.com" (typed on purpose) is the whole domain
function siteEntry(text) {
  const t = text.trim().toLowerCase();
  const wild = t.startsWith('*.');
  try {
    const host = new URL((t.includes('://') ? t : 'https://' + t.replace(/^\*\./, ''))).hostname.replace(/^\*\./, '');
    return host.includes('.') ? (wild ? '*.' + host : host) : '';
  } catch (e) { return ''; }
}
const originsOf = (entry) => entry.startsWith('*.') ? ['*://*.' + entry.slice(2) + '/*', '*://' + entry.slice(2) + '/*'] : ['*://' + entry + '/*'];

async function draw() {
  const { cfg, sites } = await chrome.storage.local.get(['cfg', 'sites']);
  const { status } = await chrome.storage.session.get(['status']);
  $('ver').textContent = 'Version ' + (chrome.runtime.getManifest().version_name || chrome.runtime.getManifest().version);
  $('status').textContent = status ? status.text : (cfg && cfg.device ? 'Paired' : 'Not paired');
  const paired = !!(cfg && cfg.device);
  $('pairing').hidden = paired;
  $('paired').hidden = !paired;
  if (!paired) {
    if (!$('name').value) $('name').value = browserName() + ' on this PC';
    return;
  }
  $('enabled').checked = !!cfg.enabled;
  $('shots').checked = !!cfg.shots;
  const ul = $('sites');
  ul.textContent = '';
  const list = Array.isArray(sites) ? sites : [];
  if (!list.length) { const li = document.createElement('li'); li.className = 'muted'; li.textContent = 'None yet.'; ul.appendChild(li); }
  for (const s of list) {
    const li = document.createElement('li');
    const span = document.createElement('span'); span.textContent = s.startsWith('*.') ? s + ' (all subdomains)' : s;
    const b = document.createElement('button'); b.textContent = 'Remove';
    b.addEventListener('click', async () => { await send({ type: 'site_removed', host: s }); draw(); });
    li.append(span, b);
    ul.appendChild(li);
  }
}

async function doPair(origin, code, errEl) {
  // chrome.permissions.request must be the first await of the click, or the browser drops the click's permission to ask
  const granted = await chrome.permissions.request({ origins: [origin + '/*'] });
  if (!granted) { errEl.textContent = 'The browser needs your OK to let this extension talk to Trigami at ' + origin + '.'; return false; }
  const r = await send({ type: 'pair', server: origin, code, name: ($('name').value || '').trim() || browserName() + ' on this PC', browser: browserName() });
  if (!r.ok) { errEl.textContent = r.error || 'Pairing failed.'; return false; }
  return true;
}
$('connect').addEventListener('click', async () => {
  $('linkerr').textContent = '';
  const p = parseLink($('link').value);
  if (!p) { $('linkerr').textContent = 'That is not a pairing link. Copy it again from Trigami (Settings > Connections > Set up my browser).'; return; }
  if (await doPair(p.origin, p.code, $('linkerr'))) { $('link').value = ''; draw(); }
});
$('pair').addEventListener('click', async () => {
  $('pairerr').textContent = '';
  const origin = originOf($('server').value.trim());
  if (!origin) { $('pairerr').textContent = 'Type the address Trigami shows. It must be https://..., or http://127.0.0.1:PORT for a Trigami on this computer.'; return; }
  const granted = await chrome.permissions.request({ origins: [origin + '/*'] }); // needs this click
  if (!granted) { $('pairerr').textContent = 'The browser needs your OK to let this extension talk to Trigami at ' + origin + '.'; return; }
  const r = await send({ type: 'pair', server: origin, code: $('code').value, name: $('name').value.trim() || browserName(), browser: browserName() });
  if (!r.ok) { $('pairerr').textContent = r.error || 'Pairing failed.'; return; }
  $('code').value = '';
  draw();
});
$('enabled').addEventListener('change', async () => { await send({ type: 'enable', on: $('enabled').checked }); setTimeout(draw, 400); });
$('shots').addEventListener('change', async () => {
  if ($('shots').checked) {
    // the browser allows a picture of a page only with access to all sites; this click asks for it, and nothing else uses it
    const granted = await chrome.permissions.request({ origins: ['<all_urls>'] });
    const r = await send({ type: 'shots', on: true, granted });
    if (!granted || !r.ok) $('shots').checked = false;
  } else {
    await send({ type: 'shots', on: false });
    // Giving back access to all sites also takes away the access given to each site and to Trigami's own address (the browser
    // counts them as covered by it). Found in the live test on Edge. So the browser is asked once more, in this same click, for
    // exactly those: Trigami's address and the sites in the list.
    const { cfg, sites } = await chrome.storage.local.get(['cfg', 'sites']);
    const origins = [];
    if (cfg && cfg.server) origins.push(cfg.server + '/*');
    for (const s of (Array.isArray(sites) ? sites : [])) origins.push(...originsOf(s));
    if (origins.length) {
      const again = await chrome.permissions.request({ origins });
      if (!again) { await chrome.storage.session.set({ status: { text: 'Screenshots are off, but the browser access for Trigami and your sites was taken away with it. Switch the extension off and on, or add the sites again.', kind: 'info', at: Date.now() } }); }
    }
  }
  draw();
});
$('stop').addEventListener('click', async () => { await send({ type: 'stop' }); draw(); });
$('addsite').addEventListener('click', async () => {
  const entry = siteEntry($('newsite').value);
  if (!entry) return;
  const granted = await chrome.permissions.request({ origins: originsOf(entry) });
  if (granted) { await send({ type: 'site_added', host: entry }); $('newsite').value = ''; draw(); }
});
$('unpair').addEventListener('click', async () => { await send({ type: 'unpair' }); draw(); });
chrome.storage.session.onChanged.addListener(draw);
draw();
