"""The page check behind view_page (build 54): a page that only LOOKS right must not pass.

On 2026-11-06 a web chess app passed Trigami's own look at the layout while every button was dead: index.html loaded an
ES-module script as a classic script, so the first line threw. view_page now also

  1. collects the console errors, uncaught exceptions and failed same-site loads the page produced while it loaded, and
  2. clicks the primary buttons and links (a handful, never destructive ones) and checks that each click changed something:
     the page's DOM, its address, a canvas, a request it made, or a dialog it opened. A click that throws is an error too.

`judge` turns those facts into a verdict. A page with any error fails; a page with controls where none did anything fails;
controls that did nothing among working ones are only a warning. Pages that change by themselves (a clock) cannot show a dead
button, so then only errors count. The text starts with "Page check: PASSED" or "Page check: FAILED" (the gate reads it).
"""

from __future__ import annotations

import re

MAX_CONTROLS = 8
CHECK_SECONDS = 25.0
MAX_ERRORS = 5
PASS_MARK = "Page check: PASSED"
FAIL_MARK = "Page check: FAILED"

# Buttons and links that do something outside the page or cannot be undone: never clicked by the check.
DANGEROUS_LABEL = re.compile(
    r"(?<![a-z])(delete|remove|erase|wipe|destroy|unsubscribe|sign[ _-]*out|log[ _-]*out|deactivate|close[ _-]*account|"
    r"pay|buy|purchase|checkout|order now|place order|donate|subscribe|download|upload|send|post|publish|deploy)(?![a-z])", re.I)

# Console noise that says nothing about the page itself.
IGNORED_ERROR = re.compile(r"favicon|ERR_BLOCKED_BY_CLIENT|ERR_NAME_NOT_RESOLVED|ERR_PROXY_CONNECTION_FAILED|ERR_CONNECTION_REFUSED.*(?:9/|:9\b)", re.I)

# Runs in the page: the visible, enabled buttons and links worth trying, buttons first. Returns [{label, kind}] and tags each
# element with an index in window.__tgCandidates so the click step can find it again.
COLLECT_JS = r"""
(() => {
  const MAX = __MAX__;
  const vis = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.pointerEvents !== 'none' && !el.disabled
      && el.getAttribute('aria-disabled') !== 'true'; };
  const label = (el) => String(el.innerText || el.value || el.getAttribute('aria-label') || el.title || el.id || el.tagName).replace(/\s+/g, ' ').trim().slice(0, 60);
  const sameSite = (a) => { try { const u = new URL(a.href, location.href); if (a.hasAttribute('download') || a.target === '_blank') return false;
    if (u.protocol !== location.protocol) return false; return u.host === location.host; } catch (e) { return false; } };
  const seen = new Set(); const out = [];
  const take = (sel, kind, filter) => { document.querySelectorAll(sel).forEach((el) => {
    if (seen.has(el) || !vis(el) || (filter && !filter(el))) return; seen.add(el); out.push({el, kind, label: label(el)}); }); };
  take('button, input[type=button], input[type=submit], input[type=reset], [role=button]', 'button',
       (el) => !(el.tagName === 'INPUT' && el.type === 'reset'));
  take('[onclick]', 'button');
  take('a[href]', 'link', sameSite);
  window.__tgCandidates = out.slice(0, MAX).map((c) => c.el);
  return JSON.stringify(out.slice(0, MAX).map((c) => ({label: c.label, kind: c.kind})));
})()
"""

# Runs in the page: a cheap fingerprint of what a person could see change. href includes the hash and scroll position.
STATE_JS = r"""
(() => {
  let h = 0; const mix = (s) => { for (let i = 0; i < s.length; i += 7) h = (h * 31 + s.charCodeAt(i)) | 0; h = (h * 31 + s.length) | 0; };
  mix(document.documentElement.outerHTML);
  document.querySelectorAll('input, textarea, select').forEach((e) => mix(String(e.value) + String(e.checked)));
  document.querySelectorAll('canvas').forEach((c) => { try { mix(c.toDataURL()); } catch (e) { mix('tainted'); } });
  return JSON.stringify({href: location.href, scroll: Math.round(scrollY) + ',' + Math.round(scrollX), sig: h, title: document.title});
})()
"""

# Runs in the page: the center of the Nth candidate, scrolled into view, or null when it is gone.
CENTER_JS = r"""
((n) => { const el = (window.__tgCandidates || [])[n]; if (!el || !el.isConnected) return null;
  el.scrollIntoView({block: 'center', inline: 'center'}); const r = el.getBoundingClientRect();
  return JSON.stringify({x: r.left + r.width / 2, y: r.top + r.height / 2}); })(__N__)
"""


def candidates_ok(label: str) -> bool:
    return not DANGEROUS_LABEL.search(label or "")


def keep_error(text: str) -> bool:
    return bool(text) and not IGNORED_ERROR.search(text)


def short(text: object, n: int = 200) -> str:
    return " ".join(str(text or "").split())[:n]


def judge(errors: list[str], tried: list[dict], drifting: bool, blocked: int = 0, skipped_note: str = "") -> tuple[bool, str]:
    """(passed, text). `tried` is one {label, changed} per control clicked."""
    errs: list[str] = []
    for e in errors:
        e = short(e)
        if e and e not in errs:
            errs.append(e)
    dead = [t["label"] for t in tried if not t.get("changed")]
    parts: list[str] = []
    ok = True
    if errs:
        ok = False
        more = f" (and {len(errs) - MAX_ERRORS} more)" if len(errs) > MAX_ERRORS else ""
        parts.append("The page reported errors: " + " | ".join(errs[:MAX_ERRORS]) + more + ". Buttons on a page with a script error are usually dead.")
    if tried and not drifting and len(dead) == len(tried):
        ok = False
        parts.append(f"Clicked {len(tried)} control(s) ({', '.join(repr(t['label']) for t in tried[:6])}) and none of them changed anything "
                     "on the page, its address, a canvas, or made a request.")
    if ok:
        worked = len(tried) - len(dead)
        if tried:
            head = f"{PASS_MARK}. No console errors. Clicked {len(tried)} control(s); {worked} changed the page."
            if dead and not drifting:
                head += " These did nothing (check they should not): " + ", ".join(repr(d) for d in dead[:6]) + "."
        else:
            head = f"{PASS_MARK}. No console errors. No buttons or links to click."
        if drifting and tried:
            head += " The page changes by itself, so only errors were judged."
        if skipped_note:
            head += " " + skipped_note
        return True, head
    if blocked:
        parts.append(f"{blocked} request(s) to other sites were blocked while checking; a script or style loaded from the internet is "
                     "missing here, so keep such files inside the project.")
    return False, FAIL_MARK + ". " + " ".join(parts) + " Fix this and run view_page again; do not call the work done until the check passes."


def failed(text: object) -> bool | None:
    """True when a view_page result carries a failed page check, False for a passed one, None when there is no check."""
    t = str(text or "")
    if FAIL_MARK in t:
        return True
    if PASS_MARK in t:
        return False
    return None
