"""Build 121: what a shell command checks, so a later pass can settle an earlier failure of the same check.

`checks(command)` reads the test runs out of a command, and `covers(later, earlier)` says whether a pass of one command shows that
everything another command checks passes too: the same runner in the same folder, with the same or wider targets. How the interpreter
is spelled (`python`, `py -3`, a full path), quiet and verbose flags, redirects and a pipe after the run make no difference. Where the
project has its own say in which tests pytest runs (testpaths, addopts with -m, a conftest.py hook), only the same targets and filters
count. Anything this file does not know is compared word for word, so an unsure reading never settles a failure. Nothing here runs a command.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

from .gate import _LEADING_WORDS, _program_name, _split_segments, _tokens, is_test_command

PYTEST, UNITTEST = "pytest", "unittest"
_SCRATCH = (".scratch",)


@dataclass(frozen=True)
class Check:
    runner: str
    folder: tuple = ()                  # the folder the command changed into first
    targets: frozenset = frozenset()    # what it names, as path parts; empty means everything the runner finds
    narrow: frozenset = frozenset()     # options that leave tests out (-k, -m, --ignore)
    extra: tuple = ()                   # everything else that has to match word for word
    machine: str = ""                   # build 125: where it runs, "" for this computer: no run settles one on another machine

    def scratch(self) -> bool:
        """It runs files of .scratch, the model's throwaway folder, and nothing else."""
        if self.folder[:1] == _SCRATCH:
            return True
        if self.targets:
            return all(t[:1] == _SCRATCH for t in self.targets)
        return any(_parts(word, None)[:1] == _SCRATCH for word in self.extra)


_PYTHON = re.compile(r"(?:python|py)w?(?:3|(3\.\d+))?$")
_READS = frozenset({"get-content", "gc", "cat", "type", "more", "head", "tail", "select-string", "sls", "grep", "rg", "findstr", "get-childitem",
                    "gci", "ls", "dir", "echo", "write-host", "write-output", "git", "test-path", "copy-item", "cp", "move-item", "mv",
                    "remove-item", "rm", "del", "new-item", "mkdir", "set-content", "add-content", "out-file", "get-command", "where", "which"})
_CHANGES_FOLDER = frozenset({"cd", "chdir", "set-location", "sl", "pushd", "push-location"})
_ENVIRONMENT = re.compile(r"\s*(?:\$env:\w+\s*=|export\s|set\s+\w+=)", re.I)
_REDIRECT = re.compile(r"(?:\d|\*|&)?>{1,2}(.*)")
_CLEANUP_LAST = re.compile(r"[;\n]\s*(?:remove-item|ri|rm|rmdir|rd|del|erase)\b(?:[^;&|\n]|>&)*[;\s]*$", re.I)

# Options that change neither which tests run nor what a pass means.
_QUIET = {
    PYTEST: re.compile(r"-[qvsxl]+|-r\w+|--(?:quiet|verbose|exitfirst|no-header|no-summary|showlocals|cache-clear|disable-warnings"
                       r"|(?:tb|color|durations|maxfail|capture|basetemp)=.*)"),
    UNITTEST: re.compile(r"-[qvfbc]+|--(?:quiet|verbose|failfast|buffer|catch|locals)"),
}
_QUIET_VALUE = {PYTEST: {"-n", "--tb", "--color", "--durations", "--maxfail", "--capture", "--basetemp"}, UNITTEST: {"--durations"}}
_NARROW = {PYTEST: {"--lf", "--last-failed", "--sw", "--stepwise"}, UNITTEST: set()}
_NARROW_VALUE = {PYTEST: {"-k", "-m", "--deselect", "--ignore", "--ignore-glob"}, UNITTEST: {"-k"}}
_PYTEST_FILE = re.compile(r"test_.*\.py|.*_test\.py")
_PYTEST_SKIPS = re.compile(r"\..*|.*\.egg|_darcs|build|cvs|dist|node_modules|venv")  # its default norecursedirs


def cleanup_last(command: str) -> bool:
    """The command ends with a cleanup of its own (`...; Remove-Item x`), so its exit code is the cleanup's, not the tests'."""
    return bool(_CLEANUP_LAST.search(command))


def _words(segment: str) -> list[str]:
    out, skip = [], False
    for word in _tokens(segment.strip().lstrip("&").strip().rstrip(" )}")):
        redirect = _REDIRECT.fullmatch(word)
        if not skip and not redirect:
            out.append(word)
        skip = bool(redirect and not redirect[1])
    while out and (out[0].lower() in _LEADING_WORDS or out[0] == "."):
        out = out[1:]
    return out


def _parts(path: str, root) -> tuple:
    """A path as lowercase parts, relative to the project folder when it lies inside it."""
    path = path.replace("\\", "/").lower()
    base = str(root).replace("\\", "/").lower().rstrip("/") if root else ""
    if base and (path == base or path.startswith(base + "/")):
        path = path[len(base):].lstrip("/")
    path = posixpath.normpath(path) if path else "."
    return () if path == "." else tuple(path.split("/"))


def _folder(root, parts: tuple) -> Path | None:
    return Path(root) / "/".join(parts) if root else None


def _runner_check(runner: str, words: list[str], root) -> dict | None:
    """The parts of a pytest or unittest call, or None when it has an option this file does not know."""
    targets, narrow, start = [], set(), None
    words = list(words)
    discover = runner == UNITTEST and words[:1] == ["discover"]
    if discover:
        words, start = words[1:], ""
    while words:
        word = words.pop(0)
        if word in _QUIET_VALUE[runner]:
            words[:1] = []
        elif discover and word in ("-s", "--start-directory") and words:
            start = words.pop(0)
        elif discover and word in ("-p", "--pattern") and words:
            pattern = words.pop(0)
            narrow |= {"-p " + pattern} if pattern != "test*.py" else set()
        elif word in _NARROW[runner]:
            narrow.add(word)
        elif word.split("=")[0] in _NARROW_VALUE[runner]:
            narrow.add(word.replace("=", " ", 1) if "=" in word else " ".join([word, *words[:1]]))
            words[:0 if "=" in word else 1] = []
        elif _QUIET[runner].fullmatch(word):
            continue
        elif word.startswith("-") or (discover and start):
            return None
        elif discover:
            start = word
        else:
            targets.append(word)
    if runner == PYTEST:
        found = []
        for target in targets:
            path, *names = target.split("::")
            found.append(_parts(path, root) + tuple(n.lower() for n in names))
    elif targets:
        found = [_parts(re.sub(r"\.py$", "", t) if re.search(r"[\\/]|\.py$", t) else t.replace(".", "/"), root) for t in targets]
    else:
        found = [_parts(start or "", root) + ("*",)]  # "*": the test files unittest finds in that folder
    return {"targets": frozenset(found), "narrow": frozenset(narrow)}


def _python_check(words: list[str], version: str, root) -> dict:
    extra = [version] if version else []
    while words and words[0].startswith("-") and words[0] not in ("-m", "-c"):
        word = words.pop(0)
        if re.fullmatch(r"-3\.\d+", word):
            extra.append(word[1:])
        elif word in ("-X", "-W"):
            extra.append(" ".join([word, *words[:1]]))
            words = words[1:]
        elif word not in ("-3", "-u", "-B"):
            extra.append(word)
    if words[:1] == ["-m"] and words[1:2] and words[1].replace("py.test", PYTEST) in (PYTEST, UNITTEST):
        runner = words[1].replace("py.test", PYTEST)
        return {"runner": runner, **(_runner_check(runner, words[2:], root) or {"extra": tuple(words[2:])}), "before": tuple(extra)}
    if not words or words[0].startswith("-"):
        return {"runner": "python", "extra": tuple(words), "before": tuple(extra)}
    return {"runner": "python", "targets": frozenset({_parts(words[0], root)}), "extra": tuple(words[1:]), "before": tuple(extra)}


def _segment_check(words: list[str], root) -> dict:
    program = re.sub(r"\.(?:cmd|ps1|bat)$", "", _program_name(words[0]))
    rest = words[1:]
    python = _PYTHON.fullmatch(program)
    if python:
        return _python_check(rest, python[1] or "", root)
    if program in (PYTEST, "py.test"):
        return {"runner": PYTEST, **(_runner_check(PYTEST, rest, root) or {"extra": tuple(rest)})}
    if program == "node" and rest and not rest[0].startswith("-"):
        return {"runner": program, "targets": frozenset({_parts(rest[0], root)}), "extra": tuple(rest[1:])}
    if program in ("npm", "yarn", "pnpm") and rest[:1] == ["run"]:
        rest = rest[1:]
    return {"runner": program, "extra": tuple(rest)}


def checks(command: str, root: str | Path | None = None, machine: str = "") -> tuple[Check, ...]:
    """The test runs in a command, in order. () when it has none, or when it cannot be read. For a command on another `machine` the project
    folder here says nothing, so it is not looked at."""
    root = None if machine else root
    folder, setup, out = "", [], []
    try:
        for segment in _split_segments(command):
            words = _words(segment)
            while words and re.match(r"\w+=", words[0]):  # NAME=value before a command
                setup.append(words.pop(0))
            if not words:
                continue
            program = _program_name(words[0])
            if _ENVIRONMENT.match(segment):
                setup.append(" ".join(words))
            elif program in _CHANGES_FOLDER:
                folder = posixpath.join(folder, words[-1].replace("\\", "/")) if len(words) > 1 else "~"
            elif program in ("popd", "pop-location"):
                folder = "?"
            elif program not in _READS and (is_test_command(segment) or words[:2] == ["node", "--test"]):
                got = _segment_check(words, _folder(root, _parts(folder, root)))
                extra = (*setup, *got.pop("before", ()), *got.pop("extra", ()))
                out.append(Check(folder=_parts(folder, root), extra=extra, machine=machine, **got))
    except Exception:
        return ()
    return tuple(out)


# What a project can write to keep pytest away from tests it would find: settings, options it always adds, and hooks in a conftest.py.
_CONFIGS = ("pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg", "conftest.py")
_PICKS = re.compile(r"(?m)^\s*\"?(?:testpaths|norecursedirs|python_(?:files|classes|functions))\"?\s*="
                    r"|\b(?:collect_ignore|pytest_ignore_collect|pytest_collection_modifyitems)")
_ADDOPTS = re.compile(r"(?m)^[ \t]*\"?addopts\"?[ \t]*=[ \t]*(\[[^\]]*\]|\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|.*(?:\n[ \t]+\S.*)*)")
_LEAVES_OUT = re.compile(r"(?:^|[\s\"',\[])(?:-[mk]|--(?:ignore|deselect|lf|last-failed|sw|stepwise))")


def _picks_tests(root, *runs: Check) -> bool:
    """The project has its own say in which tests pytest runs, or it cannot be read: then no run is known to reach what another one ran."""
    if not root:
        return True
    folders = {Path(root)}
    for parts in (run.folder + target for run in runs for target in run.targets or [()]):
        for i in range(1, len(parts) + 1):
            if parts[i - 1].endswith(".py"):
                break
            folders.add(Path(root, *parts[:i]))
    for folder in folders:
        if not folder.is_dir():
            return True
        for path in (folder / name for name in _CONFIGS):
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                if _PICKS.search(text) or any(_LEAVES_OUT.search(value) for value in _ADDOPTS.findall(text)):
                    return True
    return False


def _pytest_finds(base: tuple, target: tuple) -> bool:
    """A run of `base` (a folder, a file or one test) includes `target`."""
    if target[:len(base)] != base:
        return False
    if any(part.endswith(".py") for part in base):
        return True
    for part in target[len(base):]:
        if part.endswith(".py"):
            return bool(_PYTEST_FILE.fullmatch(part))
        if _PYTEST_SKIPS.fullmatch(part):
            return False
    return True


def _unittest_finds(base: tuple, target: tuple, here: Path | None) -> bool:
    if base == target:
        return True
    name, base = base, base[:-1] if base[-1] == "*" else base
    if here is None or target[:len(base)] != base:
        return False
    if name == base:  # a module covers its classes and tests; a package does not cover its modules
        return any(here.joinpath(*base[:i]).with_suffix(".py").is_file() for i in range(1, len(base) + 1))
    here = here.joinpath(*base)
    for part in target[len(base):]:
        if part == "*":
            return True
        here = here / part
        if not (here / "__init__.py").is_file():  # unittest only goes into packages
            return part.startswith("test") and here.with_suffix(".py").is_file()
    return False


def _within(earlier: Check, later: Check, root) -> bool:
    if (later.runner, later.folder, later.extra, later.machine) != (earlier.runner, earlier.folder, earlier.extra, earlier.machine):
        return False
    root = None if later.machine else root
    if later.narrow and later.narrow != earlier.narrow:
        return False
    same = later.targets == earlier.targets
    if same and (later.runner != PYTEST or later.narrow == earlier.narrow):
        return True
    if later.runner == UNITTEST:
        here = _folder(root, later.folder)
        return bool(earlier.targets) and all(any(_unittest_finds(b, t, here) for b in later.targets) for t in earlier.targets)
    if later.runner != PYTEST:
        return False
    found = all(any(_pytest_finds(b, t) for b in later.targets or [()]) for t in earlier.targets or [()])  # [()]: no target is the folder itself
    return found and not _picks_tests(root, later, earlier)


def covers(later: tuple[Check, ...], earlier: tuple[Check, ...], root: str | Path | None = None) -> bool:
    """A pass of `later` shows that everything `earlier` checks passes too. A command with several runs shows only its last result, so
    it settles nothing but the same runs."""
    if not later or not earlier:
        return False
    try:
        return later == earlier or (len(set(later)) == 1 and all(_within(e, later[0], root) for e in earlier))
    except (OSError, ValueError):
        return False


def reads(check: Check, rel: str) -> bool:
    """The run may use this test file: the file and something the run names lie on one path (a run that names nothing uses them all)."""
    def stems(parts):
        return [part.rsplit(".", 1)[0] for part in parts if part != "*"]
    return any(all(a == b for a, b in zip(stems(_parts(rel, None)), stems(check.folder + target))) for target in check.targets or [()])
