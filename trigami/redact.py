"""One place that scrubs secrets out of any text (build 69, package A6). The detailed log, the problem report and the full log use it, and the
login vault (B5) registers every password it fills in here, so that value is scrubbed everywhere without each caller knowing about it.

    scrub(text)             the text with secrets replaced by [redacted]
    scrub_obj(value)        the same for a nested dict or list; a value under a key named like a secret is dropped
    register(value)         a live secret (a filled password, the GUI token): from now on scrub() removes it, and its JSON-escaped and
                            URL-quoted spellings too
    unregister(value)       forget one; clear_registered() forgets all (tests)
    is_secret_name(name)    True for a name such as API_KEY, token, Password, client_secret

What is scrubbed: everything `audit.redact` already catches (key=value pairs with a secret-looking name, Bearer and Basic headers, URL user
info and query strings, private key blocks, the common key prefixes), plus more key formats (Anthropic, Google, Hugging Face, Groq, GitLab,
GitHub fine-grained tokens), JSON web tokens, a Telegram bot token written anywhere in text, the value of every environment variable whose
name contains KEY, TOKEN, SECRET or PASSWORD (when it is long enough to be a real secret), and every registered value.
Nothing here raises, and a failure never returns the unscrubbed text: the fallback is the placeholder."""

from __future__ import annotations

import html
import json
import os
import re
import threading
from urllib.parse import quote, quote_plus

PLACEHOLDER = "[redacted]"
MIN_REGISTERED = 4   # a registered value shorter than this would scrub ordinary words
MIN_ENV_VALUE = 8    # an environment value shorter than this is a flag or a number, not a secret

_lock = threading.Lock()
_registered: dict[str, tuple[str, ...]] = {}   # value -> the spellings to remove (longest first when used)
_pinned: set[str] = set()   # build 69 (B5): values clear_registered() keeps (the login vault's); only unregister() drops one

_SECRET_NAME = re.compile(r"(?i)(key|token|secret|passw(?:or)?d|passwd|credential|auth(?:orization)?|cookie|bearer)")
_ENV_SECRET_NAME = re.compile(r"(?i)(KEY|TOKEN|SECRET|PASSW)")
# A key starts only at the beginning of a run of key characters (a lookbehind, not \b, which also matched after every "-" inside a run and made
# a long run of repeated prefixes quadratic), and each run is bounded (build 69, F4b).
_NOT_IN_RUN = r"(?<![A-Za-z0-9_\-])"
_EXTRA_KEYS = re.compile(
    _NOT_IN_RUN + r"(sk-ant-[A-Za-z0-9_\-]{8,2048}|AIza[0-9A-Za-z_\-]{20,2048}|hf_[A-Za-z0-9]{20,2048}|gsk_[A-Za-z0-9]{20,2048}"
    r"|glpat-[A-Za-z0-9_\-]{16,2048}|github_pat_[A-Za-z0-9_]{20,2048}|sk_(?:live|test)_[A-Za-z0-9]{12,2048}"
    r"|rk_(?:live|test)_[A-Za-z0-9]{12,2048}|npm_[A-Za-z0-9]{30,2048})")
_JWT = re.compile(_NOT_IN_RUN + r"eyJ[A-Za-z0-9_\-]{8,4096}\.eyJ[A-Za-z0-9_\-]{8,4096}\.[A-Za-z0-9_\-]{8,4096}")
_TELEGRAM = re.compile(r"(?<![A-Za-z0-9])(?:[Bb]ot)?\d{6,12}:[A-Za-z0-9_\-]{30,}")

# Passwords typed in commands (build 69, round 2). Each pattern keeps the word that says what it was and removes only the value.
# Every scan is bounded (build 69, S2): an unbounded lazy or greedy scan from each possible start made scrub() quadratic on long input.
_Q = r"(\"[^\"]*\"|'[^']*'|[^\s\"']+)"
_PRE = r"[^\n;&|]{0,256}?"   # the arguments between a program name and the flag that carries its password
_INQ = r"(?:(?!\2)[^\n]){1,512}\2"   # everything up to the closing quote (group 2 is the opening quote)
_URL_PASSWORD = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]{0,31}://[^\s/:@\"']{0,256}):([^\s/@\"']{1,512})@")
_ENV_PASS = re.compile(r"(?i)\b(?=[A-Za-z0-9_]{0,128}?(?:PASS|PWD))([A-Za-z0-9_]{1,128})=(\"[^\"]*\"|'[^']*'|\S+)")
_LONG_PASS = re.compile(r"(?i)(--(?:password|passwd|pass|pwd))(?:=|\s{1,32})(?!-)" + _Q)
_DB_PROGS = r"(?:mysql(?:dump|admin)?|mariadb(?:-dump)?|mongo(?:sh|dump|restore)?|7z[ar]?|7zz|(?:un)?rar)"  # not psql or redis-cli: there -p is a port (redis-cli -a has its own pattern)
_DB_ATTACHED = re.compile(
    r"(?i)\b(" + _DB_PROGS + r"(?:\.exe)?\b" + _PRE + r"\s)"
    r"([\"']?)(?-i:-p)(?=[^\s\"']|[\"'])(\"[^\"]*\"|'[^']*'|[^\s\"']+)")
# the whole argument is quoted ("-pA B"): everything up to the closing quote is the password
_DB_ATTACHED_Q = re.compile(r"(?i)\b(" + _DB_PROGS + r"(?:\.exe)?\b" + _PRE + r"\s)([\"'])(?-i:-p)" + _INQ)
_RAR_HP = re.compile(r"(?i)\b((?:un)?rar(?:\.exe)?\b" + _PRE + r"\s)([\"']?)(?-i:-hp)(?=[^\s\"']|[\"'])(\"[^\"]*\"|'[^']*'|[^\s\"']+)")
_RAR_HP_Q = re.compile(r"(?i)\b((?:un)?rar(?:\.exe)?\b" + _PRE + r"\s)([\"'])(?-i:-hp)" + _INQ)
_SSHPASS = re.compile(r"(?i)\b(sshpass(?:\.exe)?\s{1,32}(?:" + _PRE + r"\s)?)-p\s{0,32}" + _Q)
_REDIS_A = re.compile(r"(?i)\b(redis-cli(?:\.exe)?\b" + _PRE + r"\s)-a\s{1,32}" + _Q)
_USER_FLAG = r"(?i)\b((?:curl|wget|http|https|httpie|svn|rclone)(?:\.exe)?\b" + _PRE + r"\s(?:--user|--http-user|-u)(?:[ =]\s{0,32}|(?=[^\s=\"'-])))"
_USER_PASS = re.compile(_USER_FLAG + r"([^\s:\"']{1,256}):" + _Q)
_USER_PASS_Q = re.compile(_USER_FLAG + r"([\"'])([^\"':]{1,256}):(?:(?!\2)[^\n]){0,512}\2")
_NET_USE = re.compile(r"(?i)\b(net(?:\.exe)?\s{1,32}use\s{1,32}(?:[A-Za-z]:\s{1,32}|\*\s{1,32})?\\\\\S{1,512}\s{1,32})(?!/)" + _Q)
_NET_USE_USER = re.compile(r"(?i)\b(net(?:\.exe)?\s{1,32}use\b" + _PRE + r"\s/u(?:ser)?:\S{1,256}\s{1,32})(?!/)" + _Q)
_CAP_P = re.compile(r"(?i)\b((?:sqlcmd|(?:un)?zip)(?:\.exe)?\b" + _PRE + r"\s)(?-i:-P)\s{0,32}(?!-)" + _Q)
_OPENSSL_PASS = re.compile(r"((?:^|\s)-pass(?:in|out)?\s{1,32}[\"']?pass:)([^\s\"']{1,512})", re.M)  # build 69 (F6): also at the start of a line
_OPENSSL_PASS_Q = re.compile(r"((?:^|\s)-pass(?:in|out)?\s{1,32}([\"'])pass:)" + _INQ, re.M)
# build 69 (F6): net use with options before the password, net user NAME PASSWORD, winrs -p:PASSWORD
_NET_USE_FLAGS = re.compile(r"(?i)\b(net(?:\.exe)?[ \t]{1,32}use[ \t]{1,32}(?:[A-Za-z]:[ \t]{1,32}|\*[ \t]{1,32})?\\\\\S{1,512}[ \t]{1,32}(?:/[A-Za-z]+(?::\S{0,64})?[ \t]{1,32}){1,8})(?![/&|;])" + _Q)
_NET_USER = re.compile(r"(?i)\b(net(?:\.exe)?[ \t]{1,32}user[ \t]{1,32}(?:\"[^\"\n]{1,256}\"|[^\s/\"']{1,256})[ \t]{1,32})(?![/&|;*])" + _Q)
_WINRS = re.compile(r"(?i)\b(winrs(?:\.exe)?\b" + _PRE + r"\s[-/]p(?:ass(?:word)?)?:)" + _Q)
_SMB_FLAG = r"(?i)\b((?:smbclient|rpcclient)(?:\.exe)?\b" + _PRE + r"\s(?:--user[ =]\s{0,32}|(?-i:-U)\s{0,32}))"
_SMB_USER = re.compile(_SMB_FLAG + r"([^\s%\"']{1,256})%" + _Q)
_SMB_USER_Q = re.compile(_SMB_FLAG + r"([\"'])([^%\"']{1,256})%(?:(?!\2)[^\n]){0,512}\2")
# more programs that take a password on the command line
_PSEXEC = re.compile(r"(?i)\b(psexec(?:64)?(?:\.exe)?\b" + _PRE + r"\s)(?-i:-p)\s{1,32}(?!-)" + _Q)
_PLINK = re.compile(r"(?i)\b((?:plink|pscp|psftp)(?:\.exe)?\b" + _PRE + r"\s)-pw\s{1,32}(?!-)" + _Q)
_CMDKEY = re.compile(r"(?i)\b(cmdkey(?:\.exe)?\b" + _PRE + r"\s/pass:)" + _Q)
_SCHTASKS = re.compile(r"(?i)\b(schtasks(?:\.exe)?\b" + _PRE + r"\s/rp\s{1,32})" + _Q)
_DOCKER_LOGIN = re.compile(r"(?i)\b((?:docker|podman)(?:\.exe)?\s{1,32}login\b" + _PRE + r"\s)-p(?:\s{1,32}|=)(?!-)" + _Q)
_OPENSSL_K = re.compile(r"(?i)\b(openssl(?:\.exe)?\b" + _PRE + r"\s)(?-i:-k)\s{1,32}(?!-)" + _Q)
_SECURE_STRING = re.compile(r"(?i)\b(ConvertTo-SecureString\s{1,32}(?:-String\s{1,32})?)(?!-)" + _Q)
_SECURE_STRING_PIPE = re.compile(r"(\"[^\"\n]{1,512}\"|'[^'\n]{1,512}')(\s{0,32}\|\s{0,32}ConvertTo-SecureString\b)", re.I)

# Python list spellings, as a traceback shows a command: ['curl', '-u', 'bob:pw']. The flag item is followed by its value item.
_LIST_HEAD = r"(['\"](?:[^'\"\n]{0,100}[/\\])?(?i:%s)(?:\.exe)?['\"]\s{0,8},[^\]\n]{0,256}?['\"](?:%s)['\"]\s{0,8},\s{0,8})"
_LIST_VALUE = [re.compile(_LIST_HEAD % (p, f) + r"(['\"])(?:(?!\2)[^\n]){1,512}\2") for p, f in (
    ("sshpass|psexec", "-p"), ("redis-cli", "-a"), ("sqlcmd|zip|unzip", "-P"), ("plink|pscp|psftp", "-pw"),
    ("openssl", "-k|-passin|-passout|-pass"), ("curl|wget|http|https|httpie|svn|rclone", "-u|--user|--http-user"),
    ("smbclient|rpcclient", "-U|--user"))]
_LIST_DOCKER = re.compile(r"(['\"](?:docker|podman)(?:\.exe)?['\"]\s{0,8},\s{0,8}['\"]login['\"]\s{0,8},[^\]\n]{0,256}?['\"](?:-p|--password)['\"]\s{0,8},\s{0,8})(['\"])(?:(?!\2)[^\n]){1,512}\2", re.I)
_LIST_DB = re.compile(r"(['\"](?:[^'\"\n]{0,100}[/\\])?(?i:" + _DB_PROGS + r")(?:\.exe)?['\"]\s{0,8},[^\]\n]{0,256}?['\"]-(?:p|hp))([^'\"\s][^'\"]{0,511})(?=['\"])")
_LIST_LONG = re.compile(r"(?i)(['\"]--(?:password|passwd|pass|pwd)['\"]\s{0,8},\s{0,8})(['\"])(?:(?!\2)[^\n]){1,512}\2")
_NTFY = re.compile(r"(?i)(\bhttps?://(?:[\w\-]+\.)*ntfy(?:\.[\w\-]+)+(?::\d+)?/)([^\s/?#\"']+)")
_STATUS = re.compile(r"\b([45]\d\d)\b")
_ERR_TYPE = re.compile(r"(?i)[\"']?type[\"']?\s*[:=]\s*[\"']([a-z][a-z0-9_.\-]{2,60})[\"']")
_TOKEN = re.compile(r"\"[^\"]*\"|'[^']*'|\S+")
ERROR_KEEP = 80


def _scrub_commands(s: str) -> str:
    s = _URL_PASSWORD.sub(lambda m: f"{m.group(1)}:{PLACEHOLDER}@", s)
    s = _NTFY.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _NET_USE.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _NET_USE_USER.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _NET_USE_FLAGS.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _NET_USER.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _WINRS.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _SSHPASS.sub(lambda m: f"{m.group(1)}-p {PLACEHOLDER}", s)
    s = _DB_ATTACHED_Q.sub(lambda m: f"{m.group(1)}{m.group(2)}-p{PLACEHOLDER}{m.group(2)}", s)
    s = _DB_ATTACHED.sub(lambda m: f"{m.group(1)}{m.group(2)}-p{PLACEHOLDER}", s)
    s = _RAR_HP_Q.sub(lambda m: f"{m.group(1)}{m.group(2)}-hp{PLACEHOLDER}{m.group(2)}", s)
    s = _RAR_HP.sub(lambda m: f"{m.group(1)}{m.group(2)}-hp{PLACEHOLDER}", s)
    s = _REDIS_A.sub(lambda m: f"{m.group(1)}-a {PLACEHOLDER}", s)
    s = _USER_PASS_Q.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}:{PLACEHOLDER}{m.group(2)}", s)
    s = _USER_PASS.sub(lambda m: f"{m.group(1)}{m.group(2)}:{PLACEHOLDER}", s)
    s = _CAP_P.sub(lambda m: f"{m.group(1)}-P {PLACEHOLDER}", s)
    s = _OPENSSL_PASS_Q.sub(lambda m: m.group(1) + PLACEHOLDER + m.group(2), s)
    s = _OPENSSL_PASS.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _SMB_USER_Q.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}%{PLACEHOLDER}{m.group(2)}", s)
    s = _SMB_USER.sub(lambda m: f"{m.group(1)}{m.group(2)}%{PLACEHOLDER}", s)
    s = _PSEXEC.sub(lambda m: f"{m.group(1)}-p {PLACEHOLDER}", s)
    s = _PLINK.sub(lambda m: f"{m.group(1)}-pw {PLACEHOLDER}", s)
    s = _CMDKEY.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _SCHTASKS.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _DOCKER_LOGIN.sub(lambda m: f"{m.group(1)}-p {PLACEHOLDER}", s)
    s = _OPENSSL_K.sub(lambda m: f"{m.group(1)}-k {PLACEHOLDER}", s)
    s = _SECURE_STRING.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _SECURE_STRING_PIPE.sub(lambda m: PLACEHOLDER + m.group(2), s)
    for rx in _LIST_VALUE:
        s = rx.sub(lambda m: f"{m.group(1)}{m.group(2)}{PLACEHOLDER}{m.group(2)}", s)
    s = _LIST_DOCKER.sub(lambda m: f"{m.group(1)}{m.group(2)}{PLACEHOLDER}{m.group(2)}", s)
    s = _LIST_LONG.sub(lambda m: f"{m.group(1)}{m.group(2)}{PLACEHOLDER}{m.group(2)}", s)
    s = _LIST_DB.sub(lambda m: m.group(1) + PLACEHOLDER, s)
    s = _LONG_PASS.sub(lambda m: f"{m.group(1)} {PLACEHOLDER}", s)
    s = _ENV_PASS.sub(lambda m: f"{m.group(1)}={PLACEHOLDER}", s)
    return s


def command_summary(command: object) -> tuple[str, int]:
    """(program name, number of arguments) of a command line: all the log and the problem report keep of a command, because a command can
    carry a password in a form no pattern lists. Leading NAME=value words are skipped without being read; the name has no folder and no
    extension."""
    try:
        toks = _TOKEN.findall(str(command or ""))
        while toks and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
            toks.pop(0)
        if not toks:
            return "", 0
        prog = toks[0].strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
        if prog.endswith((".exe", ".cmd", ".bat", ".ps1", ".sh", ".py")):
            prog = prog.rsplit(".", 1)[0]
        if not re.fullmatch(r"[a-z0-9_.+\-]{1,40}", prog):
            prog = "?"
        return prog, len(toks) - 1
    except Exception:
        return "", 0


def error_brief(text: object) -> str:
    """A provider error as `HTTP <status> <type>: <at most 80 scrubbed characters>`. The status and type are kept when the text has them;
    the rest is scrubbed first and cut after, so a cut can never leave half of a key behind."""
    try:
        raw = text if isinstance(text, str) else str(text or "")
        status, etype = _STATUS.search(raw), _ERR_TYPE.search(raw)
        body = " ".join(scrub(raw).split())
        head = (f"HTTP {status.group(1)}" if status else "") + (f" {etype.group(1)}" if etype else "")
        return (head + (": " if head else "") + body[:ERROR_KEEP]).strip()
    except Exception:
        return PLACEHOLDER


def is_secret_name(name: object) -> bool:
    return isinstance(name, str) and bool(_SECRET_NAME.search(name))


def _spellings(value: str) -> tuple[str, ...]:
    forms = {value, json.dumps(value)[1:-1], quote(value, safe=""), quote_plus(value), value.replace("\\", "\\\\"),
             html.escape(value), html.escape(value, quote=False), json.dumps(value, ensure_ascii=True)[1:-1]}
    return tuple(sorted((f for f in forms if len(f) >= MIN_REGISTERED), key=len, reverse=True))


def register(value: object, *, pinned: bool = False) -> bool:
    """Scrub this value from now on, wherever it shows up. A value that is too short to be told from ordinary text is ignored.
    Returns True when the value is registered (a caller that must not go on without it, the login vault, checks this). `pinned=True`
    (build 69, B5) keeps it through clear_registered(); only unregister() removes it."""
    if not isinstance(value, str) or len(value) < MIN_REGISTERED:
        return False
    try:
        forms = _spellings(value)
        with _lock:
            _registered[value] = forms
            if pinned:
                _pinned.add(value)
        return True
    except Exception:
        return False


def is_registered(value: object) -> bool:
    with _lock:
        return isinstance(value, str) and value in _registered


def unregister(value: object) -> None:
    with _lock:
        if isinstance(value, str):
            _registered.pop(value, None)
            _pinned.discard(value)


def clear_registered() -> None:
    """Forget every registered value except the pinned ones (the login vault's: they stay until the app closes or the entry is deleted)."""
    with _lock:
        for v in [v for v in _registered if v not in _pinned]:
            del _registered[v]


def scrub_registered(value: object):
    """A copy of a string or nested dict/list/tuple with only the REGISTERED values (and their spellings) replaced. Unlike scrub_obj it
    touches nothing else and drops no key, so it is safe on every event and message that must keep its shape (build 69, B5)."""
    with _lock:
        forms = sorted({f for fs in _registered.values() for f in fs}, key=len, reverse=True)
    if not forms:
        return value

    def walk(v, depth=0):
        if depth > 20:
            return PLACEHOLDER
        if isinstance(v, str):
            for f in forms:
                if f in v:
                    v = v.replace(f, PLACEHOLDER)
            return v
        if isinstance(v, dict):
            return {(walk(k, depth + 1) if isinstance(k, str) else k): walk(x, depth + 1) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [walk(x, depth + 1) for x in v]
        return v
    try:
        return walk(value)
    except Exception:
        return PLACEHOLDER


def registered_count() -> int:
    with _lock:
        return len(_registered)


def _exact_values() -> list[str]:
    """Every exact secret to remove, longest first: registered values (with their spellings) and secret-named environment values."""
    with _lock:
        out = [f for forms in _registered.values() for f in forms]
    try:
        for name, val in os.environ.items():
            if len(val) >= MIN_ENV_VALUE and _ENV_SECRET_NAME.search(name) and not val.isdigit():
                out.append(val)
    except Exception:
        pass
    return sorted(set(out), key=len, reverse=True)


def _home_text() -> list[str]:
    try:
        from pathlib import Path
        h = str(Path.home())
        return [h, h.replace("\\", "/")] if len(h) > 3 else []
    except Exception:
        return []


def scrub(text: object, *, paths: bool = False) -> str:
    """`text` with secrets replaced by [redacted]. `paths=True` also writes this user's home folder as ~ (for a file that leaves the
    computer, such as the problem report)."""
    if text is None:
        return ""
    try:
        s = text if isinstance(text, str) else str(text)
        s = _scrub_commands(s)   # before audit.redact, which rewrites URLs and would hide the user:password form
        for v in _exact_values():
            if v in s:
                s = s.replace(v, PLACEHOLDER)
        from .audit import redact as audit_redact
        s = audit_redact(s)
        s = _EXTRA_KEYS.sub(PLACEHOLDER, s)
        s = _JWT.sub(PLACEHOLDER, s)
        s = _TELEGRAM.sub(PLACEHOLDER, s)
        if paths:
            for h in _home_text():
                s = re.sub(re.escape(h), "~", s, flags=re.IGNORECASE)
        return s
    except Exception:
        return PLACEHOLDER


def scrub_obj(value: object, *, paths: bool = False, _depth: int = 0):
    """A copy of a nested value with every string scrubbed and every value under a secret-named key dropped (replaced by [redacted])."""
    if _depth > 12:
        return PLACEHOLDER
    if isinstance(value, str):
        return scrub(value, paths=paths)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            key = scrub(k, paths=paths) if isinstance(k, str) else str(k)
            if is_secret_name(k) and not isinstance(v, (bool, int, float)) and v not in (None, "", [], {}):
                out[key] = PLACEHOLDER
            else:
                out[key] = scrub_obj(v, paths=paths, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        return [scrub_obj(v, paths=paths, _depth=_depth + 1) for v in list(value)[:500]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return scrub(str(value), paths=paths)


__all__ = ["PLACEHOLDER", "clear_registered", "command_summary", "error_brief", "is_registered", "is_secret_name", "register", "registered_count", "scrub", "scrub_obj", "scrub_registered", "unregister"]
