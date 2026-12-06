"""Build 67: the pages and checks behind phone pairing (`/?p=CODE`).

A QR code opens the link from outside the browser (a camera app, a scanner), which is a cross-site-initiated
navigation. A `SameSite=Strict` cookie set on the redirect of such a navigation is not sent on the follow-up
request, so the old 303 left the phone signed out with the code already used. The fix is a confirm page:
GET shows a button (and never uses the code), the button is a same-origin form POST, and the answer to
that POST sets the cookie and moves on to `/` from a same-origin page, where the cookie is sent.

No page here uses an inline style or script: the content security policy blocks both."""

from __future__ import annotations

import html
from urllib.parse import parse_qs

MAX_FORM_BYTES = 256

_HEAD = ("<!doctype html><html lang=en><head><meta charset=utf-8>"
         "<meta name=viewport content='width=device-width,initial-scale=1'>"
         "<meta name=robots content='noindex,nofollow'>")


def _page(title: str, body: str, extra_head: str = "") -> bytes:
    return (f"{_HEAD}{extra_head}<title>{html.escape(title)}</title></head><body>{body}</body></html>").encode("utf-8")


def confirm_page(code: str) -> bytes:
    """The button page. `referrer same-origin` so a browser sends the Origin header with the form (the server's
    own policy is no-referrer, which would turn the Origin into the word null)."""
    return _page(
        "Connect this phone",
        "<h1>Connect this phone</h1>"
        "<p>Tap the button to connect this phone to Trigami on your computer.</p>"
        "<form method=post action=/ autocomplete=off>"
        f"<input type=hidden name=p value=\"{html.escape(code, quote=True)}\">"
        "<p><button type=submit>Connect this phone</button></p></form>",
        "<meta name=referrer content=same-origin>")


def connected_page() -> bytes:
    return _page(
        "Connected",
        "<h1>Connected</h1><p>Opening Trigami. If nothing happens, <a href=\"/\">open Trigami</a>.</p>",
        "<meta http-equiv=refresh content=\"0;url=/\">")


def expired_page() -> bytes:
    return _page(
        "Trigami",
        "<p>This link has expired or was already used. On your computer, open Settings, Phone and alerts "
        "and show a new QR code.</p>")


def reopen_page() -> bytes:
    """What a browser gets at `/` without the session cookie. No token, no code."""
    return _page(
        "Trigami",
        "<p>Open Trigami from your computer again, or scan a new QR code from Settings &gt; Phone and alerts.</p>")


def refused_page() -> bytes:
    return _page("Trigami", "<p>This request was not accepted. Open the link again from your phone's camera.</p>")


def pro_page() -> bytes:
    """Pairing a phone is the phone console, a Trigami Pro feature (2.0.0)."""
    return _page("Trigami", "<p>Using Trigami on your phone is part of Trigami Pro. See Settings &gt; About on your computer. "
                            "Opening Trigami from another computer works on Free.</p>")


def wants_html(accept: str) -> bool:
    return "text/html" in (accept or "").lower()


def same_origin_post(headers, scheme: str, host: str) -> bool:
    """True when the browser says this POST comes from this same origin. `Sec-Fetch-Site`, when the browser sends
    it, decides (a page cannot forge it); otherwise `Origin` must equal scheme://host exactly (null is refused)."""
    site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if site:
        return site == "same-origin"
    origin = (headers.get("Origin") or "").strip().lower()
    return bool(origin) and bool(host) and origin == f"{scheme}://{host}".lower()


def form_code(headers, raw: bytes | None) -> str | None:
    """The `p` field of a small urlencoded body, or None when the body is not exactly that."""
    ctype = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype != "application/x-www-form-urlencoded" or not raw or len(raw) > MAX_FORM_BYTES:
        return None
    try:
        fields = parse_qs(raw.decode("ascii"), keep_blank_values=True)
    except (UnicodeDecodeError, ValueError):
        return None
    values = fields.get("p") or []
    return values[0] if len(values) == 1 and values[0] else None
