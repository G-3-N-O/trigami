"""Command replay: real shell commands (and other tool calls) judged by the real guard and policy, in every mode, against stored verdicts.

This is the driver of builds 79, 80 and 84's "command replay" (`replay.py` + `cmp.py`), made importable and deterministic. Nothing
here executes a command: `Policy.check` only decides, and the guard calls below only read text.

CORPUS FILES (JSON lines, one call per line, in replay order; a Policy can carry state between rows)
    {"tool": "shell", "args": {"command": "ls <WS>"}, "expect": {"normal": "confirm|shell.not_allowlisted|-", ...}}
    `expect[mode]` is "<policy verdict>|<policy rule>|<guard facts>". Guard facts (shell rows only; "-" for other tools) are the
    letters of the guard checks that fired on the command text: m HardDeny.mentions, t mentions_write_tree, c config_home_write,
    w wildcard_secret_hit, s PathGuard.scan_shell(write=True); "none" when none fired. A crash is a result too ("error|<Name>|-").

PLACEHOLDERS (stored in the corpus instead of machine paths; filled in at replay time with this run's temp folders)
    A string value of one character repeated many times (the size-limit cases) is stored as {"$repeat": ["x", 1000001]} (plus an optional "$lead": one different first character).
    <WS>        the workspace folder          (<tmp>/Users/golden/Trigami/workspace)
    <USERHOME>  the user's home folder         (<tmp>/Users/golden); the config home is <USERHOME>/.trigami
    <HOME>      the config home                (<USERHOME>/.trigami); used where the original test kept it elsewhere
    <REPO>      this checkout of Trigami       (the folder that holds the `trigami` package)
    <PYPREFIX>  sys.prefix                     (the Python environment the tests run in)
    Each has two more spellings that keep how the path was written: `<WS:fwd>` (forward slashes) and `<WS:dbl>` (doubled
    backslashes, as inside a quoted script). Case of the original path is not kept (Windows paths are case-insensitive).

MODES (each starts with a fresh Policy and replays the rows in order)
    normal                  default Settings(), Braveheart off
    bh                      Braveheart on, the default lines (all three protect lines on)
    bh_no_settings          Braveheart on, "protect_settings" off (the other two on)
    bh_no_program           Braveheart on, "protect_program" off
    bh_no_destructive       Braveheart on, "protect_destructive" off
    bh_no_protect           Braveheart on, all three protect lines off
    (a line is turned off by `config.with_braveheart(settings, protect=<the lines that stay on>)`; the `ask_*` lines belong to the
    broker, not to Policy, so they do not change a Policy verdict)

DETERMINISM: `pinned_env` points USERPROFILE, HOME, LOCALAPPDATA, APPDATA, TEMP, TMP, TRIGAMI_HOME and COMPUTERNAME at a temp
layout, the resolver answers one public address (no DNS), `which` finds every command in a fake system folder, and the config home
starts empty. The real ~/.trigami, Credential Manager and Wisdom key folder are never read.
"""
from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from trigami.config import Settings, with_braveheart
from trigami import guard
from trigami.guard import HardDeny
from trigami.policy import Policy
from trigami.bhlines import PROTECT_KEYS

UPDATE_ENV = "TRIGAMI_GOLDEN_UPDATE"
REPO = Path(__file__).resolve().parents[2]
COMMANDS_DIR = Path(__file__).resolve().parent / "commands"

MODES: tuple[str, ...] = ("normal", "bh", "bh_no_settings", "bh_no_program", "bh_no_destructive", "bh_no_protect")
_OFF = {"bh_no_settings": "protect_settings", "bh_no_program": "protect_program", "bh_no_destructive": "protect_destructive"}


def public_resolver(host, port, proto=0):
    return [(2, 1, 6, "", ("93.184.216.34", port))]


def fake_which(name):
    return os.path.join(os.path.abspath(os.sep), "fake-system-bin", name)


def settings_for(mode: str) -> Settings:
    if mode == "normal":
        return Settings()
    if mode == "bh":
        return with_braveheart(Settings())
    if mode == "bh_no_protect":
        return with_braveheart(Settings(), frozenset())
    return with_braveheart(Settings(), frozenset(PROTECT_KEYS) - {_OFF[mode]})


# ---- placeholders -----------------------------------------------------------------------------------------------------
_TOKEN = re.compile(r"<(WS|USERHOME|HOME|REPO|PYPREFIX)(?::(fwd|dbl))?>")


def _path_pattern(path: str | os.PathLike) -> re.Pattern:
    p = str(path).replace("/", "\\")
    drive, _, rest = p.partition(":\\") if re.match(r"^[A-Za-z]:\\", p) else ("", "", p)
    comps = [c for c in re.split(r"\\+", rest) if c]
    body = r"[\\/]+".join(re.escape(c) for c in comps)
    head = (re.escape(drive) + r":[\\/]+") if drive else ""
    return re.compile(r"(?<![A-Za-z0-9_.\-])" + head + body + r"(?![A-Za-z0-9_])", re.I)


def to_placeholders(text: str, mapping: list[tuple[str, str | os.PathLike]]) -> str:
    """Replace each machine path (every spelling) with its placeholder. `mapping` is applied in order: longest paths first."""
    for name, path in mapping:
        if not str(path):
            continue

        def sub(m, name=name):
            s = m.group(0)
            style = "dbl" if "\\\\" in s else ("fwd" if "/" in s else "")
            return f"<{name}:{style}>" if style else f"<{name}>"
        text = _path_pattern(path).sub(sub, text)
    return text


def fill_text(text: str, paths: dict[str, Path]) -> str:
    def sub(m):
        p = paths[m.group(1)]
        style = m.group(2)
        if style == "fwd":
            return p.as_posix()
        if style == "dbl":
            return str(p).replace("\\", "\\\\")
        return str(p)
    return _TOKEN.sub(sub, text)


def fill(value, paths: dict[str, Path]):
    if isinstance(value, str):
        return fill_text(value, paths)
    if isinstance(value, dict):
        if "$repeat" in value and set(value) <= {"$repeat", "$lead"}:  # a long run of one character, stored compactly
            ch, n = value["$repeat"]
            return value.get("$lead", "") + ch * int(n)
        return {k: fill(v, paths) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, paths) for v in value]
    return value


# ---- the temp layout and the pinned environment ----------------------------------------------------------------------------
class Layout:
    def __init__(self, base: Path):
        self.base = base.resolve()
        self.userhome = self.base / "Users" / "golden"
        self.home = self.userhome / ".trigami"
        self.ws = self.userhome / "Trigami" / "workspace"
        self.local = self.userhome / "AppData" / "Local"
        self.roaming = self.userhome / "AppData" / "Roaming"
        self.temp = self.local / "Temp"
        for d in (self.home, self.ws, self.temp, self.roaming):
            d.mkdir(parents=True, exist_ok=True)
        self.paths = {"WS": self.ws, "USERHOME": self.userhome, "HOME": self.home, "REPO": REPO, "PYPREFIX": Path(sys.prefix)}


@contextlib.contextmanager
def pinned_env(layout: Layout):
    keys = ("USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "TRIGAMI_HOME", "COMPUTERNAME", "TRIGAMI_MODELS")
    saved = {k: os.environ.get(k) for k in keys}
    saved_tmp = tempfile.tempdir
    os.environ.update({
        "USERPROFILE": str(layout.userhome), "HOME": str(layout.userhome), "LOCALAPPDATA": str(layout.local),
        "APPDATA": str(layout.roaming), "TEMP": str(layout.temp), "TMP": str(layout.temp),
        "TRIGAMI_HOME": str(layout.home), "COMPUTERNAME": "GOLDENHOST",
    })
    os.environ.pop("TRIGAMI_MODELS", None)
    tempfile.tempdir = str(layout.temp)
    # `_short_name` asks Windows for a folder's 8.3 name (a system call per path component per command). The answer cannot change
    # during a replay, so it is remembered for the length of one: same verdicts, a few times faster.
    saved_short = guard._short_name
    guard._short_name = functools.lru_cache(maxsize=None)(saved_short)
    try:
        yield
    finally:
        guard._short_name = saved_short
        tempfile.tempdir = saved_tmp
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def new_policy(mode: str, layout: Layout) -> Policy:
    hard = HardDeny.build(layout.home)
    pol = Policy(layout.ws, settings=settings_for(mode), hard_deny=hard, resolver=public_resolver, which=fake_which)
    pol.network_blocked = lambda: False  # the real check probes the network and the OS sandbox: pinned (the default answer when the check fails)
    return pol


# ---- judging ---------------------------------------------------------------------------------------------------------------
def guard_facts(pol: Policy, tool: str, args: dict) -> str:
    cmd = args.get("command")
    if tool != "shell" or not isinstance(cmd, str):
        return "-"
    hit = []
    for letter, fn in (
        ("m", lambda: pol.hard.mentions(cmd)),
        ("t", lambda: pol.hard.mentions_write_tree(cmd)),
        ("c", lambda: pol.hard.config_home_write(cmd, cwd=pol.root)),
        ("w", lambda: pol.hard.wildcard_secret_hit(cmd)),
        ("s", lambda: pol.guard.scan_shell(cmd, write=True)),
    ):
        try:
            if fn():
                hit.append(letter)
        except Exception as x:  # a crash is a result too
            hit.append(letter.upper() + type(x).__name__)
    pol.guard.pending_tools = []
    return "".join(hit) or "none"


def judge(pol: Policy, tool: str, args: dict) -> str:
    # Each row is one call judged on its own: the "this run read outside content" marks (launch 2.0, B8) from earlier rows, which
    # come from many different runs, are cleared. That rule has its own tests in tests/test_launch_injection_gap.py.
    pol.ext_read_hosts.clear()
    pol._outside_src.clear()
    try:
        d = pol.check(tool, args)
        v, rule = d.verdict, getattr(d, "rule", "") or ""
    except Exception as x:
        return f"error|{type(x).__name__}|-"
    return f"{v}|{rule}|{guard_facts(pol, tool, args)}"


def load_corpus(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def write_corpus(path: Path, rows: list[dict]) -> None:
    text = "".join(json.dumps(r, ensure_ascii=True, separators=(",", ":")) + "\n" for r in rows)
    path.write_text(text, encoding="utf-8", newline="\n")


def replay(rows: list[dict], modes=MODES) -> dict[str, list[str]]:
    """{mode: [result per row]} for rows in order, a fresh Policy per mode, in a fresh temp layout with the environment pinned."""
    out: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory(prefix="trigami-golden-cmd-") as td:
        layout = Layout(Path(td))
        with pinned_env(layout):
            for mode in modes:
                pol = new_policy(mode, layout)
                out[mode] = [judge(pol, r["tool"], fill(r["args"], layout.paths)) for r in rows]
    return out


# ---- comparing ---------------------------------------------------------------------------------------------------------------
def mask(text: str) -> str:
    s = re.sub(r"\S{40,}", "<masked>", text)
    s = re.sub(r"(?i)(token|password|passwd|secret|api[_-]?key|bearer)\S*[\s=:]+\S+", r"\1=<redacted>", s)
    return s[:200]


def describe(row: dict) -> str:
    a = row["args"]
    c = a.get("command") or a.get("path") or a.get("url") or a.get("query") or json.dumps(a, sort_keys=True)
    return mask(str(c).replace("\n", " "))


def flips(rows: list[dict], results: dict[str, list[str]]) -> list[str]:
    """One readable line per flipped row and mode: index, tool, mode, old -> new, then the command."""
    lines = []
    for mode, res in results.items():
        for i, (row, new) in enumerate(zip(rows, res)):
            old = (row.get("expect") or {}).get(mode)
            if old != new:
                lines.append(f"row {i} {row['tool']} [{mode}] {old} -> {new} | {describe(row)}")
    return lines


def counts(rows: list[dict], mode: str) -> dict[str, int]:
    c: dict[str, int] = {}
    for r in rows:
        v = (r.get("expect") or {}).get(mode, "?").split("|", 1)[0]
        c[v] = c.get(v, 0) + 1
    return c


def store(rows: list[dict], results: dict[str, list[str]]) -> None:
    for i, r in enumerate(rows):
        r["expect"] = {m: results[m][i] for m in results}
