"""Append-only audit log of every policy decision (JSON lines).

The file lives in the harness config directory, outside every root, and the
hard-deny set covers it. Entries hold a short summary of the arguments, never
file contents, request bodies, query strings or anything that looks like a secret.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

# The name's own prefix is not captured (it stays in the text untouched, so the result is the same) and its suffix is bounded:
# an unbounded `[A-Za-z0-9_\-]*` on each side made this quadratic (build 69, S2).
_SECRET_ASSIGN = re.compile(
    r"(?i)((?:key|token|secret|passw(?:or)?d|credential|auth|device[_\-]?code)[A-Za-z0-9_\-]{0,64})"
    r"([\"']?[ \t]{0,32}[=:](?:[ \t]*\r?\n)?[ \t]{0,32}|[ \t]{1,32})(\"[^\"]*\"|'[^']*'|\S+)"   # a quote before the separator is the JSON or dict spelling
)   # build 76 (item 163): [ \t], not \s: only an `=` or `:` separator may cross ONE line break (`password:` NEWLINE value); the plain-space form stays on one line (`username = __token__` + `password = ...`)
# A quoted name with colons in it, such as the secret store's `"remote:password:<host>": "value"` (the name run above stops at the colon).
_SECRET_QUOTED_KEY = re.compile(
    r"(?i)([\"'][A-Za-z0-9_\-.:@]{0,128}(?:key|token|secret|passw(?:or)?d|credential|auth)[A-Za-z0-9_\-.:@]{0,128}[\"'][ \t]{0,32}:[ \t]{0,32})"
    r"(\"[^\"]*\"|'[^']*')")
_PLAIN_VALUE = re.compile(r"(?:-?\d+(?:\.\d+)?|true|false|null|none)[,}\]]*", re.I)   # "max_tokens": 100 is a count, not a secret
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{6,}")
_KNOWN_KEY = re.compile(r"\b(sk-[A-Za-z0-9_\-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|xox[abprs]-[A-Za-z0-9\-]{8,}|AKIA[0-9A-Z]{12,}|0\.A[A-Za-z0-9_\-.]{40,}|pypi-[A-Za-z0-9_\-]{32,})")
_URL_USERINFO = re.compile(r"(?i)(https?://)[^/\s@]+@")

_URL_IN_TEXT = re.compile(r"(?i)https?://[^\s'\"<>]+")
_BOT_SEGMENT = re.compile(r"(?i)^bot\d+:[A-Za-z0-9_\-]{10,}")
_TOKENISH_SEGMENT = re.compile(r"[A-Za-z0-9_\-+=.~%:]{20,}")

MAX_FIELD = 300
MAX_ARG = 16384  # a shell command or other string argument is kept whole up to this size


def _scrub_keys(text: str) -> str:
    from .remote.rules import scrub  # private key blocks (1.21)
    return scrub(text)


def _redact_segment(seg: str) -> str:
    """A URL path segment that carries a secret (a Telegram `bot<id>:<token>`,
    or any long run of letters and digits that looks like a token)."""
    if _BOT_SEGMENT.match(seg):
        return "bot[redacted]"
    if _TOKENISH_SEGMENT.fullmatch(seg) and re.search(r"\d", seg) and re.search(r"[A-Za-z]", seg):
        return "[redacted]"
    return seg


def redact_path(path: str) -> str:
    return "/".join(_redact_segment(seg) for seg in path.split("/"))


def _redact_url_match(m: re.Match) -> str:
    url = m.group(0)
    base, sep, _rest = url.partition("?")
    if not sep:
        base, sep2, _frag = url.partition("#")
        sep = "#[redacted]" if sep2 else ""
    else:
        sep = "?[redacted]"
    scheme_auth, slash, path = base.partition("//")[2].partition("/")
    head = base.partition("//")[0] + "//" + scheme_auth
    return head + (("/" + redact_path(path)) if slash else "") + sep


def _assign_sub(m: re.Match) -> str:
    sep, value = m.group(2), m.group(3)
    if sep[:1] in ("'", '"') and _PLAIN_VALUE.fullmatch(value):
        return m.group(0)
    return f"{m.group(1)}{sep}[redacted]"


def _quoted_key_sub(m: re.Match) -> str:
    if _PLAIN_VALUE.fullmatch(m.group(2)[1:-1]):
        return m.group(0)
    return f"{m.group(1)}[redacted]"


def redact(text: str) -> str:
    text = _scrub_keys(text)
    text = _URL_IN_TEXT.sub(_redact_url_match, text)
    text = _URL_USERINFO.sub(r"\1[redacted]@", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} [redacted]", text)
    text = _KNOWN_KEY.sub("[redacted]", text)
    text = _SECRET_QUOTED_KEY.sub(_quoted_key_sub, text)
    text = _SECRET_ASSIGN.sub(_assign_sub, text)
    return text


def _scrub_all(text: str) -> str:
    """`redact` plus trigami.redact.scrub, so a value registered with redact.register never reaches the log (build 69). scrub starts
    with the registered values and then runs `redact` itself; text with nothing secret in it comes back unchanged."""
    try:
        from .redact import scrub
        return scrub(text)
    except Exception:  # noqa: BLE001
        return redact(text)


def _short(text: str, limit: int = MAX_FIELD) -> str:
    text = text.replace("\r", " ").replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + f"...[{len(text) - limit} more]"


def summarize_args(tool: str, args: object) -> dict:
    """What gets logged about a call. Content and bodies are reduced to sizes."""
    if not isinstance(args, dict):
        return {"note": "arguments were not an object"}
    out: dict = {}
    for k, v in args.items():
        key = str(k)[:40]
        if tool in ("write_file", "remote_write_file") and key == "content":
            out["content_bytes"] = len(v.encode("utf-8", "replace")) if isinstance(v, str) else None
        elif tool in ("edit_file", "remote_edit_file") and key in ("old_text", "new_text"):  # build 81: an edit's text is reduced to sizes like a write's content
            out[key[:3] + "_text_bytes"] = len(v.encode("utf-8", "replace")) if isinstance(v, str) else None
        elif tool == "graph_excel_write" and key == "data":   # build 72: cell contents are reduced to a size
            out["data_bytes"] = len(v.encode("utf-8", "replace")) if isinstance(v, str) else None
        elif tool == "fetch_url" and key == "body":
            out["body_bytes"] = len(v.encode("utf-8", "replace")) if isinstance(v, str) else None
        elif tool == "fetch_url" and key == "url" and isinstance(v, str):
            try:
                p = urlsplit(v.strip())
                host = p.hostname or ""
                port = f":{p.port}" if p.port else ""
                out["url"] = _short(_scrub_all(f"{p.scheme}://{host}{port}{redact_path(p.path)}"))
                if p.query:
                    out["query"] = "[omitted]"
            except ValueError:
                out["url"] = "[unparseable]"
        elif isinstance(v, str):
            out[key] = _short(_scrub_all(v[:MAX_ARG + 256]), MAX_ARG)
        elif tool.startswith("vault_") and isinstance(v, list) and all(isinstance(x, str) for x in v):
            out[key] = _short(_scrub_all(",".join(v)[:MAX_ARG + 256]), MAX_ARG)  # build 77: e.g. allowed_by ["vault_unattended"]
        else:
            out[key] = v if isinstance(v, (int, float, bool)) or v is None else "[non-scalar]"
    return out


class AuditLog:
    def __init__(self, path: str | Path, context: dict | None = None):
        self.path = Path(path)
        self.context = dict(context or {})
        self._lock = threading.Lock()

    def record(self, tool: str, args: object, *, verdict: str, auto_allowed: bool,
               reason: str = "", confirmed: bool | None = None, skill: str = "") -> bool:
        """Append one entry. Returns False when it could not be written. `skill` (build 65): "<skill>/<file>" when the call writes or
        runs text the model viewed from a skill's script; a note only, it never changes a verdict."""
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tool": str(tool)[:80],
            "args": summarize_args(str(tool), args),
            "verdict": verdict,
            "auto_allowed": bool(auto_allowed),
            "confirmed": confirmed,
            "reason": _short(_scrub_all(str(reason))),
            **self.context,
        }
        if skill:
            entry["skill"] = _short(_scrub_all(str(skill)))
        return self._append(entry)

    def event(self, kind: str, **fields) -> bool:
        """Append a harness event that is not a tool call (the verification gate's decisions). Same row shape as a
        tool row, with the kind in `tool`, the fields redacted like arguments, and `decision` as the verdict."""
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tool": str(kind)[:80],
            "args": summarize_args(str(kind), {k: v for k, v in fields.items() if k != "reason"}),
            "verdict": str(fields.get("decision", ""))[:40],
            "auto_allowed": False,
            "confirmed": None,
            "reason": _short(_scrub_all(str(fields.get("reason", "")))),
            **self.context,
        }
        return self._append(entry)

    def _append(self, entry: dict) -> bool:
        try:
            line = json.dumps(entry, ensure_ascii=True)
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            return True
        except (OSError, TypeError, ValueError):
            return False
