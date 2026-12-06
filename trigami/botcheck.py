"""Build 60: noticing a website's bot check (Cloudflare "Just a moment", a 403 challenge, a CAPTCHA page).

By default the attempt ends there: the model is told to stop, say so, and offer the person's own browser, a price-comparison
site or a question to the person. Only the switch "Allow getting past bot checks" (Settings > Safety) lets it try other routes.
Trigami never solves a CAPTCHA either way."""

from __future__ import annotations

import re

_MARKERS = re.compile(
    r"just a moment\.\.\.|cf-chl|challenge-platform|attention required! \| cloudflare|checking your browser before|"
    r"verify (?:that )?you are (?:a )?human|are you a robot|px-captcha|g-recaptcha|h-captcha|hcaptcha\.com|"
    r"please enable (?:javascript and )?cookies to continue|access denied.{0,80}(?:bot|automated)|unusual traffic from your",
    re.I | re.S)

STOP_NOTE = ("[bot check] This site answered with a bot check. Do not try to get around it: no browser impersonation, no "
             "stealth tools, no CAPTCHA solving. Stop this attempt, tell the person plainly that the site blocked automated "
             "access, and offer: reading it in their own browser (the Trigami extension), a price-comparison or other "
             "public source, or asking them to paste what they need.")
OPEN_NOTE = ("[bot check] This site answered with a bot check. The person allowed trying other routes, so a browser-like "
             "request is fine here. Never solve a CAPTCHA; if one is shown, stop and tell the person.")


_TITLE = re.compile(r"<title>\s*(?:just a moment\.\.\.|attention required! \| cloudflare|access denied|verify you are human)", re.I)


def is_bot_check(status: int, text: str) -> bool:
    """A challenge answer: a challenge page title, or a 403, 429 or 503 whose body carries a bot-check marker. A normal 200 page
    that merely includes a reCAPTCHA widget or a Cloudflare script is not one."""
    head = text[:30000]
    if _TITLE.search(head):
        return True
    if status in (403, 429, 503):
        return bool(_MARKERS.search(head) or re.search(r"cloudflare|captcha|robot|automated|ddos", head, re.I))
    return False


def note_for(status: int, text: str, bypass: bool) -> str:
    """The line to put in front of a fetch result, or "" when the page is not a bot check."""
    if not is_bot_check(status, text):
        return ""
    return OPEN_NOTE if bypass else STOP_NOTE
