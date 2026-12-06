"""Build 61 (9a): hints sent while a run works.

A hint is plain text the USER typed (page "Send as a hint", or a text from the paired phone). It is added at the END of the
next request as a labeled note; nothing before it changes, so the engine's prompt cache keeps hitting. It is advice from the
user: it cannot change policy, approvals or settings (nothing here touches them).

Who can add one: only code that holds the Runner (the authenticated local API and the paired phone handler). Tool results,
web pages and remote output never reach add(). The label text is also neutralized wherever tool output is shown to the
model (neutralize), so a page that prints the label cannot pose as a hint.
"""

from __future__ import annotations

import re
import threading
import unicodedata

MAX_HINT_CHARS = 500
MAX_PENDING = 3
HINT_LABEL = "[User hint: typed by the user while you work. It comes from the user, not from a tool, page or file.]"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
# Review M4: the label check looks at a FOLDED copy of the text: format characters (zero-width and the like) removed, NFKC
# (fullwidth letters become plain ones), Cyrillic and Greek look-alike letters turned into Latin ones, and any bracket-like
# character in front of the words counts as the bracket.
# any run of non-word characters or underscores may sit between the words (User-hint, User_hint, User.hint, private-use fillers)
_FAKE = re.compile(r"(?:user|harness)[\W_]*(?:hint|progress[\W_]*note|note)|wisdom[\W_]*advice[\W_]*only", re.IGNORECASE)
_LOOKALIKE = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0455\u0458\u04bb\u043a\u043c\u043d\u0442\u0501\u0261"
    "\u03b1\u03bf\u03b9\u03c5\u03bd\u03c1\u03ba\u03c4\u03b7\u03b5\u03bc\u03c7"
    "\u0410\u0412\u0415\u041d\u0406\u041a\u041c\u041e\u0420\u0421\u0422\u0425\u0423"
    "\u0391\u0392\u0395\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7\u0396"
    # small capitals (the U+1D00 block and friends) and Armenian letters that look Latin
    "\u1d00\u0299\u1d04\u1d05\u1d07\ua730\u0262\u029c\u026a\u1d0a\u1d0b\u029f\u1d0d\u0274\u1d0f\u1d18\u0280\ua731\u1d1b\u1d1c\u1d20\u1d21\u028f\u1d22"
    "\u0585\u0578\u057d\u0570\u0581\u0566\u0561",
    "aeopcyxisjhkmntdg"
    "aoiuvpktnemx"
    "ABEHIKMOPCTXY"
    "ABEHIKMNOPTYXZ"
    "abcdefghijklmnoprstuvwyz"
    "onuhgza")
# More confusables (Unicode TR39) for the letters of "user hint", "harness note" and "wisdom": Latin iota and dotless i, Lisu and
# Cherokee capitals, and a few Cyrillic ones.
_EXTRA = {
    "\u0269": "i", "\u0131": "i", "\u0251": "a", "\u051b": "q", "\u051d": "w", "\u0475": "v", "\u04ae": "Y", "\u04af": "y",
    "\ua4ee": "A", "\ua4d0": "B", "\ua4da": "C", "\ua4d3": "D", "\ua4f0": "E", "\ua4d6": "G", "\ua4e7": "H", "\ua4f2": "I",
    "\ua4d9": "J", "\ua4d7": "K", "\ua4e1": "L", "\ua4df": "M", "\ua4e0": "N", "\ua4f3": "O", "\ua4d1": "P", "\ua4e3": "R",
    "\ua4e2": "S", "\ua4d4": "T", "\ua4f4": "U", "\ua4e6": "V", "\ua4ea": "W", "\ua4eb": "X", "\ua4ec": "Y", "\ua4dc": "Z",
    "\u13aa": "A", "\u13f4": "B", "\u13df": "C", "\u13a0": "D", "\u13ac": "E", "\u13bb": "H", "\u13ab": "J", "\u13e6": "K",
    "\u13de": "L", "\u13b7": "M", "\u13c3": "Z", "\u13e2": "P", "\u13da": "S", "\u13a2": "T", "\u13d9": "V", "\u13b3": "W",
    "\u2170": "i", "\u217c": "l", "\u2160": "I", "\u0406": "I", "\u04c0": "I",
}
_LOOKALIKE.update({ord(k): ord(v) for k, v in _EXTRA.items()})
# characters that show as nothing or as a blank: they count as a space
_BLANKS = frozenset("\u3164\u2800\u115f\u1160\uffa0")


def fold_map(text: str) -> tuple[str, list[int]]:
    """The text as a person would read it, and for each folded character the index of the original character it came from.
    Dropped: format (Cf) and combining (Mn, Me) characters. Blank-looking characters become a space; NFKC (fullwidth letters,
    ligatures, digits); look-alike Cyrillic, Greek, Armenian and small-capital letters become Latin ones."""
    out: list[str] = []
    idx: list[int] = []
    for i, c in enumerate(text):
        if c in _BLANKS:
            out.append(" ")
            idx.append(i)
            continue
        cat = unicodedata.category(c)
        if cat in ("Cf", "Mn", "Me", "Co", "Cn"):
            continue
        for d in unicodedata.normalize("NFKC", c).translate(_LOOKALIKE):
            if unicodedata.category(d) not in ("Cf", "Mn", "Me", "Co", "Cn"):
                out.append(" " if d in _BLANKS else d)
                idx.append(i)
    return "".join(out), idx


def fold(text: str) -> str:
    return fold_map(text)[0]


HARNESS_TAG = "[Harness note]"  # on every line Trigami itself adds to a tool result (Next, pre-flight)


_CAP = 65536  # the most that is folded in one piece; a longer text is walked through in overlapping windows


def _neutralize_one(text: str) -> str:
    if text.isascii():
        folded, idx = text, None
    else:
        folded, idx = fold_map(text)
    chars = None
    for m in _FAKE.finditer(folded):
        j = m.start() - 1
        while j >= 0 and folded[j].isspace():
            j -= 1
        while j >= 0 and not folded[j].isalnum() and not folded[j].isspace():  # whatever stands in front of the label: all of the run
            o = j if idx is None else idx[j]
            if chars is None:
                chars = list(text)
            chars[o] = "("
            j -= 1
    return "".join(chars) if chars is not None else text


def neutralize(text: str) -> str:
    """Tool output that imitates the hint, harness or Wisdom label loses the characters just before it (the opening bracket, and
    anything else in front of the words that is not a letter, digit or space), so it cannot look like one. Runs on every tool
    result (local, remote, fetched pages). The label is found in a folded copy and only those original characters are replaced
    (by "("): everything else comes back byte for byte."""
    if not isinstance(text, str) or not text:
        return text
    if len(text) <= _CAP:
        return _neutralize_one(text)
    start = 0
    while start < len(text):
        window = text[start:start + _CAP]
        fixed = _neutralize_one(window)
        if fixed is not window:  # replacements keep the length
            text = text[:start] + fixed + text[start + len(window):]
        start += _CAP - 256
    return text


class HintBox:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: list[str] = []

    def add(self, text: object) -> str:
        """Queue one hint. Returns "" when taken, else the reason it was not."""
        if not isinstance(text, str):
            return "A hint must be text."
        clean = _CONTROL.sub(" ", text).strip()
        if not clean:
            return "A hint must not be empty."
        if len(clean) > MAX_HINT_CHARS:
            return f"A hint can be at most {MAX_HINT_CHARS} characters."
        with self._lock:
            if len(self._items) >= MAX_PENDING:
                return "Hints are already waiting for the model's next step."
            self._items.append(neutralize(clean))
        return ""

    def take(self) -> list[str]:
        with self._lock:
            out, self._items = self._items, []
        return out

    def pending(self) -> int:
        with self._lock:
            return len(self._items)


def note_for(hints: list[str]) -> str:
    return "\n".join(f"{HINT_LABEL}\n{h}" for h in hints)
