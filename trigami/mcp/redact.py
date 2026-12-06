"""Hide secrets in text a tool server printed or an error message carried (build 41).

Two layers: every secret value Trigami itself handed to the server (environment values, header values) is
replaced wherever it appears, and common token shapes are replaced even when Trigami never saw them (a server
may echo a key it read from its own config). The result is what goes into the log file, the "Show log" screen
and the status line; the unredacted text is never kept."""

from __future__ import annotations

import re
from typing import Callable, Iterable

MIN_SECRET_LEN = 4
MARK = "[hidden]"
_PATTERNS = [
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),  # a JSON web token
    re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"),  # user:password@ in an address
    re.compile(r"(?i)((?:api[_-]?key|token|secret|passw(?:or)?d|authorization|access[_-]?key)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]{6,}"),
]


def make_redactor(values: Iterable[str] = (), patterns: bool = True) -> Callable[[str], str]:
    # longest first so a value that contains a shorter one is replaced whole
    secrets = sorted({v for v in values if isinstance(v, str) and len(v) >= MIN_SECRET_LEN}, key=len, reverse=True)

    def redact(text: str) -> str:
        if not text:
            return text
        for v in secrets:
            text = text.replace(v, MARK)
        for pat in (_PATTERNS if patterns else ()):
            if pat.groups:
                text = pat.sub(lambda m: m.group(1) + MARK, text)
            else:
                text = pat.sub(MARK, text)
        return text

    return redact


def last_line(text: str, limit: int = 300) -> str:
    """The last non-empty line of some output, shortened; where a program usually says why it stopped."""
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line:
            return line if len(line) <= limit else line[:limit] + "..."
    return ""
