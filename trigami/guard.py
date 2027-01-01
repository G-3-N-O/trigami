"""Path handling shared by the policy and the tools.

Pieces:

* `resolve_path` / `resolve_in_jail`: syntax checks (UNC, ADS, drive-relative,
  reserved names) and full resolution (`..`, symlinks, junctions).
* `RootSet`: allowed roots, each "ro" or "rw", plus the special "*" (whole
  machine). The longest matching resolved prefix decides.
* `HardDeny`: harness-owned paths (config, policy files, audit log, model
  registry, secrets, the harness's own code and Python environment) that NO
  profile can open or change, including braveheart and "*".
* `PathGuard`: ties them together in the fixed order hard-deny, roots, mode,
  and scans shell command text for paths it cannot trust.
"""

from __future__ import annotations

import itertools
import ipaddress
import os
import re
import site
import sys
import sysconfig
from pathlib import Path
from typing import Iterable

from . import brand

IS_WINDOWS = os.name == "nt"

WILDCARD = "*"
RO, RW = "ro", "rw"

_RESERVED_WIN_NAMES = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}

_BACKSLASH = chr(92)
_UNC_PREFIX = _BACKSLASH * 2


def _norm(p: Path) -> Path:
    return Path(os.path.normcase(str(p)))


def _is_unc_text(raw: str) -> bool:
    """UNC and device prefixes in any slash mix (two slashes, slash-backslash,
    backslash-slash, device prefixes): normalize `/` first, then test."""
    return raw.replace("/", _BACKSLASH).startswith(_UNC_PREFIX)


def _is_device_text(raw: str) -> bool:
    """A Windows device or extended-length prefix (backslash backslash, then ? or .), in any slash mix."""
    t = raw.replace("/", _BACKSLASH)
    return t.startswith(_UNC_PREFIX) and t[2:3] in ("?", ".")


def _has_unc_drive(target: Path) -> bool:
    text = str(target)
    return text.startswith((_UNC_PREFIX, "//")) or os.path.splitdrive(text)[0].startswith(_UNC_PREFIX)


def _own_host_names() -> set[str]:
    names: set[str] = set()
    try:
        import socket
        names.add(socket.gethostname())
    except Exception:
        pass
    names.add(os.environ.get("COMPUTERNAME", ""))
    out: set[str] = set()
    for n in names:
        n = n.strip().rstrip(".").lower()
        if n:
            out.add(n)
            out.add(n.split(".")[0])
    return out


_OWN_ADDRS: frozenset | None = None


def _own_addresses() -> frozenset:
    """This machine's own IP addresses, from a lookup of its OWN name only (never a lookup of the host being checked), cached. A
    failed lookup gives an empty set: it only means fewer addresses are refused here; loopback and the names are still refused."""
    global _OWN_ADDRS
    if _OWN_ADDRS is None:
        found: set = set()
        try:
            import socket
            for info in socket.getaddrinfo(socket.gethostname(), None):
                try:
                    ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
                    found.add(ip.ipv4_mapped or ip if ip.version == 6 else ip)
                except ValueError:
                    pass
        except Exception:
            pass
        _OWN_ADDRS = frozenset(found)
    return _OWN_ADDRS


def _is_loopback_host(host: str) -> bool:
    """True when the UNC host names this machine in any form, or cannot be told apart from it (fail closed). The host itself is
    never looked up: names are compared as text, and addresses against this machine's own (see `_own_addresses`)."""
    h = host.strip().rstrip(".").lower()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if h in ("", "?", ".", "localhost", "localhost.localdomain") or h.endswith(".localhost"):
        return True
    if "@" in h:
        return True  # a WebDAV host form (localhost@80, host@SSL@443): the redirector, not SMB, and too easy to point back here
    own = _own_host_names()
    if h in own or h.split(".")[0] in own:
        return True  # this machine's name, bare or qualified (host.local, host.lan)
    if h.endswith(".ipv6-literal.net"):
        lit = h[: -len(".ipv6-literal.net")].replace("-", ":").replace("s", "%", 1)
        try:
            ip = ipaddress.ip_address(lit.split("%", 1)[0])
        except ValueError:
            return True  # a literal that cannot be read is treated as this machine
    else:
        try:
            ip = ipaddress.ip_address(h)
        except ValueError:
            try:  # 127.1, 2130706433, 0x7f000001 and the other numeric spellings of an IPv4 address
                import socket
                ip = ipaddress.ip_address(socket.inet_aton(h))
            except (OSError, ValueError):
                return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified or ip in _own_addresses()  # also this machine's own LAN addresses


def unc_refusal(text: str, roots: "RootSet") -> str:
    """'' or the reason a UNC target is refused whatever the roots say: it names this machine (loopback, its own name, a dot or
    a question mark as the host: the local disk would slip past every local protection), or an administrative share (a share
    name ending in a dollar sign) that no configured root is exactly. Text only, so it can run before anything touches the network."""
    t = str(text).replace("/", _BACKSLASH)
    if not t.startswith(_UNC_PREFIX):
        return ""
    segs = t[2:].split(_BACKSLASH)
    host, share = segs[0], (segs[1] if len(segs) > 1 else "")
    if _is_loopback_host(host):
        return "UNC paths to this machine are not allowed"
    if share.endswith("$"):
        want = os.path.normcase(_UNC_PREFIX + host + _BACKSLASH + share)
        for r, _m in roots.roots:
            if _has_unc_drive(r) and os.path.normcase(str(r)).rstrip(_BACKSLASH) == want:
                return ""
        return "UNC administrative shares are not allowed"
    return ""


def resolve_path(base: Path, raw: object, *, allow_unc: bool = False) -> tuple[Path | None, str]:
    """Syntax-check `raw` and resolve it against `base`. No jail is applied here.

    Resolution follows symlinks and Windows junctions for every existing
    component, so a link that points elsewhere is seen for what it is. UNC and
    device paths are rejected both as text and after resolution (a resolved
    target whose drive starts with two backslashes), unless `allow_unc` is set
    because a configured root is itself UNC.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None, "path must be a non-empty string"
    if "\x00" in raw:
        return None, "path contains a NUL byte"
    if _is_device_text(raw) or (not allow_unc and _is_unc_text(raw)):
        return None, "UNC and device paths are not allowed"  # device prefixes never pass, not even for a UNC root
    rest = raw
    if IS_WINDOWS:
        m = re.match(r"^[A-Za-z]:", raw)
        if m:
            if not re.match(r"^[A-Za-z]:[\\/]", raw):
                return None, "drive-relative paths are not allowed"
            rest = raw[2:]
        if ":" in rest:
            return None, "alternate data streams are not allowed"
        for part in re.split(r"[\\/]", rest):
            stem = part.rstrip(". ").split(".")[0].lower()
            if stem in _RESERVED_WIN_NAMES:
                return None, "reserved device names are not allowed"
    try:
        target = (Path(base).resolve() / raw).resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        return None, f"cannot resolve path: {type(exc).__name__}"
    if _is_device_text(str(target)) or (not allow_unc and _has_unc_drive(target)):
        return None, "UNC and device paths are not allowed"
    return target, ""


def resolve_in_jail(root: Path, raw: object) -> tuple[Path | None, str]:
    """Resolve `raw` against `root`. Returns (path, "") or (None, reason)."""
    target, why = resolve_path(root, raw, allow_unc=_has_unc_drive(Path(root)))
    if target is None:
        return None, why
    root_real = Path(root).resolve()
    if not _norm(target).is_relative_to(_norm(root_real)):
        return None, "path escapes the workspace"
    return target, ""


class RootSet:
    """Allowed roots. Each entry is (path, "ro"|"rw"); path "*" is the whole machine."""

    def __init__(self, entries: Iterable[tuple[str | os.PathLike, str]]):
        self.roots: list[tuple[Path, str]] = []
        self.wildcard: str | None = None  # mode of "*", if present
        for path, mode in entries:
            if mode not in (RO, RW):
                raise ValueError(f"root mode must be 'ro' or 'rw', not {mode!r}")
            if str(path) == WILDCARD:
                if self.wildcard != RW:  # rw wins over ro for duplicates of "*"
                    self.wildcard = mode
                continue
            self.roots.append((Path(path).resolve(), mode))

    @property
    def has_wildcard(self) -> bool:
        return self.wildcard is not None

    @property
    def has_unc(self) -> bool:
        """True when a configured root is itself a UNC or device path."""
        return any(_has_unc_drive(r) for r, _m in self.roots)

    def find(self, target: Path) -> tuple[str | None, Path | None]:
        """Mode and root of the longest resolved prefix containing `target`."""
        t = _norm(target)
        unc = _has_unc_drive(target)  # build 71: a UNC target is judged by the configured UNC roots only, never by `*`
        best: tuple[int, str, Path] | None = None
        for root, mode in self.roots:
            if unc and not _has_unc_drive(root):
                continue
            r = _norm(root)
            if t == r or t.is_relative_to(r):
                depth = len(r.parts)
                # The same root listed twice: the stricter (ro) entry wins.
                if best is None or depth > best[0] or (depth == best[0] and mode == RO):
                    best = (depth, mode, root)
        if best is not None:
            return best[1], best[2]
        if self.wildcard is not None and not unc:
            return self.wildcard, None
        return None, None


def _short_name(path: str) -> str:
    """The 8.3 short form of an existing Windows path ('' elsewhere or on failure)."""
    if not IS_WINDOWS:
        return ""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
        return buf.value if 0 < n < len(buf) else ""
    except Exception:
        return ""


def _path_options(path: Path) -> list[list[str]]:
    """For each component of `path`, its spellings: the long name plus (Windows) the
    8.3 short name when it differs."""
    parts = Path(path).parts
    choices: list[list[str]] = []
    for i, part in enumerate(parts):
        options = [part]
        if IS_WINDOWS and i > 0:
            short = _short_name(str(Path(*parts[: i + 1])))
            if short:
                tail = short.replace("/", _BACKSLASH).rstrip(_BACKSLASH).split(_BACKSLASH)[-1]
                if tail.lower() != part.lower():
                    options.append(tail)
        choices.append(options)
    return choices


_MAX_MIXES = 8  # past this many two-way components the full product is too big


def _path_spellings(path: Path) -> list[str]:
    """Every spelling of `path` a shell command could use: the long form, plus
    (Windows) each mix of long and 8.3 short names for its components. Paths with
    more than _MAX_MIXES two-way components get the all-long and all-short forms
    here; HardDeny matches every mix of them with a component regex instead."""
    spellings = [str(path)]
    if not IS_WINDOWS:
        return spellings
    choices = _path_options(path)
    mixes = [c for c in choices if len(c) > 1]
    if len(mixes) > _MAX_MIXES:
        spellings.append(str(Path(*[c[-1] for c in choices])))
        return spellings
    for combo in itertools.product(*choices):
        spellings.append(str(Path(*combo)))
    return spellings


def _is_shared_system_dir(path: Path) -> bool:
    """A POSIX top-level folder such as /usr: shared by the whole system, so it is
    neither a useful text needle nor a PATH entry that can be dropped."""
    return not IS_WINDOWS and len(Path(path).parts) <= 2


def harness_env_dirs() -> list[Path]:
    """Folders whose programs (python, pip, pytest...) belong to the environment the
    harness runs in: the prefix trees, their Scripts or bin folders and the user
    site's scripts folder. Shared system folders such as /usr are left out."""
    out: list[Path] = []
    for prefix in {sys.prefix, sys.base_prefix}:
        try:
            p = Path(prefix).resolve()
        except (OSError, ValueError, RuntimeError):
            continue
        if not _is_shared_system_dir(p):
            out += [p, p / "Scripts", p / "bin"]
    extra: list[Path] = []
    try:
        base = Path(site.getuserbase())
        extra += [base / "Scripts", base / "bin"]
    except Exception:
        pass
    try:
        extra.append(Path(site.getusersitepackages()).parent / "Scripts")
    except Exception:
        pass
    for e in extra:
        try:
            out.append(e.resolve())
        except (OSError, ValueError, RuntimeError):
            pass
    return out


def _is_env_name(name: str) -> bool:
    return name.lower().startswith(".env")


def _code_and_env_trees() -> list[Path]:
    """The harness's own code and the Python environment it runs in: the
    package folder, sys.prefix and every site-packages directory."""
    found: list = [Path(__file__).resolve().parent, sys.prefix]
    try:
        found += site.getsitepackages()
    except Exception:  # some embedded or frozen interpreters lack this
        pass
    try:
        found.append(site.getusersitepackages())
    except Exception:
        pass
    for key in ("purelib", "platlib"):
        try:
            found.append(sysconfig.get_paths()[key])
        except Exception:
            pass
    try:  # the staged copies of extension code and their data: the model's tools must not edit them
        from .extensions.process import ext_root
        found.append(ext_root())
    except Exception:
        pass
    from .frozen import install_dir
    if install_dir() is not None:  # packaged: the installed exe's folder (the code dirs above are a temp unpack)
        found.append(install_dir())
    out: list[Path] = []
    for f in found:
        try:
            p = Path(f).resolve()
        except (OSError, ValueError, RuntimeError):
            continue
        if p not in out:
            out.append(p)
    return out


# ---- whole-text matching helpers ---------------------------------------------

# Straight and curly quotes: PowerShell treats U+2018..U+201F as quote marks.
_CURLY_QUOTES = "\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f"
_STRIP_CHARS_RE = re.compile("[\"'`^" + _CURLY_QUOTES + "]")
_WILD_TEXT = "*?["
_GLOB_BUDGET = 300_000  # comparisons per scan; past this the scan fails closed
_FIRST_BOUNDARY = " \t=:>(,"  # where a path can start inside a word


def _flat_text(text: str) -> str:
    """Lower case, backslashes to slashes, quotes and carets removed, slashes collapsed."""
    t = _STRIP_CHARS_RE.sub("", text.lower().replace("\\", "/"))
    return re.sub(r"/+", "/", t)


def _fold_components(t: str) -> str:
    """Resolve `.` and `seg/..` components and drop one trailing dot per folder name
    (Windows ignores it), the way the OS would before it opens the path. Linear."""
    if "." not in t:
        return t
    out: list[str] = []
    for idx, comp in enumerate(t.split("/")):
        if comp == "." and idx > 0:
            continue
        if comp == ".." and out and out[-1] != "..":
            if len(out) == 1:
                out[0] = ""  # `c:/..` is the root: keep the leading slash, drop the rest
            else:
                out.pop()
            continue
        if comp.endswith(".") and not comp.endswith("..") and comp != ".":
            comp = comp[:-1]
        out.append(comp)
    return "/".join(out)


def _text_variants(text: str) -> list[str]:
    """The flat text, and the same text with dot segments folded (when that differs)."""
    flat = _flat_text(text)
    folded = _fold_components(flat)
    return [flat] if folded == flat else [flat, folded]


def _is_name_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_~-."


def _left_ok(text: str, i: int, driveless: bool) -> bool:
    """The match at `i` does not continue a longer name. A drive-less needle may
    follow a one-letter drive component (`c:` is non-name already; `/c`, `/mnt/c`
    and `/cygdrive/c` are the mount spellings)."""
    if i == 0 or not _is_name_char(text[i - 1]):
        return True
    return driveless and text[i - 1].isalpha() and (i == 1 or not _is_name_char(text[i - 2]))


def _right_ok(text: str, j: int) -> bool:
    return j >= len(text) or not (text[j].isalnum() or text[j] in "_~-")


def _find_path(text: str, needle: str, *, right: bool) -> bool:
    driveless = needle.startswith("/")
    start = 0
    while True:
        i = text.find(needle, start)
        if i < 0:
            return False
        if _left_ok(text, i, driveless) and (not right or _right_ok(text, i + len(needle))):
            return True
        start = i + 1


def _find_exact(text: str, needle: str) -> bool:
    """The needle is the whole path piece: followed by the end, or by one slash and then
    the end or a non-name character (not by `/name`)."""
    driveless = needle.startswith("/")
    start = 0
    while True:
        i = text.find(needle, start)
        if i < 0:
            return False
        j = i + len(needle)
        if j < len(text) and text[j] == "/":
            j += 1
        if _left_ok(text, i, driveless) and (j >= len(text) or not _is_name_char(text[j])):
            return True
        start = i + 1


_GLOB_RE_CACHE: dict = {}
_ANY = re.compile("[^/]*", re.S)


def _glob_comp_re(pat: str):
    """One path component with `*`, `?` and `[...]` as a regex (a `*` does not cross
    a slash). Few stars and short names only, so matching stays cheap; anything else
    becomes match-anything (fails closed)."""
    rx = _GLOB_RE_CACHE.get(pat)
    if rx is not None:
        return rx
    out: list[str] = []
    stars = 0
    i = 0
    while i < len(pat):
        c = pat[i]
        if c == "*":
            while i + 1 < len(pat) and pat[i + 1] == "*":
                i += 1
            out.append("[^/]*")
            stars += 1
        elif c == "?":
            out.append("[^/]")
        elif c == "[" and pat.find("]", i + 2) != -1:
            j = pat.find("]", i + 2)
            body = pat[i + 1: j]
            neg = body[0] in "!^" and len(body) > 1
            if neg:
                body = body[1:]
            body = re.sub(r"([\\\[\]^])", r"\\\1", body)
            out.append("[" + ("^" if neg else "") + body + "]")
            i = j
        else:
            out.append(re.escape(c))
        i += 1
    if stars > 3 or len(pat) > 80:
        rx = _ANY
    else:
        try:
            rx = re.compile("".join(out), re.S)
        except re.error:
            rx = _ANY
    if len(_GLOB_RE_CACHE) > 4096:
        _GLOB_RE_CACHE.clear()
    _GLOB_RE_CACHE[pat] = rx
    return rx


class _Budget(Exception):
    pass


def _glob_scan(text: str, paths: list, *, ancestors: bool) -> bool:
    """True when a wildcard path piece in `text` could name one of `paths` (or, with
    `ancestors`, be exactly one of their parent folders). `paths` is a list of paths,
    each a list of components, each a tuple of spellings. Matching is component by
    component: `*` and `?` stay inside one name, `**` spans folders. The pieces are
    tried from every word start, so folder names with spaces still match."""
    budget = [_GLOB_BUDGET]
    try:
        for seg in re.split(r"[\n\r;|&<>]+", text):
            if not any(c in seg for c in _WILD_TEXT):
                continue
            comps = seg.split("/")
            for i, comp in enumerate(comps):
                starts = [0] + [q + 1 for q, ch in enumerate(comp) if ch in _FIRST_BOUNDARY]
                for st in starts[-60:]:
                    first = comp[st:]
                    for path in paths:
                        if ancestors:
                            low = 3 if path[0] == ("",) else 2
                            cands = [path[:m] for m in range(low, len(path))]
                        else:
                            cands = [path]
                        for cand in cands:
                            if _chain(comps, i, first, cand, ancestors, budget):
                                return True
        return False
    except _Budget:
        return True


def _chain(comps: list, i: int, first: str, path: list, ancestors: bool, budget: list) -> bool:
    k = len(path)

    def matches(t: str, options) -> bool:
        rx = _glob_comp_re(t)
        return any(rx.fullmatch(o) for o in options)

    def rec(ti: int, j: int) -> bool:
        budget[0] -= 1
        if budget[0] < 0:
            raise _Budget
        if j == k:
            return not ancestors
        if ti >= len(comps):
            return False
        t = first if ti == i else comps[ti]
        if t == "**":
            return any(rec(ti + 1, j + skip) for skip in range(0, k - j + 1))
        if j < k - 1:
            return matches(t, path[j]) and rec(ti + 1, j + 1)
        cuts = [c for c in range(1, min(len(t), 260) + 1) if c == len(t) or t[c].isspace()][-40:]
        for cut in cuts:
            if not matches(t[:cut], path[j]):
                continue
            if not ancestors:
                return True
            rest = t[cut:]
            if rest:
                if ti == len(comps) - 1:
                    return True
                continue
            nxt = comps[ti + 1:]
            if not nxt or (len(nxt) == 1 and (nxt[0] == "" or nxt[0][0].isspace())):
                return True
        return False

    return rec(i, 0)



def _package_family_name() -> str | None:
    """The package family name when the process runs inside an MSIX package, else None (not Windows, not packaged, any error)."""
    if not IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        fn = ctypes.WinDLL("kernel32").GetCurrentPackageFamilyName
        fn.argtypes = [ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
        fn.restype = wintypes.LONG
        n = wintypes.UINT(0)
        if fn(ctypes.byref(n), None) != 122 or not 0 < n.value <= 256:  # ERROR_INSUFFICIENT_BUFFER carries the length
            return None  # 15700 (APPMODEL_ERROR_NO_PACKAGE) and anything else: not packaged
        buf = ctypes.create_unicode_buffer(n.value)
        if fn(ctypes.byref(n), buf) != 0:
            return None
        return buf.value or None
    except Exception:
        return None


_KEY_ENTRY_LIMIT = 64  # most entries of the key folder looked at when finding where the package redirects them


def _key_dir_spellings(key_file: Path) -> list[Path]:
    """Every resolved spelling of the Wisdom key folder. Inside a packaged app (MSIX) Windows redirects files under
    %LOCALAPPDATA% one by one: the folder resolves to itself while a file in it resolves into the package's own
    cache. So the folder is taken (1) directly and as the parent of the resolved key file, (2) as the parent of each
    resolved existing entry (bounded count; origin-*.sealed exist when approval.key does not), and (3) as the package
    cache folder named from the package family name, whatever files exist. Each source fails on its own."""
    out: list[Path] = []

    def add(cand) -> None:
        if cand not in out:
            out.append(cand)

    key_file = Path(key_file)
    for get in (lambda: key_file.parent.resolve(), lambda: key_file.resolve().parent):
        try:
            add(get())
        except Exception:
            pass
    try:
        with os.scandir(key_file.parent) as it:
            for i, entry in enumerate(it):
                if i >= _KEY_ENTRY_LIMIT:
                    break
                try:
                    add((key_file.parent / entry.name).resolve().parent)
                except Exception:
                    pass
    except Exception:
        pass
    try:
        pfn = _package_family_name()
        base = os.environ.get("LOCALAPPDATA")
        if pfn and base and re.fullmatch(r"[A-Za-z0-9._-]+", pfn):
            add((Path(base) / "Packages" / pfn / "LocalCache" / "Local" / key_file.parent.name).resolve())
    except Exception:
        pass
    return out


class HardDeny:
    """Paths no profile may touch. Checked first, by fully resolved path."""

    # Extra substrings that make a shell command a locked confirm.
    # Credential-store tools and names join the harness needles (1.21): a local command that mentions
    # one is a locked confirm, so the model cannot be walked to a saved login or the stored password.
    EXTRA_NEEDLES = brand.PROTECTED_NEEDLES
    SECRET_STORE_NEEDLES = (
        "cmdkey", "vaultcmd", "credread", "passwordvault", "credentialmanager", "secret-tool",
        "find-generic-password", "find-internet-password", "askpass", "remote:password", "trigami share",
        "trigamiwisdomkey", "trigami wisdom", "approval-key",  # the Wisdom approval key (OS store service, fallback folder, account)
    )
    # File names (token basenames) that make a shell command a locked confirm.
    NAME_NEEDLES = frozenset({"models.toml", "models.json", "config.toml", "audit.jsonl"})
    NAME_FRAGMENTS = ("ledger",)
    # The fallback spend-cap files (settings with the daily cap, the count, its lock). Braveheart switches the
    # path rules off but still refuses writes to these, so a runaway model cannot raise or reset its own cap.
    SPEND_NAMES = ("fallback.json", "fallback-usage.json", "fallback-usage.lock",
                   "usage-ledger.jsonl", "usage-prices.json",  # the usage records and price table (1.20) too
                   "api-spend.json", "api-spend.lock",  # the monthly Claude API total (build 31)
                   "tool-folders.json")  # the tool-folder list (piece 5): the model must not widen it, even under Braveheart
    # Braveheart also refuses writes to these files of the config home: the global config (it holds the monthly
    # Claude API cap), the GUI's own file (it holds the page's auth token) and the GUI's log. `logs/gui.log` is
    # relative to the home. A bare name in a shell command counts only when the command also names the config home.
    # Build 60: braveheart.on (it brings Braveheart back at the next launch) and the whole projects/ folder (the per-project
    # policy files hold shell, web and bot_bypass settings) are protected too: an agent must not grant itself either one.
    # Build 84: braveheart-lines.json (the Braveheart restriction lines) is guarded exactly like braveheart.on.
    CONFIG_NAMES = ("config.toml", "gui.json", "logs/gui.log", "worker.json", "braveheart.on", "braveheart-lines.json",
                    "quantlink.json", "installer-choices.json", "installer-choices.applied.json")  # build 104: sharing consent and the installer choice
    CONFIG_TREE_NAMES = ("projects", "remote", "lessons", "pcsync")  # build 61: remote/ (hosts, scratch list, keys); lessons/ is Wisdom, whose only writer is save_lesson; pcsync/ (build 104) holds the PC sync folder choice
    # Walking a protected tree to find hard links gives up (and fails closed) past this.
    MAX_LINK_SCAN = 20000

    def __init__(self, trees: Iterable = (), files: Iterable = (), env_dirs: Iterable = (),
                 write_trees: Iterable = ()):
        self.trees = [Path(p).resolve() for p in trees]
        self.files = [Path(p).resolve() for p in files]
        self.env_dirs = [Path(p).resolve() for p in env_dirs]
        # Trees that may be read but never written, and where no new file may be created.
        self.write_trees = [Path(p).resolve() for p in write_trees]
        self.ssh_guard = False
        self.spend_files: list[Path] = []
        self.config_files: list[Path] = []
        self.config_trees: list[Path] = []
        self.key_dirs: list[Path] = []  # the Wisdom approval key's folder (fallback key file): no tool reads or writes there
        # H2: LOCALAPPDATA\Packages and the key folder's name. Any <that>\<package>\LocalCache\Local\<name> folder is the key
        # folder as a package redirects it, including one that did not exist when the policy was built.
        self.key_pkg_base: Path | None = None
        self.key_pkg_name: str = ""
        self.home: Path | None = None  # build 68: the config home itself (set by `build`), for the relative-`.trigami` check
        # What every sandboxed Python loads first (pyhook.py): never written, never a project root. Not one of the write trees,
        # whose parents the shell scan protects too.
        self.hook_dirs: list[Path] = []
        self._needle_cache: list[str] | None = None
        self._write_needle_cache: list[str] | None = None
        self._ancestor_cache: list[str] | None = None
        self._write_env_cache: list[str] | None = None
        self._ancestor_env_cache: list[str] | None = None
        self._read_deep: list = []
        self._read_comps: list = []
        self._write_deep: list = []
        self._write_comps: list = []

    @classmethod
    def build(cls, home: str | os.PathLike, registry_path: str | os.PathLike | None = None,
              extra: Iterable = ()) -> "HardDeny":
        """The default set: config home (global config, per-project policies, audit
        log, spend ledger, secrets), the model registry, .env files next to the
        harness, its config and its registry, and (write-protected) the harness's
        own package folder, sys.prefix and site-packages."""
        files: list = []
        env_dirs: list = [home]
        repo = Path(__file__).resolve().parent.parent
        candidates: list = [registry_path] if registry_path else []
        env_models = os.environ.get("TRIGAMI_MODELS")
        if env_models:
            candidates.append(env_models)
        for base in (repo, Path.cwd()):
            candidates += [base / "models.toml", base / "models.json"]
        for c in candidates:
            files.append(c)
            env_dirs.append(Path(c).parent)
        env_dirs.append(repo)
        # Key files of the configured network machines, and the user's ~/.ssh when any machine exists.
        from .remote.store import credential_files, has_hosts
        files += credential_files(Path(home))
        machines = has_hosts(Path(home))
        ssh_dir = [Path.home() / ".ssh"] if machines else []
        key_dir: list = []
        key_real: list = []
        pkg_base = key_name = None
        try:  # the Wisdom approval key file (used only when no OS secret store works) is protected like the config home
            from .wisdom import _key_file
            key_dir = [_key_file().parent]
            key_name = key_dir[0].name
            pkg_base = key_dir[0].parent.resolve() / "Packages"
        except Exception:
            pass
        try:  # every spelling (package cache included); a failure here leaves the plain folder protected
            key_real = _key_dir_spellings(_key_file())
        except Exception:
            key_real = []
        # H1: every spelling is a protected tree for the normal checks too (and the hard-link scan), not only for Braveheart
        hard = cls(trees=[home, *ssh_dir, *key_dir, *key_real, *extra], files=files, env_dirs=env_dirs,
                   write_trees=_code_and_env_trees())
        if pkg_base is not None and key_name:
            hard.key_pkg_base = _norm(pkg_base)
            hard.key_pkg_name = os.path.normcase(key_name)
        hard.spend_files = [Path(home).resolve() / n for n in cls.SPEND_NAMES]
        hard.config_files = [Path(home).resolve() / n for n in cls.CONFIG_NAMES]
        hard.config_trees = [Path(home).resolve() / n for n in cls.CONFIG_TREE_NAMES] + list(key_real)
        hard.key_dirs = list(key_real)
        hard.home = Path(home).resolve()
        if os.name == "nt":
            from .pyhook import folders
            hard.hook_dirs = folders()
        hard.ssh_guard = machines  # a local ssh-family command is a locked confirm while machines exist (1.21)
        return hard

    def is_key_path(self, target: Path) -> bool:
        r"""True when the resolved `target` is the Wisdom key folder or inside it, in any spelling: the folder itself, its
        package-cache redirection, or any LOCALAPPDATA\Packages\<package>\LocalCache\Local\<folder name> tree."""
        t = _norm(target)
        for k in self.key_dirs:
            n = _norm(k)
            if t == n or n in t.parents:
                return True
        if self.key_pkg_base is not None and self.key_pkg_name:
            try:
                parts = t.relative_to(self.key_pkg_base).parts
            except ValueError:
                return False
            return len(parts) >= 4 and parts[1] == "localcache" and parts[2] == "local" and parts[3] == self.key_pkg_name
        return False

    def check(self, target: Path, *, write: bool = False) -> str:
        """Return a reason when the resolved `target` is protected, else ''."""
        t = _norm(target)
        if self.is_key_path(target):
            return "path is protected harness data"
        for tree in self.trees:
            n = _norm(tree)
            if t == n or t.is_relative_to(n):
                return "path is protected harness data"
        for f in self.files:
            if t == _norm(f):
                return "path is protected harness data"
            try:
                if f.exists() and target.exists() and os.path.samefile(f, target):
                    return "path is protected harness data"
            except OSError:
                pass
        if write:
            for tree in (*self.write_trees, *self.hook_dirs):
                n = _norm(tree)
                if t == n or t.is_relative_to(n):
                    return "path is the harness's own code or Python environment; it cannot be changed"
        if _is_env_name(target.name):
            parent = _norm(target.parent)
            for d in self.env_dirs:
                if parent == _norm(d):
                    return "path is a protected secrets file"
        if self.linked_to_protected(target):
            return "path is a hard link to protected harness data"
        return ""

    def linked_to_protected(self, target: Path) -> bool:
        """A file with more than one hard link might be another name for a
        protected file. Compare it with every protected file (and, failing
        closed on huge trees, every file under a protected tree)."""
        try:
            st = os.stat(target)
        except OSError:
            return False
        if st.st_nlink <= 1 or not os.path.isfile(target):
            return False
        for f in self.files:
            try:
                if os.path.samestat(st, os.stat(f)):
                    return True
            except OSError:
                pass
        seen = 0
        # write_trees are skipped: writing through a hard link is denied outright (PathGuard).
        for tree in self.trees:
            for dirpath, _dirs, names in os.walk(tree):
                for name in names:
                    seen += 1
                    if seen > self.MAX_LINK_SCAN:
                        return True  # too many to compare: fail closed
                    try:
                        if os.path.samestat(st, os.stat(os.path.join(dirpath, name))):
                            return True
                    except OSError:
                        pass
        return False

    def _spelled(self, paths: Iterable) -> set[str]:
        """Normalized needles for each path: the long form, every long/8.3 mix of its
        components, each with and without the drive letter (so `/c/...` also matches).
        Bare drive roots and drive-less single top-level folders (/usr) are left out:
        they would match unrelated text."""
        out: set[str] = set()
        for path in paths:
            for spelling in _path_spellings(Path(path)):
                flat = self._flat(spelling).rstrip("/")
                if not flat:
                    continue
                out.add(flat)
                if re.match(r"^[a-z]:/", flat):
                    out.add(flat[2:])
        return {n for n in out if self._useful_needle(n)}

    @staticmethod
    def _useful_needle(n: str) -> bool:
        if len(n) <= 1 or re.fullmatch(r"[a-z]:", n):
            return False  # bare drive root
        return not (n.startswith("/") and n.count("/") < 2)  # '/usr'

    def _deep(self, paths: Iterable) -> list:
        """Component regexes for paths with too many two-way names for the product:
        every long/8.3 mix in one linear pattern (literal alternatives only)."""
        out = []
        if not IS_WINDOWS:
            return out
        for path in paths:
            choices = _path_options(Path(path))
            if sum(1 for c in choices if len(c) > 1) <= _MAX_MIXES or len(choices) < 2:
                continue
            comps = [sorted({self._flat(o).strip("/") for o in c}) for c in choices]
            if not all(comps) or not re.fullmatch(r"[a-z]:", comps[0][0]):
                continue
            body = "/".join("(?:" + "|".join(re.escape(o) for o in c) + ")" for c in comps[1:])
            out.append((re.compile(re.escape(comps[0][0]) + "/" + body), False))
            out.append((re.compile("/" + body), True))
        return out

    def _comp_paths(self, paths: Iterable) -> list:
        """Each path as components of spellings, for wildcard matching."""
        out = []
        for path in paths:
            if str(path).startswith(("\\\\", "//")):
                continue
            comp = [tuple(dict.fromkeys(self._flat(o).strip("/") for o in c)) for c in _path_options(Path(path))]
            if len(comp) > 1:
                out.append(comp)
        return out

    def _read_paths(self) -> list:
        return [*self.trees, *self.files, *(d / ".env" for d in self.env_dirs)]

    def _needles(self) -> list[str]:
        if self._needle_cache is None:  # computed once: short-name lookups are system calls
            paths = self._read_paths()
            self._needle_cache = sorted(self._spelled(paths))
            self._read_deep = self._deep(paths)
            self._read_comps = self._comp_paths(paths)
        return self._needle_cache

    @staticmethod
    def _flat(text: str) -> str:
        return _flat_text(text)

    @staticmethod
    def _text_hit(text: str, needles, deep, *, right: bool) -> str:
        for needle in needles:
            if _find_path(text, needle, right=right):
                return needle
        for rx, driveless in deep:
            for m in rx.finditer(text):
                if _left_ok(text, m.start(), driveless) and (not right or _right_ok(text, m.end())):
                    return m.group(0)
        return ""

    def is_spend_path(self, target: Path) -> bool:
        """True when the resolved `target` is one of the fallback spend-cap files (also through a link)."""
        t = _norm(target)
        # Windows drops trailing dots and spaces and treats `name::$DATA` as the file itself, and 8.3 short names
        # are another spelling, so inside the config home any name that starts with "fallba", "usage-" or "api-spe" is refused.
        base = target.name.split(":", 1)[0].rstrip(". ").lower()
        for f in self.spend_files:
            if t == _norm(f):
                return True
            if base.startswith(("fallba", "usage-", "api-spe", "tool-fo")) and _norm(target.parent) == _norm(f.parent):
                return True
            try:
                if f.exists() and target.exists() and os.path.samefile(f, target):
                    return True
            except OSError:
                pass
        return False

    def in_home(self, target: Path) -> bool:
        """Build 84: True when the resolved `target` is the config home itself or anything inside it (any file, not only the
        named config files). A project's own `.trigami/scratch` resolves outside the home, so it never lands here."""
        if self.home is None:
            return False
        t, h = _norm(target), _norm(self.home)
        return t == h or h in t.parents

    def in_write_tree(self, target: Path) -> bool:
        """Build 84: True when the resolved `target` is inside the harness's own code or Python environment (the write trees)."""
        t = _norm(target)
        return any(t == _norm(tree) or _norm(tree) in t.parents for tree in self.write_trees)

    def is_config_path(self, target: Path) -> bool:
        """True when the resolved `target` is the global config, the GUI's own file or the GUI's log in the config
        home (also through a link, an alternate data stream or a short name)."""
        t = _norm(target)
        base = target.name.split(":", 1)[0].rstrip(". ").lower()
        for tree in self.config_trees:
            nt = _norm(tree)
            if t == nt or nt in t.parents:
                return True
        if self.is_key_path(target):
            return True
        for f in self.config_files:
            if t == _norm(f):
                return True
            if base.startswith(("config", "gui", "worker", "brave")) and _norm(target.parent) == _norm(f.parent):
                return True
            try:
                if f.exists() and target.exists() and os.path.samefile(f, target):
                    return True
            except OSError:
                pass
        return False

    def mentions_config_file(self, command: str) -> str:
        """The config-home file a shell command spells out, or ''. A bare `config.toml` is a project's own file
        most of the time, so a name counts only when the same command also names the config home (its folder
        name, its environment variable or its path). A speed bump, like `mentions_spend_file`."""
        if not self.config_files:
            return ""
        texts = [command.lower(), *(t.lower() for t in _text_variants(command))]
        for text in texts:
            # review M3: the Wisdom bank (lessons/) and the machines' state (remote/) are caught like projects/
            for name in ("config.toml", "gui.json", "gui.log", "worker.json", "braveheart.on", "braveheart-lines.json", "projects/", "projects" + chr(92),
                         "lessons/", "lessons" + chr(92), "remote/", "remote" + chr(92)):
                if name in text and self.mentions(command):
                    return name
        return ""

    # Review final recheck 1: under Braveheart a shell command that names the config home is DENIED unless every segment is on a
    # short read-only list and nothing is redirected. (The earlier list of bad verbs missed Copy-Item into a folder, Push-Location,
    # tar, 7z, python -c, Start-Process -WorkingDirectory and more.) A powershell/pwsh call that carries a base64-looking run must
    # decode to text that passes the same rule, on any spelling of the flag.
    _READ_ONLY = frozenset({"get-content", "gc", "type", "cat", "more", "get-childitem", "gci", "dir", "ls", "get-item", "gi",
                            "test-path", "select-string", "sls", "findstr", "measure-object", "measure", "echo", "write-output"})
    _WRITE_VERB = re.compile(  # also looked for anywhere in the text (inside parentheses and sub-expressions)
        r"(?i)(?<![\w.$-])(?:set-content|out-file|add-content|clear-content|copy-item|move-item|remove-item|rename-item|new-item|"
        r"set-itemproperty|push-location|pushd|set-location|sl|cd|chdir|copy|cp|move|mv|del|rm|erase|ren|rename|rmdir|rd|mkdir|md|"
        r"xcopy|robocopy|tee|tee-object|writealltext|writeallbytes|writealllines|ni|sc|ac|mi|ri|rni|mklink|export-\w+|set-item|"
        r"expand-archive|invoke-webrequest|invoke-restmethod|iwr|irm|start-process|start-bitstransfer)(?![\w-])")

    @staticmethod
    def _normalize_command(command: str) -> str:
        """Quotes, carets and backticks removed, dash look-alikes (U+2010 to U+2015, U+2212) turned into '-'."""
        text = re.sub("[‐-―−]", "-", str(command))
        return re.sub("[\"'`^]", "", text)

    def _base64_texts(self, command: str) -> tuple[list[str], bool]:
        """For a powershell or pwsh call: the decoded text of every base64-looking token (16+ characters), and True when one of
        them cannot be decoded to readable text. Any spelling of the flag counts, since only the token is looked at."""
        text = self._normalize_command(command)
        if not re.search(r"(?i)(?<![\w-])(?:powershell|pwsh)(?:\.exe)?(?![\w-])", text):
            return [], False
        if not re.search(r"(?i)(?:^|\s)[-/‐-―−](?:e|ec|en|enc[a-z]*)(?=[\s:=]|$)", text):
            return [], False  # build 61: no encoded-command flag, so a long word such as SilentlyContinue is just a word
        import base64
        out, bad = [], False
        for tok in re.split(r"[\s;|&(){},]+", text):
            tok = re.sub(r"^[-/]\w+[:=]", "", tok)
            if not re.fullmatch(r"[A-Za-z0-9+][A-Za-z0-9+/]{15,}={0,2}", tok):
                continue
            raw = None
            try:
                raw = base64.b64decode(tok + "=" * (-len(tok) % 4), validate=True)
            except Exception:
                bad = True
                continue
            for enc in ("utf-16-le", "utf-8"):
                try:
                    dec = raw.decode(enc)
                except UnicodeDecodeError:
                    continue
                if dec and all(c.isprintable() or c in "\r\n\t" for c in dec) and (enc == "utf-16-le" or dec.isascii()):
                    out.append(dec)
                    break
            else:
                bad = True
        return out, bad

    def _read_only(self, text: str, depth: int = 0) -> bool:
        """True when every segment of the (normalized) text starts with a read-only command and nothing is redirected."""
        plain = re.sub(r"\d*>&\d|\d*>\s*(?:nul|/dev/null|\$null)(?![\w])", " ", text, flags=re.I)
        if ">" in plain or self._WRITE_VERB.search(plain):
            return False
        decoded, bad = self._base64_texts(text) if depth < 2 else ([], True)
        if bad or any(not self._read_only(self._normalize_command(d), depth + 1) for d in decoded):
            return False
        for seg in re.split(r"\r?\n|;|\|\||&&|\||&", plain):
            seg = seg.strip().lstrip("(&.{ ").strip()
            seg = re.sub(r"^\$\w+\s*=\s*", "", seg)
            first = re.split(r"[\s(]", seg, maxsplit=1)[0].lower() if seg else ""
            first = first.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
            if first and first not in self._READ_ONLY:
                return False
        return True

    def config_home_write(self, command: str, cwd: str | os.PathLike | None = None) -> str:
        """Why a shell command may not run under Braveheart, or "": it names the config home but is not read-only, redirects, or
        carries an encoded powershell command that cannot be read or is not read-only itself. `cwd` is the folder the shell
        starts in (the workspace); without it a bare relative `.trigami` after a folder change is judged as before."""
        if not self.config_files and not self.config_trees:
            return ""
        text = self._normalize_command(command)
        if any(n in text.lower().replace("\\", "").replace("/", "") for n in ("trigamiwisdomkey", "approval-key", "trigami wisdom")):
            return "the command names the Wisdom approval key"  # not even a read
        decoded, bad = self._base64_texts(command)
        if bad:
            return "an encoded command that cannot be read"
        for d in decoded:  # an encoded command must be read-only itself, whether or not it names the home
            if not self._read_only(self._normalize_command(d), 1):
                return "an encoded command that is not read-only"
        # Build 84 review H2: a wildcard in the config home (or the key folder) that could match the page's token file or the key.
        for t in (command, *self.decoded_texts(command)[0]):
            if self.wildcard_secret_hit(t):
                return ("the command uses a wildcard that could match gui.json (the page's sign-in token) or the Wisdom approval key; "
                        "name the file you mean")
        hit = self._names_home_strictly(text, cwd, raw=command) or self._names_home_strictly(command, cwd)
        if not hit and cwd is not None:
            hit = self._rooted_glob_hit(command, cwd)  # build 84 (item 207 b)
        if hit:
            if not self._read_only(text):
                reason = "the command names the config home but is not a plain read (only Get-Content, type, dir and the like, with no redirect, may name it)"
                if hit == self._AFTER_CD_HIT and self._RELATIVE_HOME.search(text.lower()):
                    # Build 80: wording only. Tell the model what works instead of leaving it to guess.
                    reason += (". A relative .trigami next to a cd cannot be told apart from the config home: run the script by"
                               " its full path from the workspace without cd, or keep scratch work in the workspace's .scratch folder.")
                return reason
        return ""

    def decoded_texts(self, command: str, depth: int = 0) -> tuple[list[str], bool]:
        """Build 84 review M3: every decoded text of an encoded powershell command, however deeply it nests (3 levels), and True
        when one cannot be decoded to readable text (or nests deeper). Uses `_base64_texts`, so the same flag spellings count."""
        decoded, bad = self._base64_texts(command)
        out: list[str] = list(decoded)
        if decoded and depth >= 2:
            return out, True
        for d in decoded:
            more, more_bad = self.decoded_texts(d, depth + 1)
            out += more
            bad = bad or more_bad
        return out, bad

    # Names a wildcard in the config home must not be able to reach: the page's sign-in token file and its look-alikes (the check
    # in `is_config_path` treats every name that starts with "gui" the same way).
    _TOKEN_NAMES = ("gui.json", "gui.json.bak", "gui.json.tmp", "gui.json.old", "gui.token", "gui")
    _HOME_VAR_FORM = r"(?:%userprofile%|%homepath%|\$env:userprofile|\$env:homepath|\$\{env:userprofile\}|\$home|~)"
    _LOCALAPP_FORM = r"(?:%localappdata%|\$env:localappdata|\$\{env:localappdata\})"

    @staticmethod
    def _could_match(comp: str, names) -> bool:
        """True when the wildcard component could name one of `names` (a component without a wildcard is not judged here)."""
        if not any(c in comp for c in _WILD_TEXT):
            return False
        rx = _glob_comp_re(comp)
        return any(rx.fullmatch(n) for n in names)

    def wildcard_secret_hit(self, command: str) -> str:
        r"""Build 84 review H2 (Braveheart protect_settings): a command that names the config home, or the Wisdom key folder, with a
        wildcard where the pattern could match gui.json (it holds the page's sign-in token) or the key folder. `type
        %USERPROFILE%\.trigami\gu*.json` names no file the literal checks know, yet reads one. A `*`, `?` or `[` in the name right
        after the home counts when it could match; a pattern that cannot be told apart (many stars) matches everything and so counts
        too (fails closed). Other files of the home stay readable."""
        if self.home is None and not self.key_dirs:
            return ""
        texts = _text_variants(command)
        if not any(c in t for t in texts for c in _WILD_TEXT):
            return ""
        gui = [self.home / n for n in self._TOKEN_NAMES] if self.home is not None else []
        scan_paths = self._comp_paths(gui) + self._comp_paths(self.key_dirs)
        if scan_paths and _glob_scan(texts[-1], scan_paths, ancestors=False):
            return "(wildcard path)"
        key_names = {k.name.lower() for k in self.key_dirs} | ({self.key_pkg_name} if self.key_pkg_name else set())
        var = re.escape(brand.HOME_ENV_VAR.lower())
        for t in texts:
            # <home variable>/.trigami[/next]: the folder name itself and the next component may carry the wildcard.
            for m in re.finditer(self._HOME_VAR_FORM + r"/(\.[^/\s]*)(?:/([^/\s]*))?", t):
                first, nxt = m.group(1), m.group(2)
                if (first == ".trigami" or self._could_match(first, (".trigami",))) and nxt is not None \
                        and self._could_match(nxt, self._TOKEN_NAMES):
                    return "(wildcard path)"
            for m in re.finditer(r"(?:%" + var + r"%|\$env:" + var + r"|\$\{env:" + var + r"\})/([^/\s]*)", t):
                if self._could_match(m.group(1), self._TOKEN_NAMES):
                    return "(wildcard path)"
            for m in re.finditer(self._LOCALAPP_FORM + r"((?:/[^/\s]*){1,6})", t):
                if any(self._could_match(c, (*key_names, "packages")) for c in m.group(1).split("/")[1:]):
                    return "(wildcard path)"
        return ""

    _AFTER_CD_HIT = ".trigami after a folder change"
    # Build 84 (item 207 b): a drive-less rooted path (`\Users\x\.tr*\config.toml`) means the root of the CURRENT drive, so the
    # glob scan also runs on the text with the shell's own drive put in front of each such path. A tightening only.
    _ROOTED_START = re.compile(r"(?:^|(?<=[\s(=,;|&<>]))[\\/](?=[\w.*?\[])")

    _ROOTED_AFTER_PARAM = re.compile(r"(?i)(?<![\w])(-[a-z]+:)([\\/])(?=[\w.*?\[])")  # review L2: `-Path:\Users\...`, `-LiteralPath:\...`

    def _rooted_glob_hit(self, command: str, cwd: str | os.PathLike) -> str:
        drive = os.path.splitdrive(os.fspath(cwd))[0]
        if len(drive) != 2 or drive[1] != ":":
            return ""
        plain = self._normalize_command(command)
        withdrive = self._ROOTED_START.sub(lambda m: drive + m.group(0), plain)
        withdrive = self._ROOTED_AFTER_PARAM.sub(lambda m: m.group(1) + drive + m.group(2), withdrive)
        if withdrive == plain:
            return ""
        self._needles()  # fills the component list the glob scan uses
        return "(wildcard path)" if _glob_scan(_text_variants(withdrive)[-1], self._read_comps, ancestors=False) else ""

    _HOME_FORM = re.compile(r"(?:%userprofile%|%homepath%|\$env:userprofile|\$env:homepath|\$\{env:userprofile\}|\$home|~)[\\/]+\.trigami(?![\w-])")
    _LOCATION_CHANGE = re.compile(r"(?:^|[\s;&|(])(?:cd|chdir|pushd|set-location|push-location|sl)(?=[\s;&|)]|$)")
    # Build 84 (item 207 a): `;`, `|` and `&` end the name too, so `cd .trigami; ...` and `cd .trigami|Out-Null; ...` count.
    _RELATIVE_HOME = re.compile(r"(?:^|[\s'\"(=,;]|\.[\\/])\.trigami(?=[\\/\s'\");|&)><}]|$)")  # review L2: `>`, `<` and `}` end the name too

    # Build 68: a relative `.trigami` is the project's own folder when every one of them comes before the first folder change
    # and resolves, from the folder the shell starts in, outside the config home. Anything else keeps the old verdict.
    _UNORDERED_CODE = re.compile(r"[{}]|(?:^|[\s;&|(])(?:function|filter|for|foreach|while|until|do|trap|goto|iex|invoke-expression)(?=[\s;&|)({]|$)")
    # Review fixes: a variable or assignment can carry the path past the folder change; some folder changes the location
    # regex misses (`cd/d`, `cd..`, SetCurrentDirectory); a child process can start in another folder.
    _CARRIED_PATH = re.compile(
        r"[$%!=]|(?:cd|chdir|pushd|sl)(?=[./\\])|setcurrentdirectory|currentdirectory\s*=|\.setlocation\("
        r"|start-process|(?:^|[\s;&|(])(?:saps|start)(?=\s)|-workingdirectory")
    _HISTORY_REPLAY = re.compile(r"(?:^|[\s;&|(])(?:r|invoke-history|ihy)(?=[\s;&|)]|$)")
    _SEGMENT_SPLIT = re.compile(r"\r?\n|;|&&|\|\||\||&")
    _RUNNERS = ("python", "python3", "py", "node")
    _PLAIN_ARG_BAD = re.compile(r"[()+'`]")
    _SCRIPT_TOKEN = re.compile(r"(?:\.{1,2}/)*\.trigami(?:/\S*)?")

    @classmethod
    def _plain_args(cls, args: list[str]) -> bool:
        return not any(".trigami" in a or a in ("-c", "--cd", "-m") or cls._PLAIN_ARG_BAD.search(a) for a in args)

    @classmethod
    def _only_plain_runner_calls(cls, before: str) -> bool:
        """Allowlist (build 68 review): every non-empty segment ahead of the first folder change is a plain runner call whose
        script path is the relative `.trigami` token: python/python3/py/node (py may take one version flag), or
        pwsh/powershell with only -NoProfile, -NonInteractive, -ExecutionPolicy <word> and then -File <token>.
        Anything else (a variable command, an alias, an option that changes folder or runs code) is not."""
        found = False
        for seg in cls._SEGMENT_SPLIT.split(before):
            toks = seg.split()
            if not toks:
                continue
            prog = toks[0][:-4] if toks[0].endswith(".exe") else toks[0]
            rest = toks[1:]
            if prog in cls._RUNNERS:
                if prog == "py" and rest and re.fullmatch(r"-\d(?:\.\d+)?(?:-\d+)?", rest[0]):
                    rest = rest[1:]
            elif prog in ("pwsh", "powershell"):
                while rest and rest[0] in ("-noprofile", "-noninteractive", "-executionpolicy"):
                    flag = rest.pop(0)
                    if flag == "-executionpolicy":
                        if not rest or rest[0].startswith("-"):
                            return False
                        rest.pop(0)
                if len(rest) < 2 or rest[0] != "-file":
                    return False
                rest = rest[1:]
            else:
                return False
            if not rest or not cls._SCRIPT_TOKEN.fullmatch(rest[0]) or not cls._plain_args(rest[1:]):
                return False
            found = True
        return found

    _TOKEN_STOP = " \t\r\n;|&)<>(,"

    def _own_relative_home_only(self, low: str, loc: "re.Match[str]", cwd: str | os.PathLike | None) -> bool:
        """True only when `low` (one flat text variant that has both a folder change and a relative `.trigami`) names nothing
        but `.trigami` paths that come before the first folder change and resolve outside the config home."""
        if cwd is None or self.home is None or self._UNORDERED_CODE.search(low) or self._CARRIED_PATH.search(low):
            return False
        if self._HISTORY_REPLAY.search(low) or not self._only_plain_runner_calls(low[:loc.start()]):
            return False
        try:
            home = os.path.normcase(os.path.realpath(self.home))
            base = Path(cwd)
            if not base.is_absolute():
                return False
            seen = False
            for m in self._RELATIVE_HOME.finditer(low):
                seen = True
                end = m.end()  # just past `.trigami`
                start = end - len(".trigami")
                if start >= loc.start():
                    return False  # named after (or at) the first folder change
                j = start
                while j > 0 and low[j - 1] in "./":
                    j -= 1
                if j > 0 and low[j - 1] not in " \t\r\n'\"(=,;":
                    return False  # a named folder in front of the token
                ups = low[j:start].split("/")
                if any(c not in ("", ".", "..") for c in ups):
                    return False
                k = end
                while k < len(low) and low[k] not in self._TOKEN_STOP:
                    k += 1
                rest = low[end:k].split("/")
                if any(ch in low[end:k] for ch in "$%*?[]~`{}") or ".." in rest:
                    return False
                parts = [c for c in ups if c == ".."] + [".trigami"] + [c for c in rest if c not in ("", ".")]
                target = os.path.normcase(os.path.realpath(os.path.join(str(base), *parts)))
                if target == home or target.startswith(home.rstrip("\\/") + os.sep) or home.startswith(target.rstrip("\\/") + os.sep):
                    return False
            return seen
        except Exception:
            return False

    # Build 74 (NEXT_BUILD 145): the project's own scratch folder after a folder change. The folder changes may only DESCEND
    # (one plain relative name path each). The shell can be in any folder reached by taking or skipping each of them (a
    # failed `cd` does not stop a `;`), and every `.trigami` token is resolved from each of those folders, both lexically
    # and through links. A token that reaches the config home or one of its ancestors from any of them keeps the refusal.
    _CD_WORDS = frozenset({"cd", "chdir", "set-location", "sl", "pushd", "push-location"})
    _CD_PATH_FLAGS = frozenset({"-path", "-literalpath"})
    _SCRATCH_RAW_BAD = re.compile(r"[^\x09\x0a\x0d\x20-\x7e]|[@()\[\]{}*?~<>+,#\"'`^$%!=]")
    # Any folder-change word, however spelled (module-qualified `...\set-location`, after a slash, `popd`, `pop-location`);
    # kept local to the scratch path so no other verdict moves.
    _ANY_FOLDER_WORD = re.compile(r"(?<![a-z0-9_-])(?:cd|chdir|pushd|popd|set-location|push-location|pop-location|sl)(?![a-z0-9_-])")
    _CD_COMPONENT = re.compile(r"[a-z0-9_][a-z0-9_.-]*")
    # What may run between the folder changes: real programs only. A shell alias, function or script could move the folder
    # without a `cd`, so an unknown first word means "cannot follow the folder": refuse.
    _PLAIN_PROGRAMS = frozenset({"python", "python3", "py", "node", "pytest", "npm", "npx", "git", "dotnet", "cargo", "go",
                                 "pip", "tsc", "mvn", "gradle", "java", "findstr", "select-string", "select-object",
                                 "measure-object"})

    @classmethod
    def _plain_runner_script(cls, seg: str) -> str:
        """The `.trigami` script token of one plain runner call (see `_only_plain_runner_calls`), or ""."""
        if not cls._only_plain_runner_calls(seg):
            return ""
        toks = [t for t in seg.split() if cls._SCRIPT_TOKEN.fullmatch(t)]
        return toks[0] if len(toks) == 1 else ""

    def _scratch_after_folder_change(self, raw: str, low: str, cwd: str | os.PathLike | None) -> bool:
        """True only when `low` (one flat text variant) is a chain of descending folder changes, plain program calls and plain
        runner calls on `.trigami` script tokens, and every token resolves, from every folder the shell can be in at that
        point, outside the config home and its ancestors. Anything it cannot follow statically is False (today's refusal):
        quotes, variables, `~`, drives, UNC and device spellings, `..` in a folder change, non-ASCII text, an unknown command
        word, a folder change hidden in another command."""
        try:
            if cwd is None or self.home is None or not str(raw).isascii() or not low.isascii():
                return False
            raw = re.sub(r"2>&1", " ", str(raw))
            low = re.sub(r"2>&1", " ", low)
            if self._SCRATCH_RAW_BAD.search(raw) or self._SCRATCH_RAW_BAD.search(low):
                return False
            if self._UNORDERED_CODE.search(low) or self._CARRIED_PATH.search(low) or self._HISTORY_REPLAY.search(low):
                return False
            base = Path(cwd)
            if not base.is_absolute():
                return False
            home = os.path.normcase(os.path.realpath(self.home))
            home_dir = home.rstrip("\\/") + os.sep
            base_phys = os.path.normcase(os.path.realpath(base))
            base_dir = base_phys.rstrip("\\/") + os.sep

            def reaches_home(t: str) -> bool:
                t = os.path.normcase(t)
                return t == home or t.startswith(home_dir) or home_dir.startswith(t.rstrip("\\/") + os.sep)

            if "\r" in raw or "\r" in low:
                return False  # PowerShell ends a statement at a bare carriage return; the segment split does not
            segs = [sg for sg in self._SEGMENT_SPLIT.split(low) if sg.strip()]
            parsed_cds = sum(1 for sg in segs if sg.split()[0] in self._CD_WORDS)
            if len(self._LOCATION_CHANGE.findall(low)) != parsed_cds:
                return False  # a folder change hidden inside another command or a sub-shell
            if len(self._ANY_FOLDER_WORD.findall(low)) != parsed_cds:
                return False  # a folder-change word anywhere else (module-qualified, after a slash, popd, pop-location)
            cands = {(os.path.normcase(os.path.normpath(str(base))), base_phys)}  # (lexical folder, physical folder)
            seen = 0
            ran_program = False
            for sg in segs:
                toks = sg.split()
                if toks[0] in self._CD_WORDS:
                    args = toks[1:]
                    if len(args) == 2 and args[0] in self._CD_PATH_FLAGS:
                        args = args[1:]
                    if len(args) != 1 or ".trigami" in sg:
                        return False
                    comps = args[0].rstrip("/").split("/")
                    if args[0].endswith("//") or not all(
                            self._CD_COMPONENT.fullmatch(c) and not c.endswith(".") for c in comps):
                        return False  # `..`, a drive, a leading slash, `-`, `~`, a switch such as /d: only plain names descend
                    for lex, phys in list(cands):
                        step = os.path.join(phys, *comps)
                        if ran_program and not (os.path.isdir(step) and os.path.normcase(os.path.realpath(step))
                                                == os.path.normcase(os.path.normpath(step))):
                            return False  # a program could make or swap this folder (a link) before the shell enters it
                        new_phys = os.path.normcase(os.path.realpath(step))
                        if not new_phys.startswith(base_dir):
                            return False  # a link that leads out of the workspace
                        cands.add((os.path.normcase(os.path.normpath(os.path.join(lex, *comps))), new_phys))
                    if len(cands) > 16:
                        return False
                    continue
                if ".trigami" in sg:
                    tok = self._plain_runner_script(sg)
                    m = re.fullmatch(r"((?:\.{1,2}/)*)\.trigami((?:/\S*)?)", tok)
                    if not tok or sg.count(".trigami") != 1 or not m:
                        return False
                    ups = [c for c in m.group(1).split("/") if c]
                    rest = [c for c in m.group(2).split("/") if c not in ("", ".")]
                    if ".." in rest:
                        return False
                    for lex, phys in cands:
                        for start in (lex, phys):
                            t = os.path.normpath(os.path.join(start, *ups, ".trigami", *rest))
                            if reaches_home(t) or reaches_home(os.path.realpath(t)):
                                return False
                    seen += 1
                    ran_program = True
                    continue
                prog = toks[0][:-4] if toks[0].endswith(".exe") else toks[0]
                if prog not in self._PLAIN_PROGRAMS:
                    return False
                ran_program = True
            return seen > 0 and low.count(".trigami") == seen
        except Exception:
            return False

    # ---- Build 76 (NEXT_BUILD 171): the scratch folder after a folder change, with pipes, redirects and several tokens ----------
    # One quote-aware parser over the RAW command (the flat text variants have their quotes stripped, so a `|` inside a quoted
    # pattern would split wrongly there). It follows only a short list of shapes and turns a deny into an allow ONLY when every
    # path it can name, from every folder the shell can be in at that point, stays out of the config home and its ancestors.
    # Whatever it cannot parse with certainty keeps today's refusal. Item 150 reuses `path_token_reaches_home` for relative
    # `.trigami` paths that have no folder change in front of them.
    _SC_BARE = re.compile(r"[A-Za-z0-9_.\-/\\:,]+")
    _SC_REDIR = re.compile(r"([1-6*])?(>>?)(&1)?")
    _SC_PARAM = re.compile(r"-([A-Za-z][A-Za-z0-9]*)(?::(.*))?")
    _SC_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
    _SC_PY_OPTS = frozenset({"-u", "-B", "-I", "-E", "-s", "-S", "-O", "-OO", "-q", "-v", "-vv", "-b", "-bb", "-d", "-x"})
    _SC_TRIPWIRE = frozenset({"-c", "-e", "-ec", "-enc", "-command", "-encodedcommand", "-workingdirectory", "--cd", "--eval",
                              "--command"})
    _SC_CARRIED = re.compile(r"(?:^|[\s;|])(?:cd|chdir|pushd|sl)(?=[./\\])|setcurrentdirectory|currentdirectory\s*="
                             r"|\.setlocation\(|start-process|(?:^|[\s;|])(?:saps|start)(?=\s)|-workingdirectory")
    _SC_RUNNERS = frozenset({"python", "python3", "py", "node"})
    _SC_PROGRAMS = frozenset({"pytest", "npm", "npx", "git", "dotnet", "cargo", "go", "pip", "tsc", "mvn", "gradle", "java",
                              "findstr"})
    _SC_ECHO = frozenset({"write-output", "echo"})
    _SC_SW, _SC_VAL, _SC_PATH = "switch", "value", "path"
    _SC_ERR = {"erroraction": "value", "ea": "value", "whatif": "switch"}
    _SC_CMDS: "dict[str, dict[str, str]]" = {
        # path commands: every bare argument is resolved as a path from every candidate folder
        "copy-item": {"path": "path", "literalpath": "path", "destination": "path", "force": "switch",
                      "passthru": "switch", **_SC_ERR},
        "move-item": {"path": "path", "literalpath": "path", "destination": "path", "force": "switch", "passthru": "switch",
                      **_SC_ERR},
        "remove-item": {"path": "path", "literalpath": "path", "force": "switch", "recurse": "switch", **_SC_ERR},
        "get-content": {"path": "path", "literalpath": "path", "tail": "value", "totalcount": "value", "head": "value",
                        "raw": "switch", "encoding": "value", **_SC_ERR},
        "get-childitem": {"path": "path", "literalpath": "path", "recurse": "switch", "force": "switch", "name": "switch",
                          "file": "switch", "directory": "switch", "depth": "value", **_SC_ERR},
        "out-file": {"filepath": "path", "path": "path", "literalpath": "path", "append": "switch", "force": "switch",
                     "noclobber": "switch", "encoding": "value", "width": "value", "nonewline": "switch", **_SC_ERR},
        "set-content": {"path": "path", "literalpath": "path", "value": "value", "force": "switch", "encoding": "value",
                        "nonewline": "switch", "passthru": "switch", **_SC_ERR},
        "add-content": {"path": "path", "literalpath": "path", "value": "value", "force": "switch", "encoding": "value",
                        "nonewline": "switch", "passthru": "switch", **_SC_ERR},
        "tee-object": {"filepath": "path", "literalpath": "path", "append": "switch"},
        "select-string": {"pattern": "value", "path": "path", "literalpath": "path", "simplematch": "switch",
                          "casesensitive": "switch", "quiet": "switch", "notmatch": "switch", "allmatches": "switch",
                          "list": "switch", "context": "value", "encoding": "value"},
        # output-only filters: no file access, arguments are inert text
        "select-object": {"first": "value", "last": "value", "skip": "value", "skiplast": "value", "property": "value",
                          "expandproperty": "value", "unique": "switch", "index": "value"},
        "measure-object": {"property": "value", "sum": "switch", "average": "switch", "minimum": "switch",
                           "maximum": "switch", "line": "switch", "word": "switch", "character": "switch",
                           "ignorewhitespace": "switch"},
        "sort-object": {"property": "value", "descending": "switch", "unique": "switch"},
        "format-table": {"property": "value", "autosize": "switch", "wrap": "switch", "hidetableheaders": "switch"},
        "format-list": {"property": "value"},
        "out-string": {"width": "value"},
        "out-null": {},
    }
    _SC_PATH_CMDS = frozenset({"copy-item", "move-item", "remove-item", "get-content", "get-childitem", "out-file",
                               "set-content", "add-content", "tee-object", "select-string"})
    _SC_LATER_STAGE = frozenset({"out-file", "set-content", "add-content", "tee-object", "select-string", "select-object",
                                 "measure-object", "sort-object", "format-table", "format-list", "out-string", "out-null"})
    _SC_INERT_LITERAL_PARAMS = frozenset({"value", "encoding", "erroraction", "ea", "width", "tail", "totalcount", "head",
                                          "depth", "pattern", "context"})
    _SC_DQ_OK = re.compile(r"\$LASTEXITCODE(?![A-Za-z0-9_:?])|\$\?(?![A-Za-z0-9_:?])", re.I)

    @classmethod
    def _sc_lex(cls, raw: str):
        """Quote-aware tokenizer for the shapes above: a list of statements, each a list of pipeline stages
        `{"words": [Tok], "redirs": [(kind, Tok|None)]}`, `Tok = (kind, text, joined)`, kind `bare`, `lit` (single-quoted,
        quotes removed, `''` folded) or `dq` (the narrow double-quoted case). None for anything it cannot follow."""
        n = len(raw)
        stmts: list = []
        stages: list = []
        stage = {"words": [], "redirs": []}
        joined = False
        i = 0

        def delim_ok(k: int) -> bool:
            return k >= n or raw[k] in " \t\n;|>&"

        def end_stmt() -> bool:
            nonlocal stages, stage, joined
            joined = False
            if stage["words"]:
                stages.append(stage)
            elif stage["redirs"] or stages:
                return False  # a redirect with no command, or a pipe with nothing after it
            if stages:
                stmts.append(stages)
            stages, stage = [], {"words": [], "redirs": []}
            return True

        while i < n:
            c = raw[i]
            if c in " \t":
                i += 1
            elif c in "\n;":
                if not end_stmt():
                    return None
                i += 1
            elif c == "&":
                if not raw.startswith("&&", i) or not end_stmt():
                    return None
                i += 2
            elif c == "|":
                if raw.startswith("||", i):
                    if not end_stmt():
                        return None
                    i += 2
                else:
                    if not stage["words"]:
                        return None
                    stages.append(stage)
                    stage, joined = {"words": [], "redirs": []}, False
                    i += 1
            elif c == "'":
                j, buf = i + 1, []
                while j < n:
                    if raw[j] == "'":
                        if raw[j + 1:j + 2] == "'":
                            buf.append("'")
                            j += 2
                            continue
                        break
                    buf.append(raw[j])
                    j += 1
                if j >= n:
                    return None
                if not (delim_ok(j + 1) or raw[j + 1] == ","):
                    return None
                stage["words"].append(("lit", "".join(buf), joined))
                joined = raw[j + 1:j + 2] == ","
                i = j + 2 if joined else j + 1
            elif c == '"':
                j = raw.find('"', i + 1)
                if j < 0 or not delim_ok(j + 1):
                    return None
                body = raw[i + 1:j]
                if ("`" in body or "\\" in body or "$" in cls._SC_DQ_OK.sub("", body)
                        or not cls._SC_DQ_OK.search(body)):
                    return None  # only a string that uses $LASTEXITCODE or $? (and no other `$`) is plain enough
                stage["words"].append(("dq", body, joined))
                joined = False
                i = j + 1
            else:
                m = cls._SC_REDIR.match(raw, i) if c in ">123456*" else None
                if m:
                    pre, op, amp = m.group(1), m.group(2), m.group(3)
                    i = m.end()
                    if amp:
                        if op != ">" or pre not in ("2", "*") or not delim_ok(i):
                            return None
                        stage["redirs"].append(("merge", None))
                        continue
                    while i < n and raw[i] in " \t":
                        i += 1
                    if raw[i:i + 5].lower() == "$null" and delim_ok(i + 5):
                        stage["redirs"].append(("discard", None))
                        i += 5
                    elif raw[i:i + 1] == "'":
                        j = raw.find("'", i + 1)
                        if j < 0 or "'" in raw[i + 1:j] or not delim_ok(j + 1):
                            return None
                        stage["redirs"].append(("write", ("lit", raw[i + 1:j], False)))
                        i = j + 1
                    else:
                        m2 = cls._SC_BARE.match(raw, i)
                        if not m2 or "," in m2.group() or not delim_ok(m2.end()):
                            return None
                        stage["redirs"].append(("write", ("bare", m2.group(), False)))
                        i = m2.end()
                    continue
                m = cls._SC_BARE.match(raw, i)
                if not m or not delim_ok(m.end()):
                    return None  # a character outside the plain set, or a quote glued to a word
                parts = m.group().split(",")
                for k, p in enumerate(parts):
                    if k:
                        joined = True
                    if p:
                        stage["words"].append(("bare", p, joined))
                        joined = False
                i = m.end()
        if not end_stmt():
            return None
        return stmts

    def path_token_reaches_home(self, token: str, folders) -> bool:
        """Build 76 (NEXT_BUILD 171), reusable by item 150: True when the path `token`, taken from ANY folder in `folders`
        (each one both as given and through its links), reaches the config home or one of its ancestors, or when it cannot be
        judged with certainty (a variable, `~`, a wildcard, a drive-relative or UNC spelling, a name with a trailing dot or
        space, `..` after a name, an unknown home, no folder). Both the lexical result and the link-resolved result count."""
        try:
            if self.home is None:
                return True
            home = os.path.normcase(os.path.realpath(self.home))
            home_dir = home.rstrip("\\/") + os.sep

            def hit(p: str) -> bool:
                p = os.path.normcase(p)
                return p == home or p.startswith(home_dir) or home_dir.startswith(p.rstrip("\\/") + os.sep)

            paths = self._sc_token_paths(token, folders)
            if not paths:
                return True
            return any(hit(p) or hit(os.path.realpath(p)) for p in paths)
        except Exception:
            return True

    @staticmethod
    def _sc_token_paths(token: str, folders) -> "list[str] | None":
        """The lexical absolute path(s) a plain path token names, one per start folder (each folder as given and through its
        links), or None when the spelling cannot be judged with certainty (see `path_token_reaches_home`)."""
        tok = str(token)
        if not tok or not tok.isascii() or re.search(r"[^A-Za-z0-9_.\-/\\: ]", tok):
            return None
        if os.name != "nt" and "\\" in tok:
            return None
        t = tok.replace("\\", "/")
        if t.startswith("//"):
            return None
        start = None
        if re.match(r"[A-Za-z]:", t):
            if os.name != "nt" or not re.match(r"[A-Za-z]:/", t):
                return None
            start, t = t[:3], t[3:]
        elif t.startswith("/"):
            if os.name == "nt":
                return None
            start, t = "/", t[1:]
        if ":" in t:
            return None
        comps = [c for c in t.split("/") if c not in ("", ".")]
        named = False
        for c in comps:
            if c == "..":
                if named:
                    return None  # `a/..` goes through `a` first, so the lexical and the real answer can differ
                continue
            named = True
            if c != c.strip() or c.endswith("."):
                return None  # Windows drops a trailing dot or space: `.trigami.` is `.trigami`
        starts = [start] if start else [s for f in folders for s in (str(f), os.path.realpath(str(f)))]
        return [os.path.normpath(os.path.join(s, *comps)) for s in starts] or None

    def path_token_is_stable_target(self, token: str, folders) -> bool:
        """For a path the shell itself writes, deletes, moves or reads AFTER a program may have run: True only when, from every
        start folder, the parent folder exists and is a real folder (no link anywhere along it) and the target, if it exists, is
        not a link. A program could otherwise make the missing folder a link to the config home before the shell uses it
        (the same gap build 74 closed for `cd`)."""
        try:
            paths = self._sc_token_paths(token, folders)
            if not paths:
                return False
            for p in paths:
                parent = os.path.dirname(p)
                if not (os.path.isdir(parent)
                        and os.path.normcase(os.path.realpath(parent)) == os.path.normcase(os.path.normpath(parent))):
                    return False
                if os.path.lexists(p) and os.path.normcase(os.path.realpath(p)) != os.path.normcase(p):
                    return False
            return True
        except Exception:
            return False

    def _sc_linked(self, token: str, folders) -> bool:
        """True when the path `token` (from any start folder, as given or through links) is an existing file with more than
        one hard link, or is the same file as one directly in the config home. `realpath` cannot see hard links."""
        try:
            home_files = None
            for p in self._sc_token_paths(token, folders) or []:
                for q in {p, os.path.realpath(p)}:
                    if not os.path.isfile(q):
                        continue
                    if os.stat(q).st_nlink > 1:
                        return True
                    if home_files is None:
                        with os.scandir(self.home) as it:
                            home_files = [e.path for e in it if e.is_file(follow_symlinks=False)]
                    if any(os.path.samefile(q, f) for f in home_files):
                        return True
            return False
        except Exception:
            return True

    def _sc_xfer_bad(self, srcs, dests, folders) -> bool:
        """Copy-Item and Move-Item into an existing folder write `<destination>/<source name>`: that target must not reach the
        home, must not be a link or junction, and must not be hard linked."""
        for s in srcs:
            base = s.replace("\\", "/").rstrip("/").split("/")[-1]
            if base in ("", ".", "..") or ":" in base:
                return True
            for d in dests:
                tok = d.rstrip("/\\") + "/" + base
                if self.path_token_reaches_home(tok, folders) or self._sc_linked(tok, folders):
                    return True
                for p in self._sc_token_paths(tok, folders) or []:
                    if os.path.lexists(p) and os.path.normcase(os.path.realpath(p)) != os.path.normcase(os.path.normpath(p)):
                        return True
        return False

    def _sc_stage(self, stage: dict, idx: int):
        """One pipeline stage: the list of path tokens that must be resolved, or None when the stage is not one of the allowed
        shapes. Records every token that holds `.trigami` in the result (`.trigami` is only ever accepted as a path)."""
        words, paths = stage["words"], []
        kind0, text0, joined0 = words[0]
        if kind0 != "bare" or joined0:
            return None
        cmd = text0.lower()
        if cmd.endswith(".exe"):
            cmd = cmd[:-4]
        args = words[1:]
        for kind, text, _j in args:
            if kind == "bare" and text.lower() in self._SC_TRIPWIRE:
                return None
            if kind != "bare" and ".trigami" in text.lower().replace("'", ""):
                return None  # a quoted literal never names `.trigami`
        for rk, tok in stage["redirs"]:
            if rk == "write":
                paths.append(tok[1])
                if ".trigami" in tok[1].lower().replace("'", "") and tok[0] == "lit":
                    return None
        redir_paths = list(paths)  # what the shell itself opens for a redirect

        def inert_ok(tok) -> bool:
            return tok[0] != "bare" or ".trigami" not in tok[1].lower()

        if idx > 0 and cmd not in self._SC_LATER_STAGE:
            return None
        if cmd in self._SC_ECHO:
            for kind, text, _j in args:
                if kind == "bare" and ".trigami" in text.lower():
                    return None
            return paths, redir_paths
        if cmd in self._SC_RUNNERS:
            i = 0
            if cmd == "py" and args and args[0][0] == "bare" and re.fullmatch(r"-\d(?:\.\d+)?(?:-\d+)?", args[0][1]):
                i = 1
            while i < len(args) and args[i][0] == "bare" and args[i][1].startswith("-") and args[i][1] != "-":
                txt = args[i][1]
                if cmd != "node" and txt == "-m":
                    if i + 1 >= len(args) or args[i + 1][0] != "bare" or not self._SC_MODULE.fullmatch(args[i + 1][1]):
                        return None
                    i += 2
                    break
                if txt in (("--version", "-v") if cmd == "node" else self._SC_PY_OPTS):
                    i += 1
                    continue
                return None
            else:
                if i >= len(args) and not (cmd == "node" and i):
                    return None  # no script and no module: the shell would wait on input
                if i < len(args) and args[i][0] == "bare" and args[i][1] == "-":
                    return None  # `-` reads the program from standard input
            for kind, text, _j in args[i:]:
                if kind == "dq":
                    return None
                if kind == "bare" and ".trigami" in text.lower():
                    paths.append(text)  # the runner opens it, not the shell: resolved, but not a shell-side target
            return paths, redir_paths
        if cmd in self._SC_PROGRAMS:
            return (paths, redir_paths) if all(k != "dq" and inert_ok((k, t, j)) for k, t, j in args) else None
        table = self._SC_CMDS.get(cmd)
        if table is None:
            return None
        is_path_cmd = cmd in self._SC_PATH_CMDS
        has_pattern = False
        for k, t, j in args:
            pm = self._SC_PARAM.fullmatch(t) if k == "bare" and not j else None
            if pm and pm.group(1).lower() == "pattern":
                has_pattern = True
        pending, last_role, positional = None, "inert", 0
        pending_name = last_pname = None
        plist: list = []  # (parameter name or None, text) of every path-role argument
        for kind, text, joined in args:
            if kind == "dq" or (kind == "bare" and text == "--"):
                return None  # `--` ends the parameters: everything after it would be read differently
            m = self._SC_PARAM.fullmatch(text) if kind == "bare" and not joined else None
            if m:
                pname = m.group(1).lower()
                ptype = table.get(pname)
                if ptype is None:
                    return None
                role = "path" if ptype == "path" else ("lit_inert" if pname in self._SC_INERT_LITERAL_PARAMS else "value")
                if ptype == "switch":
                    if m.group(2) is not None:
                        return None  # `-Force:..\..` and the like: a switch value is never judged
                    pending = None
                elif m.group(2) is not None:
                    val = m.group(2)
                    if not val:
                        return None
                    if is_path_cmd:
                        paths.append(val)
                        if role == "path":
                            plist.append((pname, val))
                    elif ".trigami" in val.lower():
                        return None
                    pending = None
                    last_role = role
                    last_pname = pname
                else:
                    pending = role
                pending_name = pname
                continue
            pname = None
            if pending is not None:
                role, pending = pending, None
                pname = pending_name
            elif joined:
                role = last_role
                pname = last_pname
            else:
                if cmd == "select-string":
                    role = "pattern" if (positional == 0 and not has_pattern) else "path"
                else:
                    role = "path" if is_path_cmd else "inert"
                pname = "@%d" % positional
                positional += 1
            last_role = role
            last_pname = pname
            if kind == "bare":
                if is_path_cmd:
                    if role in ("pattern", "lit_inert", "value") and ".trigami" in text.lower():
                        return None
                    paths.append(text)
                    if role == "path":
                        plist.append((pname, text))
                elif ".trigami" in text.lower():
                    return None
            elif role == "path":
                paths.append(text)  # a quoted path: resolved from its content
                plist.append((pname, text))
        if cmd in ("set-content", "add-content", "out-file", "tee-object") and not plist:
            return None  # no explicit path: the cmdlet would take it from the pipeline
        if cmd in ("copy-item", "move-item"):
            srcs = [t for n, t in plist if n in ("path", "literalpath")]
            dests = [t for n, t in plist if n == "destination"]
            g0 = [t for n, t in plist if n == "@0"]
            g1 = [t for n, t in plist if n == "@1"]
            if any(n not in ("path", "literalpath", "destination", "@0", "@1") for n, _t in plist):
                return None
            for grp in (g0, g1):
                if not grp:
                    continue
                if not srcs:
                    srcs.extend(grp)
                elif not dests:
                    dests.extend(grp)
                else:
                    return None
            if not srcs or not dests:
                return None
            stage["xfer"] = (srcs, dests)
        return paths, paths

    def _scratch_chain_allowed(self, raw: str, cwd: str | os.PathLike | None) -> bool:
        """Build 76 (NEXT_BUILD 171): True only when the whole RAW command parses into the shapes `_sc_stage` knows, with
        descending folder changes (as in build 74), and every path token (`.trigami` or not, redirect targets and file-command
        arguments included), resolved from every folder the shell can be in at that point, stays out of the config home and
        its ancestors, and every candidate folder itself lies outside the home. Everything else stays denied."""
        try:
            raw = str(raw)
            if cwd is None or self.home is None or re.search(r"[^\x09\x0a\x20-\x7e]", raw):
                return False
            if os.name != "nt" and "\\" in raw:
                return False
            base = Path(cwd)
            if not base.is_absolute():
                return False
            stmts = self._sc_lex(raw)
            if not stmts:
                return False
            home = os.path.normcase(os.path.realpath(self.home))
            home_dir = home.rstrip("\\/") + os.sep

            def inside_home(p: str) -> bool:
                p = os.path.normcase(p)
                return p == home or p.startswith(home_dir)

            base_phys = os.path.normcase(os.path.realpath(base))
            base_dir = base_phys.rstrip("\\/") + os.sep
            cands = {(os.path.normcase(os.path.normpath(str(base))), base_phys)}
            live = set(cands)  # the folders the shell is really in if every folder change that can be checked succeeds
            skel: list[str] = []
            cd_count = 0
            accounted = 0
            ran = False
            for stmt in stmts:
                first = stmt[0]["words"][0]
                if first[0] == "bare" and first[1].lower() in self._CD_WORDS:
                    st = stmt[0]
                    args = [w for w in st["words"][1:]]
                    if len(stmt) != 1 or st["redirs"] or any(w[0] != "bare" or w[2] for w in args):
                        return False
                    names = [w[1] for w in args]
                    if len(names) == 2 and names[0].lower() in self._CD_PATH_FLAGS:
                        names = names[1:]
                    if len(names) != 1 or ".trigami" in names[0].lower():
                        return False
                    arg = names[0].replace("\\", "/")
                    comps = arg.rstrip("/").split("/")
                    if arg.endswith("//") or not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", c) and not c.endswith(".")
                                                     for c in comps):
                        return False
                    new_live = set()
                    for lex, phys in list(cands):
                        step = os.path.join(phys, *comps)
                        real_dir = os.path.isdir(step) and (os.path.normcase(os.path.realpath(step))
                                                            == os.path.normcase(os.path.normpath(step)))
                        if ran and not real_dir:
                            return False
                        new_phys = os.path.normcase(os.path.realpath(step))
                        if not new_phys.startswith(base_dir) or inside_home(new_phys):
                            return False
                        new = (os.path.normcase(os.path.normpath(os.path.join(lex, *comps))), new_phys)
                        cands.add(new)
                        if (lex, phys) in live:
                            new_live.update({new} if real_dir else {(lex, phys), new})  # a real folder: the cd cannot fail
                    live = new_live or live
                    if len(cands) > 16:
                        return False
                    cd_count += 1
                    skel.append(" ".join(w[1] for w in st["words"]).lower())
                    continue
                folders = sorted({f for pair in cands for f in pair})
                if any(inside_home(f) for f in folders):
                    return False
                for si, stage in enumerate(stmt):
                    got = self._sc_stage(stage, si)
                    if got is None:
                        return False
                    paths, shell_paths = got
                    if "xfer" in stage and self._sc_xfer_bad(*stage["xfer"], folders):
                        return False
                    for p in paths:
                        if self.path_token_reaches_home(p, folders) or self._sc_linked(p, folders):
                            return False
                        accounted += p.lower().count(".trigami")
                    if ran or si > 0:
                        # a program may have run before the shell uses this path (an earlier statement, or an earlier stage
                        # of this pipeline): its folder must already be a real one, as build 74 demands for `cd`
                        live_folders = sorted({f for pair in live for f in pair})
                        for p in shell_paths:
                            if not self.path_token_is_stable_target(p, live_folders):
                                return False
                skel.append(" | ".join(
                    " ".join([t if k == "bare" else "L" for k, t, _j in stage["words"]]
                             + [">" if rk != "discard" else "N" for rk, _t in stage["redirs"]]) for stage in stmt).lower())
                ran = True
            text = " ; ".join(skel)
            if accounted != raw.lower().count(".trigami"):
                return False  # a `.trigami` somewhere the parser did not account for (a quoted literal, say)
            if (len(self._ANY_FOLDER_WORD.findall(text)) != cd_count or self._SC_CARRIED.search(text)
                    or self._UNORDERED_CODE.search(text) or self._HISTORY_REPLAY.search(text)):
                return False
            return True
        except Exception:
            return False

    def _names_home_strictly(self, command: str, cwd: str | os.PathLike | None = None,
                             raw: str | None = None) -> str:
        """Build 61 (Braveheart write rule): the config home itself named in the text. Unlike `mentions`, a bare relative
        `.trigami` is the project's own folder (quant keeps scratch scripts in `<workspace>/.trigami/scratch`) unless the
        command also changes folder; the home counts when spelled as its absolute path (any spelling `mentions` knows),
        through the user-profile variables or `~`, or through the TRIGAMI_HOME variable.
        Build 68: when `cwd` (the folder the shell starts in) is given, a relative `.trigami` next to a folder change still
        counts as the home UNLESS every such name comes before the first folder change and, resolved from `cwd` (through
        links, the whole token including any `..\\` in front of it), lands outside the config home. The text ahead of the
        first folder change must also pass an allowlist: only plain runner calls (python, python3, py, node, or pwsh/powershell
        -File) whose script path is the relative `.trigami` token, with plain arguments; any other command there, or history
        replay (r, Invoke-History, ihy), keeps the old answer. Anything uncertain (no `cwd`, an unknown home, a variable or wildcard in the token, any `$ % ! =` in the text, a folder change spelled
        `cd/d` or `cd..` or through SetCurrentDirectory, Start-Process or -WorkingDirectory, a loop or script block that
        could run it after the change, a resolution failure) keeps the old answer. This only ever turns a deny into an allow."""
        hit = self.mentions(command, extra=False)
        if hit:
            return hit
        for text in _text_variants(command):
            low = text.lower()
            if brand.HOME_ENV_VAR.lower() in low:
                return brand.HOME_ENV_VAR
            if self._HOME_FORM.search(low):
                return "~/.trigami"
            loc = self._LOCATION_CHANGE.search(low)
            if (loc and self._RELATIVE_HOME.search(low) and not self._own_relative_home_only(low, loc, cwd)
                    and not self._scratch_after_folder_change(command, low, cwd)
                    and not self._scratch_chain_allowed(command if raw is None else raw, cwd)
                    and not self._cd_into_own_scratch(command if raw is None else raw, low, cwd)):
                return self._AFTER_CD_HIT
        return ""

    # ---- Build 80: `cd .trigami/scratch/...` as the FIRST statement, then anything that cannot reach the home ----------------
    # the test agent's real commands (`cd .trigami/scratch/minisql; python _fix.py`, with `-c` bodies full of `=`, quotes and parentheses)
    # are beyond the build 74 and 76 parsers. This allowance trusts neither the tail's grammar nor any variable: it needs ONE
    # folder change, first, into the workspace's own scratch subtree (resolved through links, every prefix checked), and a
    # tail with no second `.trigami`, no `..`, no `~`, no wildcard, no variable and no encoded command. It only ever turns
    # this deny into an allow; anything it is not sure of returns False. Like the rest of this check it is a speed bump:
    # a tail that builds a path at run time (string pieces, a script) can still reach the home, exactly as the same tail can
    # without the `cd` today, so the allowance adds no reach beyond what an ordinary workspace command already has.
    _CDS_ARG = re.compile(r"(?:\./)?\.trigami/scratch((?:/[^/]+)*)/?")
    _CDS_BAD_TAIL = re.compile(r"\.\.|~|[*?\[$%!]")
    _CDS_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?")

    def _cd_into_own_scratch(self, raw: str, low: str, cwd: str | os.PathLike | None) -> bool:
        try:
            raw = str(raw)
            if cwd is None or self.home is None or "\r" in raw or not raw.isascii() or not str(low).isascii():
                return False
            base = Path(cwd)
            if not base.is_absolute():
                return False
            rl = raw.lower().lstrip()
            seg = self._SEGMENT_SPLIT.search(rl)
            head, tail = (rl[:seg.start()], rl[seg.end():]) if seg else (rl, "")
            words = head.split()
            if not words or words[0] not in self._CD_WORDS:
                return False
            args = words[1:]
            if len(args) == 2 and args[0] in self._CD_PATH_FLAGS:
                args = args[1:]
            if len(args) != 1:
                return False
            m = self._CDS_ARG.fullmatch(args[0].replace("\\", "/"))
            if not m:
                return False
            comps = m.group(1).split("/")[1:] if m.group(1) else []
            if not all(self._CD_COMPONENT.fullmatch(c) and not c.endswith(".") and not self._CDS_DEVICE.fullmatch(c)
                       for c in comps):
                return False
            # exactly one folder change and one `.trigami`, in every text variant
            for text in (rl, str(low)):
                if (text.count(".trigami") != 1 or len(self._LOCATION_CHANGE.findall(text)) != 1
                        or len(self._ANY_FOLDER_WORD.findall(text)) != 1 or self._SC_CARRIED.search(text)
                        or self._HISTORY_REPLAY.search(text) or self._UNORDERED_CODE.search(text)):
                    return False
            if self._CDS_BAD_TAIL.search(tail) or "`" in raw or "^" in raw:
                return False  # a backtick or caret escape can spell `..` or a wildcard that only the flat text shows
            for text in (str(low),):  # the flat variant (quotes, backticks and carets removed): its tail must pass too
                cut = self._SEGMENT_SPLIT.search(text)
                if cut and self._CDS_BAD_TAIL.search(text[cut.end():]):
                    return False
            decoded, bad = self._base64_texts(raw)
            if decoded or bad:
                return False
            for tok in re.split(r"\s+", tail):
                flag = re.split(r"[:=]", tok.lstrip("\"'("))[0]
                if flag == "-ec" or (len(flag) >= 2 and "-encodedcommand".startswith(flag)):
                    return False
            home = os.path.normcase(os.path.realpath(self.home))
            home_dir = home.rstrip("\\/") + os.sep
            base_dir = os.path.normcase(os.path.realpath(base)).rstrip("\\/") + os.sep

            def reaches_home(t: str) -> bool:
                t = os.path.normcase(t)
                return t == home or t.startswith(home_dir) or home_dir.startswith(t.rstrip("\\/") + os.sep)

            step = str(base)
            for part in (".trigami", "scratch", *comps):
                step = os.path.join(step, part)
                real = os.path.realpath(step)
                if reaches_home(os.path.normpath(step)) or reaches_home(real):
                    return False
                if not os.path.normcase(real).startswith(base_dir):
                    return False
            return True
        except Exception:
            return False

    def mentions_spend_file(self, command: str) -> str:
        """The spend-cap file name a shell command spells out, or ''. A speed bump: a command that builds the
        name at run time gets past it, and Braveheart has no OS sandbox to stop that."""
        if not self.spend_files:
            return ""
        for text in (command.lower(), *_text_variants(command)):
            text = text.lower()
            for name in ("fallback-usage", "fallback.json", "usage-ledger", "usage-prices", "api-spend", "tool-folders"):
                if name in text:
                    return name
        return ""

    def mentions(self, command: str, *, extra: bool = True) -> str:
        """Speed bump for shell commands: a protected path named in the text.

        This is a substring match on normalized text, not a sandbox. A shell can
        still reach these files by building the path at run time. The text is
        normalized first (curly quotes, `/./`, `seg/../`, a trailing dot on a folder
        name) and wildcard pieces (`*`, `?`, `[x]`) are matched against the protected
        paths component by component.
        """
        needles = self._needles()
        texts = _text_variants(command)
        for text in texts:
            for word in ((*self.EXTRA_NEEDLES, *self.SECRET_STORE_NEEDLES) if extra else self.SECRET_STORE_NEEDLES):
                if word and word in text:
                    return word
            hit = self._text_hit(text, needles, self._read_deep, right=False)
            if hit:
                return hit
        if _glob_scan(texts[-1], self._read_comps, ancestors=False):
            return "(wildcard path)"
        return ""

    def _write_needles(self) -> list[str]:
        """Spellings of the harness's own code and Python environment."""
        if self._write_needle_cache is None:
            self._write_needle_cache = sorted(self._spelled(self.write_trees))
            self._write_deep = self._deep(self.write_trees)
            self._write_comps = self._comp_paths(self.write_trees)
        return self._write_needle_cache

    def mentions_write_tree(self, command: str) -> str:
        """For commands that may write: a path inside the harness's own code or
        Python environment named in the text, quoted or not, with spaces, either
        slash direction, any case, 8.3 short names (any mix), dot segments, curly
        quotes, a trailing dot or wildcards. Matches on the whole command text
        because a path with spaces cannot be found token by token. Over-matches on
        purpose (fails closed)."""
        needles = self._write_needles()
        texts = _text_variants(command)
        for text in texts:
            hit = self._text_hit(text, needles, self._write_deep, right=True)
            if hit:
                return hit
            for needle in self._write_env_needles():  # review M5: `$env:LOCALAPPDATA\Programs\Trigami` and the like
                if _find_path(text, needle, right=True):
                    return needle
        if _glob_scan(texts[-1], self._write_comps, ancestors=False):
            return "(wildcard path)"
        return ""

    # Review M5: the variables a shell expands to a folder that holds a program folder (install_dir lives under LOCALAPPDATA or
    # Program Files, the user site under APPDATA), spelled the three shell ways; USERPROFILE also as $HOME and ~.
    _ENV_ROOTS = ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PROGRAMDATA",
                  "ALLUSERSPROFILE", "PUBLIC", "SYSTEMDRIVE", "HOMEDRIVE", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")

    def _env_form_needles(self, paths) -> list[str]:
        out: set[str] = set()
        for var in self._ENV_ROOTS:
            val = os.environ.get(var)
            if not val:
                continue
            if re.fullmatch(r"[A-Za-z]:", val):
                val += chr(92)
            try:
                base = _norm(Path(val).resolve())
            except (OSError, ValueError, RuntimeError):
                continue
            if base.parent == base and var not in ("SYSTEMDRIVE", "HOMEDRIVE"):
                continue
            spellings = [f"%{var}%", f"$env:{var}", f"${{env:{var}}}"]
            if var == "USERPROFILE":
                spellings += ["$home", "~"]
            for path in paths:
                try:
                    p = _norm(Path(path))
                    rel = "." if p == base else p.relative_to(base).as_posix()
                except (ValueError, OSError):
                    continue
                for sp in spellings:
                    needle = sp.lower() if rel == "." else f"{sp.lower()}/{rel.lower()}"
                    if not needle.endswith(":") and needle not in ("~", "$home"):
                        out.add(needle)
        return sorted(out)

    def _write_env_needles(self) -> list[str]:
        if self._write_env_cache is None:
            self._write_env_cache = self._env_form_needles(self.write_trees)
        return self._write_env_cache

    def _ancestor_paths(self) -> list[Path]:
        """Parent folders of the harness's code and environment, below the drive root
        (and, on POSIX, below the top-level folders such as /usr and /home)."""
        out: list[Path] = []
        for tree in self.write_trees:
            for parent in tree.parents:
                if len(parent.parts) >= (2 if IS_WINDOWS else 3) and parent not in out:
                    out.append(parent)
        return out

    def mentions_write_ancestor(self, command: str) -> str:
        """Backstop for commands that may write: an absolute path piece that is exactly
        a parent folder of the harness's code or environment (such as the folder that
        holds the checkout), which a shell could list or walk down from. A bare drive
        root is not included: it would lock every command."""
        self._write_needles()
        if self._ancestor_cache is None:
            self._ancestor_cache = sorted(self._spelled(self._ancestor_paths()))
        if self._ancestor_env_cache is None:
            self._ancestor_env_cache = self._env_form_needles(self._ancestor_paths())
        texts = _text_variants(command)
        for text in texts:
            for needle in (*self._ancestor_cache, *self._ancestor_env_cache):
                if _find_exact(text, needle):
                    return needle
        if _glob_scan(texts[-1], self._write_comps, ancestors=True):
            return "(wildcard path)"
        return ""

    def protected_name(self, basename: str, parent: Path | None = None) -> str:
        """Reason when a shell token names a file the harness owns. The name alone
        is not enough: it counts only when the resolved parent folder is where the
        harness keeps that kind of file, so a project's own `.env.example`,
        `config.toml` or `ledger.csv` stay usable."""
        n = basename.lower()
        if parent is None:
            return ""
        d = _norm(parent)
        in_tree = any(d == _norm(t) or d.is_relative_to(_norm(t)) for t in self.trees)
        beside = any(d == _norm(e) for e in self.env_dirs) or any(d == _norm(f.parent) for f in self.files)
        if in_tree and (n in self.NAME_NEEDLES or n.startswith(".env") or any(f in n for f in self.NAME_FRAGMENTS)):
            pass
        elif beside and (n in ("models.toml", "models.json") or n.startswith(".env")):
            pass
        else:
            return ""
        return f"names a harness file ('{basename}')"


# ---- shell command scanning ------------------------------------------------

_SEGMENT_SPLIT = re.compile(r"[;|&\n]+")
_TOKEN_SPLIT = re.compile(r"[\s<>(),=]+")
_URL_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://")
_QUOTE_CHARS = "\"'`" + _CURLY_QUOTES
_EXPANSION_CHARS = "$%`^{}"
_WILDCARD_CHARS = "*?["


def _pathlike(tok: str) -> bool:
    """A token that could name a place on disk: it has a separator, starts with a drive letter and a separator,
    or starts with ~. A bare name, a format string such as '{0}: {1}' or a dotted word is not a path: it cannot
    leave the folder it is used in, so a variable inside it is no reason to stop the run."""
    return ("/" in tok or "\\" in tok or tok.startswith("~")
            or bool(re.match(r"^[A-Za-z]:(?:[\\/]|$)", tok))
            or bool(re.search(r"\.[A-Za-z0-9]{1,5}$", tok)))  # a file name with an extension


_SEGMENT_KEEP = re.compile(r"([;|&\n]+)")
_TOKEN_OR_SPAN = re.compile(r"""(?:(?<![^\s<>(),=])(["'])([^"'`]*)\1(?![^\s<>(),=]))|[^\s<>(),=]+""")
# Digits, spaces and arithmetic only, not starting at a root (`/0`, `\1`): at most a relative name inside the project.
_ARITHMETIC = re.compile(r"(?![\\/])[0-9 .+*/()^%-]*[0-9][0-9 .+*/()^%-]*")
_FOLDER_MOVES = frozenset({"cd", "chdir", "sl", "set-location", "pushd", "push-location"})
_FOLDER_RETURNS = frozenset({"popd", "pop-location"})


def _absolute(tok: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", tok)) or tok.startswith("/")


def _groupable(content: str) -> bool:
    """A quoted piece with spaces that is one path (a drive path through "Program Files"). Only when the whole
    text reads as a single plain path: nothing that builds one at run time, no `..`, and no later word
    that could be a flag, a second path or a drive, which would be a command line inside a string."""
    if content != content.strip() or not re.search(r"\s", content) or ".." in content:
        return False
    if any(c in content for c in _EXPANSION_CHARS + _WILDCARD_CHARS + ";|&<>,=\n"):
        return False
    if content.count(":") > (1 if re.match(r"^[A-Za-z]:[\\/]", content) else 0):
        return False
    return not any(re.match(r"[-/\\.~]", w) for w in content.split()[1:])


_INTERPRETERS = frozenset({"python", "python3", "py", "pythonw", "node", "ruby", "perl"})
_CMD_C = re.compile(r'^(\s*)cmd(?:\.exe)?\s+/[ck]\s+"(.*)"\s*$', re.I | re.S)


def _first_word(segment: str) -> str:
    """The program name a segment starts with: no folder, no .exe, lower case."""
    words = segment.split(None, 1)
    name = re.split(r"[\\/]", words[0].strip(_QUOTE_CHARS))[-1].lower() if words else ""
    return name[:-4] if name.endswith(".exe") else name


_PY_PROG = (r"""(?:"[^"]*[\\/]|'[^']*[\\/]|[^\s"';&|()]*[\\/])?(?:python[\d.]*|pythonw|py)(?:\.exe)?["']?""")
_PY_BEFORE_C = re.compile(r"(?:^|[;|&\n(])\s*" + _PY_PROG + r"(?:\s+-[A-Za-z]\w*)*\s+$", re.I)
_PY_C_ARG = re.compile(r"""(?<![\w-])-c\s+("(?:[^"\\]|\\.)*"|'[^']*')""")


def _elide_interpreter_code(command: str) -> str:
    """`python -c "print(['x'])"`: the code argument of a Python interpreter is a program, not a path, so the quote
    characters inside it (string literals, dict and list keys) are not a path being built. Each such argument is
    rewritten for the scan only: quote characters, command separators and redirect characters inside it become
    spaces and a lone `/` between two operands is dropped, so its words are still judged as paths (a literal that
    names a place outside the roots is still refused) but a literal no longer counts as quote splicing. The
    program word must be at a command position with balanced quotes before it, and the text must hold nothing
    the shell would expand (`$`, a backtick, `%`, an escaped quote). Anything else comes back unchanged and is
    judged as before."""
    if "-c" not in command:
        return command
    out, last = [], 0
    for m in _PY_C_ARG.finditer(command):
        if m.start() < last:
            continue
        before = command[:m.start()]
        if before.count('"') % 2 or before.count("'") % 2 or not _PY_BEFORE_C.search(before):
            continue
        body = m.group(1)[1:-1]
        if any(c in body for c in "$`%^") or '\\"' in body or "\\'" in body:
            continue
        body = re.sub("[\"';&|<>\r\n" + _CURLY_QUOTES + "]", " ", body)
        body = re.sub(r"(?<![A-Za-z]):|:(?![\\/])", " ", body)  # a dict colon, but not a drive letter's
        out.append(command[last:m.start(1)])
        out.append(" " + _drop_infix_slashes(body) + " ")
        last = m.end(1)
    out.append(command[last:])
    return "".join(out)


def _unwrap_cmd_c(segment: str) -> str:
    """`cmd /c "type \\"x y\\""`: the command inside the cmd string, with its escaped quotes made plain, so it is
    scanned as the command line it is. Anything else (no escaped quote, no closing quote) comes back as it was."""
    m = _CMD_C.match(segment)
    if not m or '\\"' not in m.group(2) or '\\\\"' in m.group(2):
        return segment
    return m.group(1) + m.group(2).replace('\\"', '"')


def _drop_infix_slashes(text: str) -> str:
    """The quoted argument of an interpreter (`python -c "print(1 / 0)"`) with a lone `/` between two operands
    removed: that is division or prose, not the root folder. A `/` at the end, or next to a flag or a command
    (`rm -rf /`, `ls / -a`), stays and is judged as a path."""
    words = text.split(" ")
    drop = {i for i, w in enumerate(words) if w == "/" and 0 < i < len(words) - 1
            and all(words[j] and not words[j].startswith(("-", "/")) for j in (i - 1, i + 1))}
    return " ".join("" if i in drop else w for i, w in enumerate(words)) if drop else text


def _shell_tokens(segment: str) -> list[tuple[str, bool]]:
    """(text, grouped) for each word of a shell segment. A quoted path with spaces stays one word (grouped, quotes
    removed); everything else splits on whitespace and the other separators as before."""
    out: list[tuple[str, bool]] = []
    interpreter = _first_word(segment) in _INTERPRETERS
    for m in _TOKEN_OR_SPAN.finditer(segment):
        if (m.group(1) and interpreter and _ARITHMETIC.fullmatch(m.group(2)) and ".." not in m.group(2)
                and not m.group(2).strip().startswith("/")):
            continue  # build 36: a quoted sum for the program ("(4-1)/2", "1/0") names no folder outside the project
        if m.group(1) and _groupable(m.group(2)):
            out.append((m.group(2), True))
        else:
            text = m.group(0)
            if m.group(1) and interpreter and _drop_infix_slashes(m.group(2)) != m.group(2):
                text = _drop_infix_slashes(m.group(2))
            out.extend((t, False) for t in _TOKEN_SPLIT.split(text) if t)
    return out


def _through_link(tok: str) -> bool:
    """True when the path, as spelled, passes through a symlink or a Windows junction (or cannot be examined)."""
    try:
        p = Path(os.path.abspath(tok))
        for q in (p, *p.parents):
            if len(q.parts) <= 1 or not os.path.lexists(q):
                continue
            if q.is_symlink() or getattr(os.lstat(q), "st_file_attributes", 0) & 0x400:
                return True
    except (OSError, ValueError):
        return True
    return False


def link_below(root: "str | os.PathLike", folder: "str | os.PathLike") -> bool:
    """True when `folder`, or any folder on the way from `root` down to it, is a symlink, a Windows junction or another reparse point, or
    cannot be examined, or `folder` is not under `root`. (`root` itself is the person's own choice and is not looked at.) A tool that
    deletes old files of its own refuses to do it then: a link could lead the delete out of the project."""
    try:
        r = Path(os.path.abspath(root))
        cur = r
        for part in Path(os.path.abspath(folder)).relative_to(r).parts:
            cur = cur / part
            if not os.path.lexists(cur):
                continue
            if cur.is_symlink() or getattr(os.lstat(cur), "st_file_attributes", 0) & 0x400:
                return True
    except (OSError, ValueError):
        return True
    return False


# ---- quoted text that is compared or printed (Windows) ----------------------------------------------------------
# `-eq "mean: 2.67`nmedian: 3.00"` is text, but its colon reads as a hidden data stream (file.txt:stream) and its
# `n as a path built with quotes. In the scan's own copy of the command those characters become breaks between
# words, only in a quoted text that stands where PowerShell cannot take it for a file name.

# Anything that hands text on as code, anywhere in the command (quoted or not): the rule is then off. So it is
# for a rename, where PowerShell takes -ne as -NewName, shortened.
_RUNS_TEXT = re.compile(
    r"(?<![\w-])(?:cmd|powershell|pwsh|bash|sh|zsh|dash|wsl|ssh|iex|invoke-expression|invoke-command|icm|start-process"
    r"|saps|scriptblock|new-psdrive|rename-item|rni|ren)(?![\w-])", re.I)
# Or that can keep a text, or hand it on under another name.
_KEEPS_TEXT = re.compile(
    r"(?<![\w-])(?:function|filter|class|set-alias|new-alias|import-alias|sal|nal|ipal|add-member|psdefaultparametervalues)(?![\w-])"
    r"|(?<![\w-])alias:"
    r"|[$@](?:\w+:)?(?:args|matches)(?!\w)"
    r"|(?<!\w)matches(?!\w)", re.I)  # the variable by name too: Get-Variable matches, variable:matches
# An interpreter's code argument, read word by word: one pattern over the flags took time by the square of their number.
_INTERPRETER_END = re.compile(r"""(?<![\w-])(?:python[\d.]*|pythonw|py|node|ruby|perl)(?:\.exe)?["']?\Z""", re.I)
_INTERPRETER_FLAG = re.compile(r"-[\w.]+")
_CODE_FLAG = re.compile(r"(?:-c|-e|-p|--eval|--print)(?![\w-])", re.I)
# The scan splits a text at `;` and new lines too, so a folder change written inside one would move the folder
# that later paths are judged from. _folder_move strips quote marks, hence also the word right after one.
_FOLDER_WORDS = "|".join(sorted(_FOLDER_MOVES | _FOLDER_RETURNS, key=len, reverse=True))
_FOLDER_WORD = re.compile(rf"(?<![\w-])(?:{_FOLDER_WORDS})(?![\w-])", re.I)
_QUOTE_THEN_FOLDER = re.compile(rf"""["'](?:{_FOLDER_WORDS})(?![\w-])""", re.I)
# What must stand right before the opening quote.
_PLAIN_BEFORE = re.compile(
    # the right side of a comparison whose left side is an expression
    r"(?:(?:[)\]]\s*|\$\w+(?:\.\w+)*\s+)-[ci]?(?:eq|ne|like|notlike|match|notmatch|contains|notcontains)\s+"
    # a string test
    r"|\.(?:Contains|StartsWith|EndsWith)\(\s*"
    # a commit message
    r"|(?:^|[;{\n\r])\s*git\s+commit(?:\s+-[aqsv]+)*\s+(?:-a?m|--message)\s+)$", re.I)
# Or what a statement prints. Printed text can be caught and used as a name later in the command, so only a statement
# that is inside no bracket, does not finish a line before it (`$p =` and a new line) and takes nothing but the colors.
# Not Write-Error or throw: $Error and catch keep what they say.
_PRINT_BEFORE = re.compile(
    r"(?:^|;|(?<![=,|+\-*/.&!\s])\s*[\n\r])\s*(?:Write-(?:Output|Host|Warning|Verbose)|echo)\s+$", re.I)
_PRINT_AFTER = re.compile(r"(?:[ \t]+-(?:NoNewline|(?:Foreground|Background)Color[ \t]+\w+))*[ \t]*(?=[;\n\r]|\Z)", re.I)
_STATEMENT_END = re.compile(r"[;|{\n\r]")
_LABEL = re.compile(r"[A-Za-z0-9_()+\-]+")
_PLAIN_LOOK = 200  # how far around a quoted text the two patterns above look: the scan stays linear
_NAME_MAX = 255  # no file name is longer, so a longer line before a colon names nothing
_RULE_MAX = 32767  # the longest command line Windows takes; a longer text is judged as written


def _quoted_texts(command: str) -> list[tuple[int, int]] | None:
    """(opening, closing) quote positions of a PowerShell command, or None when its quoting is not simple enough to
    be sure where each text begins and ends: curly quotes, a here-string, `--%`, a backtick, `#` or `${` outside
    quotes, `$(` inside double quotes, or a quote that is never closed."""
    if "--%" in command or any(c in command for c in _CURLY_QUOTES):
        return None
    out: list[tuple[int, int]] = []
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if c in "`#" or command.startswith("${", i):
            return None
        if c not in "\"'":
            i += 1
            continue
        if i and command[i - 1] == "@":
            return None
        start = i
        i += 1
        while i < n:
            d = command[i]
            if c == '"' and d == "`":
                i += 2
                continue
            if c == '"' and command.startswith("$(", i):
                return None
            if d == c:
                if command[i + 1:i + 2] != c:
                    break
                i += 1  # a doubled quote is one quote character inside the text
            i += 1
        if i >= n:
            return None
        out.append((start, i))
        i += 1
    return out


def _runs_code(command: str) -> bool:
    """True when an interpreter is given code on the command line: its name, maybe flags, then -c, -e and the like."""
    after = False  # the words so far end in an interpreter and its flags
    for word in command.split():
        if after and _CODE_FLAG.match(word):
            return True
        after = bool(_INTERPRETER_END.search(word) or (after and _INTERPRETER_FLAG.fullmatch(word)))
    return False


def _plain_marks(command: str) -> list[tuple[int, tuple[str, ...]]]:
    """(position, names) for each character the scan may turn into a break between words, in order. `names` is empty
    for PowerShell's `n `r `t; for the colon of a label it holds what must not exist on disk."""
    if len(command) > _RULE_MAX or ('"' not in command and "'" not in command):
        return []
    if _RUNS_TEXT.search(command) or _KEEPS_TEXT.search(command) or _runs_code(command):
        return []
    texts = _quoted_texts(command)
    if not texts:
        return []
    if _QUOTE_THEN_FOLDER.search(command) or any(_FOLDER_WORD.search(command, start + 1, end) for start, end in texts):
        return []
    shape = list(command)  # the command with every text's content hidden
    for start, end in texts:
        shape[start + 1:end] = "q" * (end - start - 1)
    shape = "".join(shape)
    marks: list[tuple[int, tuple[str, ...]]] = []
    opened: list[str] = []  # the closers still owed before the text
    square = counted = 0
    for start, end in texts:
        for c in shape[counted:start]:
            if c in "({":
                opened.append(")" if c == "(" else "}")
            elif c in ")}":
                if not opened or opened.pop() != c:
                    return []  # a stray closer: not a command whose shape is understood
            elif c in "[]":  # PowerShell takes a stray one as plain text, so it never closes a bracket above
                square += 1 if c == "[" else -1
        counted = start
        look = max(0, start - _PLAIN_LOOK)
        if not opened and square == 0 and _PRINT_BEFORE.search(shape, look, start):
            if not _PRINT_AFTER.match(shape, end + 1):
                continue
        elif _PLAIN_BEFORE.search(shape, look, start):
            reach = end + 1 + _PLAIN_LOOK
            stop = _STATEMENT_END.search(shape, end + 1, reach)
            piped = stop.group() == "|" if stop else len(shape) > reach  # no end in sight: not taken as plain
            if piped:
                continue  # a later command in the pipeline could take the text for a name
        else:
            continue
        inner = command[start + 1:end]
        if "$(" in inner:
            continue
        double = command[start] == '"'
        line = word = 0  # where the current line and word of the text began
        slash = False
        i = 0
        while i < len(inner):
            c = inner[i]
            if double and c == "`":  # read in pairs, so that ``n stays a backtick and an n
                if inner[i + 1:i + 2] in ("n", "r", "t"):
                    marks += [(start + 1 + i, ()), (start + 2 + i, ())]
                    word = i + 2
                    if inner[i + 1] != "t":
                        line = i + 2
                i += 2
                continue
            if c in "\r\n":
                line = word = i + 1
            elif c.isspace():
                word = i + 1
            elif c in "/\\":
                slash = True
            elif c == ":":
                after = inner[i + 1:i + 3]
                if not slash and (after[:1] in (" ", "\r", "\n") or (double and after in ("`n", "`r"))):
                    label = inner[word:i]
                    if _LABEL.fullmatch(label) and not (len(label) == 1 and label.isalpha()):
                        whole = inner[line:i].strip() if i - line <= _NAME_MAX else ""
                        marks.append((start + 1 + i, (label, whole) if whole else (label,)))
                word = i + 1
            i += 1
    return marks


class PathGuard:
    """Hard-deny first, then the roots, then the root's mode."""

    def __init__(self, roots: RootSet, base: str | os.PathLike, hard: HardDeny):
        self.roots = roots
        self.base = Path(base).resolve()
        self.hard = hard
        # Braveheart: no path rules at all. Set by the policy when the settings say so; the path is
        # only turned into an absolute one.
        self.open_all = False
        # Piece 5, set by the session. tool_program(program Path) -> (allowed, folder to add or None) changes
        # nothing; the folders it names collect in pending_tools and the policy hands them to tool_commit only
        # after the whole command was judged (not locked, not denied).
        self.tool_program = None
        self.tool_commit = None
        self.pending_tools: list = []

    def resolve(self, raw: object, *, write: bool = False,
                base: Path | None = None) -> tuple[Path | None, str, Path | None, bool]:
        """(target, reason, matched_root, hard). On failure target is None; `hard`
        is True when a protected harness path was the reason. `base` is the folder a relative
        path starts from (the shell's current folder); it defaults to the project folder."""
        if self.open_all:
            if not isinstance(raw, str) or not raw.strip() or chr(0) in raw:
                return None, "path must be a non-empty string", None, False
            # H3: device prefixes (`\\?\`, `\\.\`, the `//?/` mixes) are never taken: the prefix survives resolve() and every
            # later comparison would miss. A plain UNC path is taken only when a root is UNC, as in the normal branch.
            if _is_device_text(raw) or (not self.roots.has_unc and _is_unc_text(raw)):
                return None, "UNC and device paths are not allowed", None, False
            # build 71: a UNC target is taken only under an explicit UNC root (never because nothing else restricts it), and never
            # when it names this machine or an administrative share (judged on the text, before anything resolves it)
            why = unc_refusal(os.path.expanduser(raw), self.roots)
            if why:
                return None, why, None, False
            try:
                target = (self.base / os.path.expanduser(raw)).resolve()
            except (OSError, ValueError, RuntimeError) as exc:
                return None, f"cannot resolve path: {type(exc).__name__}", None, False
            if _is_device_text(str(target)) or (not self.roots.has_unc and _has_unc_drive(target)):
                return None, "UNC and device paths are not allowed", None, False
            why = unc_refusal(str(target), self.roots)
            if why:
                return None, why, None, False
            if _has_unc_drive(target) and self.roots.find(target)[0] is None:
                return None, "path escapes the allowed roots", None, False
            return target, "", None, False
        if isinstance(raw, str):
            why = unc_refusal(raw, self.roots)  # on the text first: resolving a loopback UNC path would open a session to this machine
            if why:
                return None, why, None, False
        target, why = resolve_path(base or self.base, raw, allow_unc=self.roots.has_unc)
        if target is None:
            return None, why, None, False
        why = unc_refusal(str(target), self.roots)  # a junction or mapped drive that lands on this machine's share
        if why:
            return None, why, None, False
        hard = self.hard.check(target, write=write)
        if hard:
            return None, hard, None, True
        mode, root = self.roots.find(target)
        if mode is None:
            return None, "path escapes the allowed roots", None, False
        if write and mode != RW:
            where = f"'{root}'" if root else "the whole-machine root"
            return None, f"path is in a read-only root ({where})", None, False
        if write:
            try:
                if target.is_file() and os.stat(target).st_nlink > 1:
                    return None, "file has more than one hard link; it cannot be written", None, True
            except OSError:
                pass
        return target, "", root, False

    def scan_shell(self, command: str, *, write: bool = True) -> str:
        """Run every path-like token of a shell command through the guard.

        Returns a reason when any token is protected, lies in a read-only root
        (when `write`), lies outside the roots, cannot be understood as a plain
        path (variables, quote splicing, escapes), or names a harness file.
        Returns '' when every token is an ordinary path inside the roots. The
        caller turns a reason into a locked confirm. A speed bump, not a sandbox.
        """
        if self.open_all:
            return ""
        self.pending_tools = []
        try:
            return self._scan_shell(command, write)
        except Exception as exc:  # fail closed
            return f"command could not be checked ({type(exc).__name__})"

    def _scan_shell(self, command: str, write: bool) -> str:
        if write:
            ref = self.hard.mentions_write_tree(command)
            if ref:
                return "it names the harness's own code or Python environment, which it cannot change"
            ref = self.hard.mentions_write_ancestor(command)
            if ref:
                return "it names a parent folder of the harness's own code, which a shell could walk down to"
        written = command
        command = _elide_interpreter_code(command)
        # Quoted text that is only compared or printed; see _plain_marks. Nothing else reads the changed copy.
        marks = _plain_marks(command) if IS_WINDOWS and command == written else []
        used, offset = 0, 0
        # The shell's current folder, as far as the command text moves it: a relative path is judged from
        # there, so `cd sub; ..\x` names the project's x. None means a move the scan cannot follow, and
        # every later relative path is then refused.
        cwd: Path | None = self.base
        parts = _SEGMENT_KEEP.split(command)  # segment, delimiter, segment, delimiter, ...
        for n in range(0, len(parts), 2):
            start, offset = offset, offset + len(parts[n]) + (len(parts[n + 1]) if n + 1 < len(parts) else 0)
            before = parts[n - 1] if n else ""
            after = parts[n + 1] if n + 1 < len(parts) else ""
            seg = _unwrap_cmd_c(parts[n])
            # `echo hi >& "prog.exe"`: the split at & leaves a redirect target at the start of this segment.
            after_redirect = n >= 2 and parts[n - 2].rstrip()[-1:] in ("<", ">")
            toks = _shell_tokens(seg)
            if toks and seg.lstrip().lower().startswith(toks[0][0].lower()):
                moved = self._folder_move(toks, before, after, cwd)
                if moved is not False:
                    if isinstance(moved, str):
                        return moved
                    cwd = moved
                    continue
            # A folder change above was judged as written; only the words judged below see the breaks.
            chars: list[str] = []
            while used < len(marks) and marks[used][0] < start + len(parts[n]):
                at, names = marks[used]
                used += 1
                if at >= start and not (names and self._names_something(names, cwd)):
                    chars = chars or list(parts[n])
                    chars[at - start] = "\n"  # not a space: a text with a new line is never read as one path
            if chars:
                toks = _shell_tokens("".join(chars))
            first = True
            for raw, grouped in toks:
                at_command_position, first = first, False
                core = raw if grouped else raw.strip(_QUOTE_CHARS)
                # Quote splicing (ab'c'd), concatenation and variables build paths at run time.
                if any(q in core for q in _QUOTE_CHARS):
                    return f"'{raw[:60]}' builds a path with quotes or concatenation"
                if _pathlike(core) and any(c in core for c in _EXPANSION_CHARS):
                    return f"'{raw[:60]}' uses a variable, escape or expansion in a path"
                tok = core.strip()
                if not tok or tok.isdigit() or _URL_TOKEN.match(tok):
                    continue
                if tok.startswith("-"):
                    continue  # flag
                if IS_WINDOWS and re.fullmatch(r"/[A-Za-z?]", tok):
                    continue  # dir /b
                base = re.split(r"[\\/]", tok.rstrip("\\/"))[-1]
                if at_command_position and not _pathlike(tok):
                    continue  # a bare command word, not a file
                cut = min((tok.find(c) for c in _WILDCARD_CHARS if c in tok), default=-1)
                if cut >= 0:
                    tok = re.sub(r"[^\\/]*$", "", tok[:cut]) or "."
                if tok.startswith("~"):
                    tok = os.path.expanduser(tok)
                if cwd is None and not _absolute(tok):
                    return f"'{raw[:60]}': the folder the shell is in cannot be followed here"
                if at_command_position and cut < 0 and not after_redirect and self._is_tool_program(tok, cwd, seg):
                    continue  # the program being run from a tool folder: read and execute, never a write
                target, why, _root, _hard = self.resolve(tok, write=write, base=cwd)
                if target is None:
                    return f"'{raw[:60]}': {why}"
                # A harness file name counts only inside a protected folder.
                named = self.hard.protected_name(base, target.parent) if cut < 0 else ""
                if named:
                    return named
        return ""

    def _names_something(self, names: tuple[str, ...], cwd: Path | None) -> bool:
        """True when one of these is a file or folder where the shell is (or in the project folder, in case the scan
        lost track), or when that cannot be told."""
        if cwd is None:
            return True
        return any(os.path.lexists(os.path.join(str(folder), name)) for folder in {cwd, self.base} for name in names)

    def _is_tool_program(self, tok: str, cwd: Path | None, seg: str) -> bool:
        """The program word of a segment: an absolute path to an executable outside the read-write roots whose
        folder is a tool folder (see toolfolders.py). It must be the very first thing in the segment: after a
        redirect, a parenthesis or any other operator the word is a target, not a program (`>prog.exe` truncates
        it). A path through a link is not trusted either. Anything else is judged by the ordinary rules."""
        if self.tool_program is None or not _absolute(tok) or not re.match(r"""\s*["'A-Za-z/\\]""", seg):
            return False
        if _through_link(tok):
            return False
        target, _why = resolve_path(cwd or self.base, tok, allow_unc=False)
        if target is None or self.hard.check(target) or self.hard.check(target, write=True):
            return False
        if self.roots.find(target)[0] == RW:
            return False  # inside a read-write root or a read-write whole-machine root: the old rules apply
        try:
            ok, folder = self.tool_program(target)
        except Exception:  # fail closed
            return False
        if ok and folder is not None:
            self.pending_tools.append(folder)
        return bool(ok)

    def _folder_move(self, toks: list[tuple[str, bool]], before: str, after: str,
                     cwd: Path | None) -> "Path | str | None | bool":
        """A segment that starts with a folder change. False when it is not one, a reason when it must be
        refused, otherwise the folder the shell is in afterward (None when that cannot be followed)."""
        word = toks[0][0].strip(_QUOTE_CHARS).lower()
        if word in _FOLDER_RETURNS:
            return None  # popd: back to whatever an earlier pushd left
        if word not in _FOLDER_MOVES:
            return False
        target: str | None = None
        i = 1
        while i < len(toks):
            raw, grouped = toks[i]
            text = raw if grouped else raw.strip(_QUOTE_CHARS)
            low = text.lower()
            i += 1
            if low in ("-path", "-literalpath") and i < len(toks):
                raw, grouped = toks[i]
                text = raw if grouped else raw.strip(_QUOTE_CHARS)
                i += 1
            elif low in ("/d", "-l", "-p"):
                continue
            elif text.startswith(("-", "+")) or (text.startswith("/") and len(text) <= 2):
                return f"'{raw[:60]}': this folder change cannot be checked"
            if target is not None:
                return f"'{raw[:60]}': this folder change cannot be checked"
            target = text
        if target is None:  # a bare `cd`: home on POSIX, nowhere new on Windows
            return cwd if IS_WINDOWS else None
        if (not target.strip() or any(q in target for q in _QUOTE_CHARS)
                or any(c in target for c in _EXPANSION_CHARS + _WILDCARD_CHARS) or target.startswith("~")):
            return f"'{target[:60]}' is a folder change that uses a variable, wildcard or expansion"
        if cwd is None and not _absolute(target):
            return f"'{target[:60]}': the folder the shell is in cannot be followed here"
        dest, why, _root, _hard = self.resolve(target, write=False, base=cwd)
        if dest is None:
            return f"'{target[:60]}': {why}"
        if not dest.is_dir():  # a failed cd leaves the shell where it was, and the next command runs there
            return cwd
        # Only a plain `a; cd x; b` (or `cd x && b`) moves the shell for what follows. After `&&` or `||`, in a
        # pipeline or in the background the move may not happen or last, so the folder is no longer known.
        plain = not before.strip(";\n") and (not after.strip(";\n") or after == "&&")
        return dest if plain else None
