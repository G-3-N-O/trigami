'use strict';
const q = new URLSearchParams(location.search);
const id = q.get('id') || '';
const host = (q.get('host') || '').toLowerCase();
document.getElementById('host').textContent = host;
// Offer the whole domain only when the host has a parent that is more than a bare top-level name (news.example.com -> example.com)
const labels = host.split('.');
const parent = labels.length >= 3 ? labels.slice(1).join('.') : '';
const domainBtn = document.getElementById('domain');
if (parent) {
  domainBtn.hidden = false;
  domainBtn.textContent = 'Allow every site of ' + parent + ' (including subdomains)';
}
const send = (m) => new Promise((r) => chrome.runtime.sendMessage(m, () => r()));
async function decide(scope, origins) {
  let granted = false;
  try { granted = await chrome.permissions.request({ origins }); } catch (e) { granted = false; }
  await send({ type: 'site_decision', id, host, scope, domain: parent, allow: true, granted });
  window.close();
}
document.getElementById('allow').addEventListener('click', () => decide('host', ['*://' + host + '/*']));
domainBtn.addEventListener('click', () => decide('domain', ['*://*.' + parent + '/*', '*://' + parent + '/*']));
document.getElementById('deny').addEventListener('click', async () => { await send({ type: 'site_decision', id, host, allow: false, granted: false }); window.close(); });
