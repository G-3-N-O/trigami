"""Which shell commands get the longer timeout (build 54).

A plain shell call times out after 30 seconds. Builds, installs and test suites routinely run for minutes (an Android run
hit the 30 s limit on `gradlew test` three times and the model thrashed), so a command line that contains a known
long-running step gets LONG_SHELL_TIMEOUT instead. The model can also ask for more with `timeout_seconds`, up to
LONG_SHELL_CAP. A timeout the user configured is never lowered.
"""

from __future__ import annotations

import re

from . import run_tuning as _rt

LONG_SHELL_TIMEOUT = _rt.COMMAND_LONG_SECONDS  # seconds for a known build, install or test command
LONG_SHELL_CAP = _rt.COMMAND_CAP_SECONDS  # the most the model may ask for with timeout_seconds

_SPLIT = re.compile(r"&&|\|\||[;|&\n]")
_WORDS = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s\"'`()]+")
_SKIP = ("time", "call", "start", "exec", "sudo", "start-process")

# Programs where any use counts.
_ALWAYS = frozenset({"gradle", "gradlew", "mvn", "mvnw", "pytest", "py.test", "tox", "nox", "make", "cmake", "ctest", "msbuild",
                     "xcodebuild", "sbt", "mix", "bundle"})
# Programs where the first word after it decides.
_SUBS = {
    # Never "start", "run <dev server>", "watch" or "exec": those start servers that do not end, and a long timeout would just hang.
    "npm": {"install", "i", "ci", "add", "test", "t", "build", "update", "pack", "rebuild", "dedupe", "upgrade", "run", "run-script"},
    "pnpm": {"install", "i", "add", "test", "t", "build", "update", "up", "rebuild", "run"},
    "yarn": {"", "install", "add", "test", "build", "upgrade", "run"},
    "dotnet": {"build", "test", "publish", "restore", "pack", "msbuild", "clean", "tool", "new"},
    "cargo": {"build", "test", "check", "install", "bench", "clippy", "doc", "fetch", "update", "b", "t"},
    "flutter": {"build", "test", "pub", "create", "analyze", "doctor", "install"},
    "go": {"build", "test", "install", "get", "mod", "vet", "generate"},
    "pip": {"install", "download", "wheel"},
    "pip3": {"install", "download", "wheel"},
    "uv": {"pip", "sync", "add", "lock", "run", "build", "venv", "tool"},
    "poetry": {"install", "add", "update", "build", "lock"},
    "pipx": {"install", "upgrade", "run"},
}
_FINITE_SCRIPT = re.compile(r"(?:build|test|lint|compile|package|dist|typecheck|type-check|check|ci|verify|format|bundle)\b", re.I)
_PY_MODULES = {"pytest", "tox", "nox", "unittest", "build"}
_PY_PIPS = {"pip", "pip3"}


def is_long_running(command: str) -> bool:
    """True when any step of the command line (split on `&&`, `||`, `;`, `|`, `&`) is a known long-running build, install or
    test command: gradle/gradlew, npm/pnpm/yarn install and test, pip install, pytest, cargo, dotnet, mvn, flutter and friends."""
    for seg in _SPLIT.split(str(command or "")):
        words = [w.strip("\"'") for w in _WORDS.findall(seg)]
        words = [w for w in words if w]
        while words and (re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S*", words[0]) or words[0].lower() in _SKIP):
            words = words[1:]
        if not words:
            continue
        prog = re.split(r"[\\/]", words[0])[-1].lower()
        prog = re.sub(r"\.(bat|cmd|exe|ps1|sh)$", "", prog)
        rest = [w.lower() for w in words[1:]]
        plain = [w for w in rest if not w.startswith("-")]
        if prog in ("python", "python3", "py") or re.fullmatch(r"python\d(\.\d+)?", prog):
            if "-m" in rest:
                i = rest.index("-m")
                mod = rest[i + 1] if i + 1 < len(rest) else ""
                if mod in _PY_MODULES:
                    return True
                if mod in _PY_PIPS and any(w in _SUBS["pip"] for w in rest[i + 2:i + 4]):
                    return True
            continue
        if prog in _ALWAYS:
            return True
        subs = _SUBS.get(prog)
        if subs is None:
            continue
        first = plain[0] if plain else ""
        if first in ("run", "run-script"):  # npm run <script>: only the scripts that build, test or check end by themselves
            script = plain[1] if len(plain) > 1 else ""
            if not _FINITE_SCRIPT.match(script):
                continue
        if first in subs or (prog in ("npm", "pnpm", "yarn") and first.startswith("test")):
            return True
    return False


def timeout_for(command: str, base: float, long_default: float = LONG_SHELL_TIMEOUT, asked: object = None,
                reason: object = None) -> float:
    """Seconds one shell call may run. `base` is the configured plain timeout and is never lowered. A requested timeout above
    COMMAND_UNEXPLAINED_SECONDS needs a stated `reason` (build 70); without one it is held to that ceiling."""
    t = float(base)
    if isinstance(asked, (int, float)) and not isinstance(asked, bool) and asked > 0:
        top = LONG_SHELL_CAP if str(reason or "").strip() else _rt.COMMAND_UNEXPLAINED_SECONDS
        t = max(t, min(float(asked), max(top, t)))
    if is_long_running(command):
        t = max(t, float(long_default))
    return t
