"""Private mode scrubber (ARCHITECTURE 1.30): pure text in, scrubbed text out. No file, network or system calls.

When private mode is on, the only thing that leaves this computer on a fallback hand-off is one short question.
This module removes what is easy to recognize from that question: file paths, email addresses, IP addresses, URL
hosts, key- and token-looking runs, the project and folder names, the computer's name and the user's own word
list. It catches PATTERNS and LISTED WORDS. It cannot catch a plain-words leak ("the Hendersons owe us money");
the card the user must approve is what catches those, which is why the card cannot be turned off.
"""

from __future__ import annotations

import re

REDACTED = "[redacted]"
LIMIT = 600  # characters; applied after scrubbing
MAX_WORDS = 200
MAX_WORD_LEN = 80

# Category names are what the card shows ("1 path, 2 private words").
_ORDER = ("key", "url", "email", "path", "address", "private word", "name")

_KEY_PATTERNS = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}"),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{8,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{12,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"),
)
_LONG_RUN = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_=-]{24,}(?![A-Za-z0-9+/=_-])")
_HEX_RUN = re.compile(r"(?<![A-Za-z0-9])[0-9A-Fa-f]{16,}(?![A-Za-z0-9])")
_URL = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]{1,15}://|www\.)[^\s<>\"')\]]+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_WIN_PATH = re.compile(r"(?:\b[A-Za-z]:[\\/]|\\\\[A-Za-z0-9._$-]+[\\/])(?:[^\s<>\"'|?*]|\s(?=[^\s]*[\\/]))*")
_POSIX_PATH = re.compile(r"(?<![A-Za-z0-9_.:/)-])(?:~|\.{1,2})?(?:/[A-Za-z0-9._@%+=~-]+){2,}/?|(?<![A-Za-z0-9_.:/)-])~/[^\s<>\"']*")
_IPV4 = re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])")
_IPV6 = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Fa-f:])")


def _word_re(words) -> re.Pattern | None:
    """One pattern for a word list: longest first, case-insensitive, whole word. A letter or digit next to the
    match blocks it, but an underscore does not (`acme_billing` still hides `acme`)."""
    clean = sorted({w.strip() for w in words if isinstance(w, str) and w.strip()}, key=lambda w: (-len(w), w.lower()))
    if not clean:
        return None
    alt = "|".join(re.escape(w) for w in clean)
    return re.compile(rf"(?<![A-Za-z0-9])(?:{alt})(?![A-Za-z0-9])", re.IGNORECASE)


def clean_words(raw: object) -> tuple[str, ...]:
    """A saved word list as a tidy tuple: strings only, trimmed, no duplicates, bounded."""
    if not isinstance(raw, (list, tuple)):
        return ()
    out: dict[str, None] = {}
    for w in raw:
        if isinstance(w, str):
            w = " ".join(w.split())[:MAX_WORD_LEN]
            if w:
                out.setdefault(w, None)
    return tuple(out)[:MAX_WORDS]


def _looks_like_secret(s: str) -> bool:
    # a long run is only a key when it mixes letters and digits (an ordinary long word survives)
    return any(c.isdigit() for c in s) and any(c.isalpha() for c in s)


def scrub(text: str, *, words=(), names=(), limit: int = LIMIT) -> tuple[str, dict[str, int]]:
    """`text` with identifying pieces replaced by [redacted], cut to `limit` characters AFTER scrubbing, and a
    count per category that was hit. `names` are the project name, workspace folder name and host name (the
    caller looks them up; this function does no I/O). `words` is the user's private word list."""
    s = " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())
    hits: dict[str, int] = {}

    def sub(pattern, category: str, check=None) -> None:
        nonlocal s

        def one(m):
            if check is not None and not check(m.group(0)):
                return m.group(0)
            hits[category] = hits.get(category, 0) + 1
            return REDACTED
        s = pattern.sub(one, s)

    for p in _KEY_PATTERNS:
        sub(p, "key")
    sub(_URL, "url")
    sub(_EMAIL, "email")
    sub(_WIN_PATH, "path")
    sub(_POSIX_PATH, "path")
    sub(_IPV4, "address")
    sub(_IPV6, "address", lambda t: t.count(":") >= 2 and any(c.isalnum() for c in t))
    sub(_LONG_RUN, "key", _looks_like_secret)
    sub(_HEX_RUN, "key")
    # names and the user's list run last, on what is left, so a path is counted once as a path
    for category, group in (("private word", words), ("name", names)):
        pat = _word_re([w for w in group if isinstance(w, str) and len(w.strip()) >= (1 if category == "private word" else 2)])
        if pat is not None:
            sub(pat, category)
    s = re.sub(r"(?:\[redacted\][\s,;:.]*){2,}", lambda m: REDACTED + (" " if m.group(0)[-1:].isspace() else ""), s).strip()
    return s[:limit].rstrip(), hits


def summary(hits: dict[str, int]) -> str:
    """The card's one line: "Scrubbed: 1 path, 2 private words", or "Scrubbed: nothing found"."""
    plural = {"key": "keys", "url": "urls", "email": "emails", "path": "paths", "address": "addresses",
              "private word": "private words", "name": "names"}
    parts = []
    for cat in _ORDER:
        n = hits.get(cat, 0)
        if n:
            parts.append(f"{n} {cat if n == 1 else plural[cat]}")
    return "Scrubbed: " + (", ".join(parts) if parts else "nothing found")


__all__ = ["LIMIT", "REDACTED", "clean_words", "scrub", "summary"]
