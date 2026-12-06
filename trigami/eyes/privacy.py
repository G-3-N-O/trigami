"""What Eyes never looks at (ARCHITECTURE 1.28). The built-in deny list is code and cannot be edited away; the
user's own entries (eyes.json) can only add to it."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

MAX_EXTRA = 60
MAX_ENTRY = 60

# Process names, without ".exe".
PRIVATE_PROCESSES = frozenset({
    "1password", "bitwarden", "keepass", "keepassxc", "lastpass", "dashlane", "enpass", "roboform", "keeper",
    "nordpass", "protonpass", "proton pass", "logonui", "lockapp", "consent", "credentialuibroker",
    "credentialenrollmentmanager", "securityhealthsystray", "windowsterminalcredentials", "authy", "yubioath",
    "yubikey manager", "authenticator", "msiexec_uac",
})

_PRIVATE_TITLES = re.compile(
    r"\b(pass(?:word|code|phrase)s?|sign[- ]?in|log[- ]?in(?!\.\w)|bank(?:ing)?|credit card|card number|paypal|"
    r"wallet|seed phrase|recovery key|social security|1password|bitwarden|keepass|lastpass|two[- ]factor|"
    r"verification code|windows security)\b", re.I)


# Build 77: processes held private while a visible Trigami browser window shows a page that received a saved-login fill. Every window of a
# held process is treated like a password window (whole-screen capture pauses; a capture of that window is refused). pid -> hold count.
_HELD: dict[int, int] = {}
_HELD_LOCK = threading.Lock()


def hold_pids(pids) -> bool:
    """Treat these processes' windows as private from now on. True only when the hold is in place (confirmed by reading it back);
    False for an empty or invalid list. Every call needs a matching release_pids with the same list."""
    try:
        clean = sorted({int(p) for p in pids if int(p) > 0})
    except (TypeError, ValueError):
        return False
    if not clean:
        return False
    with _HELD_LOCK:
        for p in clean:
            _HELD[p] = _HELD.get(p, 0) + 1
        return all(_HELD.get(p, 0) > 0 for p in clean)


def release_pids(pids) -> None:
    """Undo one hold_pids for these processes. Releasing what is not held does nothing."""
    try:
        clean = sorted({int(p) for p in pids if int(p) > 0})
    except (TypeError, ValueError):
        return
    with _HELD_LOCK:
        for p in clean:
            n = _HELD.get(p, 0) - 1
            if n > 0:
                _HELD[p] = n
            else:
                _HELD.pop(p, None)


def held(pid: int) -> bool:
    with _HELD_LOCK:
        return pid in _HELD


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str = ""
    process: str = ""  # lowercase file name, such as "chrome.exe"
    pid: int = 0
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # left, top, right, bottom in screen pixels
    minimized: bool = False


def _stem(name: str) -> str:
    n = name.strip().lower()
    return n[:-4] if n.endswith(".exe") else n


def clean_extra(raw: object) -> list[str]:
    """The user's extra entries, trimmed and de-duplicated. Raises ValueError for a bad list."""
    if not isinstance(raw, list):
        raise ValueError("the list must be a list of names")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("each entry must be text")
        text = " ".join(item.split())
        if not text:
            continue
        if len(text) < 2 or len(text) > MAX_ENTRY:
            raise ValueError(f"each entry must be 2 to {MAX_ENTRY} characters")
        if text.lower() not in (x.lower() for x in out):
            out.append(text)
    if len(out) > MAX_EXTRA:
        raise ValueError(f"at most {MAX_EXTRA} entries")
    return out


class DenyList:
    def __init__(self, extra: list[str] | None = None) -> None:
        self.extra = clean_extra(extra or [])

    def match(self, win: WindowInfo) -> str:
        """Why this window must not be looked at, or ''. The words are plain; the window's name is not in them."""
        if win.pid and held(win.pid):
            return "a Trigami browser window that is signed in"
        stem = _stem(win.process)
        if stem in PRIVATE_PROCESSES:
            return "a password manager or sign-in window"
        title = win.title or ""
        if _PRIVATE_TITLES.search(title):
            return "a sign-in, password or banking window"
        low = title.lower()
        for entry in self.extra:
            e = entry.lower()
            if _stem(e) == stem or e in low:
                return "a window on your own private list"
        return ""

    def first_private(self, windows: list[WindowInfo]) -> str:
        for w in windows:
            why = self.match(w)
            if why:
                return why
        return ""
