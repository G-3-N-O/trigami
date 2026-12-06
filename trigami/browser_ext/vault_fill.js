// Trigami saved-login fill function (build 77). ONE copy, shared byte for byte: the app runs it in an isolated world over CDP
// (trigami/browser.py reads the text after 'var TRIGAMI_VAULT_FILL = ' up to the last closing brace), and the extension loads this file with
// importScripts and passes TRIGAMI_VAULT_FILL to chrome.scripting.executeScript (world ISOLATED, frame 0). It must stay
// self-contained (executeScript sends only the function's own text): no outside names, values arrive only as arguments,
// and it returns only {ok, filled} or {ok: false, reason}, never a value.
var TRIGAMI_VAULT_FILL = function(expected, part, username, password, code, persist) {
  const R = (r) => ({ ok: false, reason: r });
  const GA = (n, a) => Element.prototype.getAttribute.call(n, a);
  const FORMOF = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'form').get;
  const FELEMS = Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, 'elements').get;
  const SETV = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  const SETA = Element.prototype.setAttribute;
  const SETP = CSSStyleDeclaration.prototype.setProperty;
  const RMP = CSSStyleDeclaration.prototype.removeProperty;
  const RMA = Element.prototype.removeAttribute;
  const SIGN = ['background-image', 'background-repeat', 'background-position', 'background-color', 'outline', 'outline-offset'];
  try {
    if (window.top !== window) return R('frame');
    if (location.origin !== expected || location.protocol !== 'https:' || document.readyState === 'loading') return R('changed');
    const inputs = Array.from(document.querySelectorAll('input'));
    const typeOf = (e) => (GA(e, 'type') || 'text').toLowerCase();
    const ac = (e) => (GA(e, 'autocomplete') || '').toLowerCase();
    const vis = (e) => { const cs = getComputedStyle(e); if (!e.isConnected || cs.display === 'none' || cs.visibility !== 'visible') return false;
      const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    const usable = (e) => vis(e) && !e.disabled && !e.readOnly;
    const formOf = (e) => FORMOF.call(e);
    const same = (u) => { try { return new URL(u, document.baseURI).origin === expected; } catch (x) { return false; } };
    const formCheck = (f) => {
      if (!f) return 'no_form';
      if ((GA(f, 'method') || 'get').toLowerCase() !== 'post') return 'get_form';
      if (!same(GA(f, 'action') || location.href)) return 'cross_site';
      for (const c of Array.from(FELEMS.call(f) || [])) {
        const fm = GA(c, 'formmethod'); if (fm !== null && fm.toLowerCase() !== 'post') return 'get_form';
        const fa = GA(c, 'formaction'); if (fa && !same(fa)) return 'cross_site';
      }
      return '';
    };
    const uncovered = (e) => { e.scrollIntoView({ block: 'center', inline: 'center' }); const r = e.getBoundingClientRect();
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      return x >= 0 && y >= 0 && x <= innerWidth && y <= innerHeight && document.elementFromPoint(x, y) === e; };
    const put = (e, v) => { if (location.origin !== expected) throw new Error('moved'); e.focus(); SETV.call(e, v);
      e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true })); };
    // Build 77: every filled input carries the marker. A password box also gets the reveal guard (a "show password" toggle that turns its
    // type into something else clears the value and sets the marker to "revealed"); with `persist` the mask stays on password and code boxes.
    // The observer is created here, so it lives in this isolated world, out of the page's reach.
    const mark = (e, secret, guard) => {
      SETA.call(e, 'data-trigami-vault', 'filled');
      if (secret && persist) {
        SETP.call(e.style, '-webkit-text-security', 'disc', 'important');
        SETP.call(e.style, 'color', 'transparent', 'important');
        SETP.call(e.style, 'text-shadow', 'none', 'important');
        // Build 78: a "filled by Trigami" sign. The text stays transparent (real dots would show the length), so the box gets a fixed
        // pattern of 8 dots that does not depend on the value, plus a tint and an outline (these two work even when the page's CSP
        // blocks data: images) and a title. Nothing here carries the value or its length.
        const dots = '%3Csvg xmlns=\'http://www.w3.org/2000/svg\' width=\'72\' height=\'12\'%3E%3Cg fill=\'%236b4fbb\'%3E' +
          [0, 1, 2, 3, 4, 5, 6, 7].map((i) => '%3Ccircle cx=\'' + (6 + i * 9) + '\' cy=\'6\' r=\'3\'/%3E').join('') + '%3C/g%3E%3C/svg%3E';
        SETP.call(e.style, 'background-image', 'url("data:image/svg+xml,' + dots + '")', 'important');
        SETP.call(e.style, 'background-repeat', 'no-repeat', 'important');
        SETP.call(e.style, 'background-position', '8px center', 'important');
        SETP.call(e.style, 'background-color', '#efe9fb', 'important');
        SETP.call(e.style, 'outline', '2px solid #6b4fbb', 'important');
        SETP.call(e.style, 'outline-offset', '-2px', 'important');
        SETA.call(e, 'title', 'Filled by Trigami');
      }
      if (guard) {
        const mo = new MutationObserver(() => {
          if ((GA(e, 'type') || '').toLowerCase() !== 'password') {
            SETV.call(e, '');
            for (const p of SIGN) RMP.call(e.style, p);   // the box now looks truly empty (the mask stays)
            RMA.call(e, 'title');
            e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true }));
            SETA.call(e, 'data-trigami-vault', 'revealed');
            mo.disconnect();
          }
        });
        mo.observe(e, { attributes: true, attributeFilter: ['type'] });
      }
    };
    const noBox = () => R(document.querySelector('iframe') ? 'frame' : 'no_field');
    if (part === 'code') {
      const pat = /one[-_ ]?time|verification|otp|2fa|mfa|totp|security[-_ ]?code/i;
      const cands = inputs.filter((e) => usable(e) && ['text', 'tel', 'number'].indexOf(typeOf(e)) >= 0 &&
        (ac(e).indexOf('one-time-code') >= 0 || pat.test([GA(e, 'name') || '', GA(e, 'id') || '', GA(e, 'aria-label') || '', GA(e, 'placeholder') || ''].join(' '))));
      if (cands.filter((e) => Number(GA(e, 'maxlength')) === 1).length > 1) return R('no_code');
      if (cands.length === 0) return noBox();
      if (cands.length > 1) return R('ambiguous');
      const bad = formCheck(formOf(cands[0]));
      if (bad) return R(bad);
      if (!uncovered(cands[0])) return R('ambiguous');
      put(cands[0], code); mark(cands[0], true, false);
      return { ok: true, filled: ['code'] };
    }
    const pws = inputs.filter((e) => typeOf(e) === 'password' && usable(e));
    const userLike = (e) => usable(e) && (['text', 'email', 'tel'].indexOf(typeOf(e)) >= 0) && ac(e).indexOf('one-time-code') < 0 && ac(e).indexOf('new-password') < 0;
    if (pws.length === 0) {  // the username step of a two-page sign-in: one visible username box in a form
      const u = inputs.filter((e) => userLike(e) && (typeOf(e) === 'email' || /username|email/.test(ac(e))));
      if (u.length === 0) return noBox();
      if (u.length > 1) return R('ambiguous');
      const bad = formCheck(formOf(u[0]));
      if (bad) return R(bad);
      if (!uncovered(u[0])) return R('ambiguous');
      put(u[0], username); mark(u[0], false, false);
      return { ok: true, filled: ['username'] };
    }
    const cur = pws.filter((e) => ac(e).indexOf('current-password') >= 0);
    const fresh = pws.filter((e) => ac(e).indexOf('new-password') >= 0);
    if (fresh.length && cur.length === 0) return R('signup');
    const perForm = new Map();
    for (const e of pws) perForm.set(formOf(e), (perForm.get(formOf(e)) || 0) + 1);
    let pw = null;
    if (cur.length === 1) pw = cur[0];
    else if (cur.length > 1) return R('ambiguous');
    else if (pws.length === 1) pw = pws[0];
    else { for (const n of perForm.values()) { if (n >= 2) return R('signup'); } return R('ambiguous'); }
    const form = formOf(pw);
    if (form && perForm.get(form) > 1) return R('signup');
    const bad = formCheck(form);
    if (bad) return R(bad);
    let user = null;
    const els = Array.from(FELEMS.call(form) || []);
    const at = els.indexOf(pw);
    for (let i = at - 1; i >= 0; i--) { if (els[i].tagName === 'INPUT' && userLike(els[i])) { user = els[i]; break; } }
    if (!uncovered(pw) || (user && !uncovered(user))) return R('ambiguous');
    const filled = [];
    if (user) { put(user, username); mark(user, false, false); filled.push('username'); }
    put(pw, password); mark(pw, true, true); filled.push('password');
    return { ok: true, filled: filled };
  } catch (x) { return R('failed'); }
};
