"""Evidence the harness gathers itself, so what a run claims can be checked against what happened.

Three things live here: reading a test summary out of command output, looking at a project folder before and
after (a cheap snapshot of file sizes and times), and judging whether a shell result failed or passed a test.
The MCP worker (mcpserver/engine.py) and the verification gate (gate.py) share them. Nothing here reads file
contents or changes anything.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

SNAPSHOT_FILE_LIMIT = 5000
SNAPSHOT_FOLDER_LIMIT = 2000
SNAPSHOT_DEPTH_LIMIT = 25
SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"})
# What the gate looks at: the project's own files, never the harness's state folder or git's.
GATE_SKIP_DIRS = SKIP_DIRS | {".trigami", ".scratch"}  # build 80: .scratch is the model's throwaway folder

_UNITTEST_SUMMARY = re.compile(r"Ran (\d+) tests? in [0-9.]+s\s+(OK|FAILED)([^\n]*)")
_PYTEST_SUMMARY = re.compile(r"(?<![\w.])(\d+ (?:failed|passed|errors?)(?:, \d+ (?:failed|passed|skipped|errors?|warnings?|deselected|xfailed|xpassed))*) in [0-9.]+s")
_EXIT_LINE = re.compile(r"\Aexit code (-?\d+)\b")
# Programs that run a script named in their next word ("python tests/run.py"): the script name counts too.
_INTERPRETERS = frozenset({"python", "python3", "py", "node", "pwsh", "powershell", "bash", "sh", "ruby", "php"})


def find_test_summary(text: str) -> str:
    """The last unittest or pytest summary in `text` ('Ran 28 tests: OK', '5 passed'), or ''."""
    best, at = "", -1
    for m in _UNITTEST_SUMMARY.finditer(text):
        if m.start() > at:
            tail = m.group(3).strip()
            best, at = f"Ran {m.group(1)} tests: {m.group(2)}{(' ' + tail) if tail else ''}", m.start()
    for m in _PYTEST_SUMMARY.finditer(text):
        if m.start() > at:
            best, at = m.group(1), m.start()
    return best[:120]


_TAP_LINE = re.compile(r"^[ \t]*(?:#|\u2139)[ \t]*(tests|pass)[ \t]+(\d+)[ \t]*$", re.M)


def stated_test_count(text: str) -> tuple[int | None, int | None]:
    """Build 97: (passed, total) as the output of one test run states them, either may be None. Only what the output says: the unittest
    and pytest summary `find_test_summary` returns (read with growth.passed_count), and node's TAP and spec lines ("# tests 91", "# pass 91",
    "ℹ tests 91"). Never a number from a last line, never a guess: Gradle's "BUILD SUCCESSFUL" output states no count, so (None, None)."""
    from .growth import passed_count
    summary = find_test_summary(text or "")
    if summary.startswith("Ran "):
        m = re.match(r"Ran (\d+) tests?", summary)
        return passed_count(summary), int(m.group(1)) if m else None
    if summary and re.search(r"\d+ passed", summary):
        return passed_count(summary), None
    found: dict[str, int] = {}
    for m in _TAP_LINE.finditer(text or ""):
        found[m.group(1)] = int(m.group(2))  # the last of each: one summary per run
    return found.get("pass"), found.get("tests")


def summary_passes(summary: str) -> bool:
    """True for a summary from find_test_summary that means every test passed."""
    low = summary.lower()
    if low.startswith("ran "):
        return ": ok" in low
    return "passed" in low and "failed" not in low and "error" not in low


def snapshot(root: Path, skip: frozenset = SKIP_DIRS) -> tuple[dict[str, tuple[int, int]], bool]:
    """(relative path -> (size, mtime_ns), complete). Skips folders that are noise; stops at a file limit."""
    seen: dict[str, tuple[int, int]] = {}
    complete = True
    stack = [(Path(root), 0)]
    folders = 0
    while stack:
        cur, level = stack.pop()
        folders += 1
        if folders > SNAPSHOT_FOLDER_LIMIT or level > SNAPSHOT_DEPTH_LIMIT:
            return seen, False
        try:
            it = list(os.scandir(cur))
        except OSError:
            continue
        for e in it:
            try:
                if e.is_symlink() or _is_reparse_point(e):  # a junction could lead out of the project
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name not in skip:
                        stack.append((Path(e.path), level + 1))
                elif e.is_file(follow_symlinks=False):
                    if len(seen) >= SNAPSHOT_FILE_LIMIT:
                        return seen, False
                    st = e.stat(follow_symlinks=False)
                    seen[os.path.relpath(e.path, root).replace("\\", "/")] = (st.st_size, st.st_mtime_ns)
            except OSError:
                complete = False
    return seen, complete


def _is_reparse_point(entry) -> bool:
    """A Windows junction or mount point (not reported as a symlink)."""
    try:
        return bool(entry.stat(follow_symlinks=False).st_file_attributes & 0x400)
    except (AttributeError, OSError):
        return False


def diff_snapshots(before: dict, after: dict) -> dict:
    return {
        "added": sorted(set(after) - set(before))[:100],
        "modified": sorted(k for k in set(before) & set(after) if before[k] != after[k])[:100],
        "deleted": sorted(set(before) - set(after))[:100],
    }


# ---- shell results ------------------------------------------------------------------------------------

def shell_exit_code(full_text: str) -> int | None:
    """The exit code from a shell result's leading 'exit code N' line. A timeout or other 'error:' result counts
    as -1 (a failure). None when the text says nothing about how the command ended."""
    text = str(full_text)
    m = _EXIT_LINE.match(text)
    if m:
        return int(m.group(1))
    if text.startswith("error:"):
        return -1
    return None


def shell_failed(full_text: str) -> bool:
    """A shell call failed: a nonzero exit (or a timeout) and no passing test summary in its output. PowerShell 5.1
    reports exit 1 for a passing `python ... 2>&1` because the test runner writes its summary to stderr."""
    code = shell_exit_code(full_text)
    if code is None or code == 0:
        return False
    summary = find_test_summary(str(full_text))
    return not (summary and summary_passes(summary))


# Build 121: what Windows, PowerShell, cmd, the py launcher and sh print when a program is not there. A group holds its name.
_NO_PROGRAM = re.compile(r"(?im)\b(python) was not found\b|\bno (?:suitable|installed) (py)thon(?: runtime)? found\b"
                         r"|'([^'\r\n]{1,300})' is not recognized as (?:an? |the )?(?:name of a cmdlet|internal or external command)"
                         r"|([^\s:]+): command not found[ \t\r]*$")


def _program_stem(word: str) -> str:
    """'C:\\Python312\\python.exe', 'python3' and 'npm.cmd' as python, python and npm."""
    name = re.sub(r"\.(?:exe|cmd|bat|ps1)$", "", re.split(r"[\\/]", word.lower())[-1])
    return re.sub(r"^(python|py)w?[\d.]*$", r"\1", name)


_SAYS_NOTHING = re.compile(r"\s*(?:(?:cd|chdir|sl|set-location|pushd|popd|export|set)\b|\$env:\w+\s*=|\w+=\S*\s*$|#|$)", re.I)
_ECHO = re.compile(r"\s*(?:echo|write-(?:host|output))\b(.*)", re.I | re.S)


def _stems(command: str) -> set[str]:
    return {_program_stem(w) for w in re.split(r"[\s;|&(){}'\"`=]+", command) if w}


def _started(command: str, program: str, before: str) -> bool:
    """What came out before the message that `program` is missing is the program's own, so it did start: no other part of the command can
    have printed it. The text of an `echo` part is told apart by its words, because everything on stdout comes before the message."""
    said: set[str] = set()
    for part in re.split(r"&&|\|\||[;\n]|(?<!>)&", command):
        echo = _ECHO.match(part)
        if echo:
            said |= {"true", "false", *re.findall(r"[a-z]+", echo[1].lower())}
        elif program not in _stems(part) and not _SAYS_NOTHING.match(part):
            return False
    return any(set(re.findall(r"[a-z]+", line.lower())) - said if said else line.strip() for line in before.splitlines())


def missing_program(command: str, full_text: str) -> bool:
    """The command could not start because a program it names is not on this computer. That says nothing about the project. A program
    missing further down is a failure like any other: a tool that a script of the project calls, or one missing after the script printed
    something of its own."""
    command, text = str(command or ""), _EXIT_LINE.sub("", str(full_text or ""))
    named = _stems(command)
    for m in _NO_PROGRAM.finditer(text):
        program = _program_stem(next(filter(None, m.groups())))
        if program in named and not _started(command, program, text[:text.rfind("\n", 0, m.start()) + 1]):
            return True
    return False


def program_names(command: str) -> list[str]:
    """The program a command runs, plus the script it runs when the program is an interpreter."""
    words = command.replace('"', " ").replace("'", " ").split()
    out: list[str] = []
    for i, w in enumerate(words[:3]):
        base = re.split(r"[\\/]", w)[-1].lower()
        if base.endswith(".exe"):
            base = base[:-4]
        if i == 0:
            out.append(base)
            if base not in _INTERPRETERS:
                break
        elif not w.startswith("-"):
            out.append(base)
            break
    return [b for b in out if b]


def names_command(command: str, step_text: str) -> bool:
    """The step text names this command: a backticked command in it, or the program or script it runs."""
    step_low, cmd_low = str(step_text).lower(), str(command).strip().lower()
    for tick in re.findall(r"`([^`]+)`", step_low):
        tick = tick.strip()
        if tick and cmd_low and (tick in cmd_low or cmd_low in tick):
            return True
    return any(re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", step_low)
               for name in program_names(str(command)))


def passing_test(full_text: str, command: str, step_text: str) -> bool:
    """A shell result that proves a test step: a passing test summary (whatever the exit code), or a clean exit
    of a command the step names."""
    summary = find_test_summary(str(full_text))
    if summary:
        return summary_passes(summary)
    return shell_exit_code(full_text) == 0 and names_command(command, step_text)


# ---- build 69 (A1): filtered test output, and which files a failing test run is about ---------------------------------
_OK_LINE = re.compile(r"\.\.\.\s+ok\s*$", re.I | re.M)
_BAD_MARK = re.compile(r"\.\.\.\s+(?:FAIL|FAILED|ERROR)\b|^(?:FAIL|ERROR):\s|\bFAILED\s*\(|^FAILED\s|\bTraceback\b", re.M)


def filtered_ok_summary(text: str) -> str:
    """Items 63 and 71: unittest output cut down to its per-test lines ("test_x (m.T.test_x) ... ok", for instance through
    `Select-String "ok|FAIL"`) has no "Ran N tests ... OK" line. A run that shows at least one "... ok" line and no failure
    marker at all reads as passed: "Ran N tests: OK". The caller must also have seen a test runner exit 0. '' otherwise."""
    body = str(text or "")
    n = len(_OK_LINE.findall(body))
    if n == 0 or _BAD_MARK.search(body):
        return ""
    return f"Ran {n} tests: OK"


_PYTEST_BAD = re.compile(r"^(?:FAILED|ERROR)\s+([^\s:]+?)(?:::|\s|$)", re.M)
_PYTEST_COLLECT = re.compile(r"ERROR collecting\s+([^\s]+)")
_UNITTEST_BAD = re.compile(r"^(?:FAIL|ERROR):\s+\S+\s+\(([\w.]+)\)", re.M)


def failing_test_files(text: str) -> list[str]:
    """The test files a failed test run names (lowercase, forward slashes, no `.py` for a dotted unittest name, which is a
    prefix): from pytest "FAILED path::test" and "ERROR collecting path", and unittest "FAIL: test (pkg.mod.Class.test)".
    [] when the output names none."""
    body = str(text or "")
    out: list[str] = []

    def add(p: str) -> None:
        p = p.replace("\\", "/").strip().strip("'\"").lower()
        if p and p not in out:
            out.append(p)

    for m in _PYTEST_BAD.finditer(body):
        add(m.group(1))
    for m in _PYTEST_COLLECT.finditer(body):
        add(m.group(1))
    for m in _UNITTEST_BAD.finditer(body):
        parts = []
        for seg in m.group(1).split("."):
            if seg[:1].isupper():
                break
            parts.append(seg)
        if parts:
            add("/".join(parts))
    return out


# ---- numeric targets (build 87) -------------------------------------------------------------------------------------
# A task can state a number a run must reach: "keep running grade.py until at least 98% pass", "speed test with 100,000
# rows". These helpers read such a target out of the task text and the matching figure out of a command or its output.
# They are pure and conservative: no match is better than a false match.

@dataclass(frozen=True)
class Target:
    kind: str     # "percent" (a pass or match rate) or "size" (rows, records, items, queries a run is wanted at)
    value: float  # 98.0, or 100000
    unit: str     # "%" or the noun: "rows", "records", ...
    text: str     # the phrase found in the task, for messages


_NUM = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?[kKmM]?|\d+(?:_\d+)*(?:\.\d+)?[kKmM]?)"
_PASS_WORD = r"(?:pass(?:es|ed|ing)?|match(?:es|ed|ing)?|correct(?:ly)?|ok|success(?:ful(?:ly)?)?|accura(?:cy|te)|agree(?:s|d)?|score)"
_PASS_RE = re.compile(r"(?<![\w])" + _PASS_WORD + r"(?![\w])", re.I)
_PCT = r"(\d+(?:\.\d+)?)\s*%"
_THRESH = (r"(?:(?<![\w])(?:at\s+least|no\s+(?:less|lower|fewer)\s+than|not\s+(?:less|lower|below)\s+(?:than\s+)?|"
           r"a\s+minimum\s+of|minimum(?:\s+of)?|reach(?:es|ing)?|until(?:\s+at\s+least)?|until\s+(?:it\s+)?(?:reaches|hits)|"
           r"greater\s+than\s+or\s+equal\s+to)\s*|>=\s*|≥\s*)")
_PCT_BEFORE = re.compile(_THRESH + _PCT, re.I)
_PCT_AFTER = re.compile(_PCT + r"(?:\s*\+|\s+(?:or|and)\s+(?:more|higher|better|above|up|over))", re.I)
_SIZE_NOUNS = {"row": "rows", "rows": "rows", "record": "records", "records": "records", "item": "items", "items": "items",
               "entry": "entries", "entries": "entries", "query": "queries", "queries": "queries", "user": "users",
               "users": "users", "line": "lines", "lines": "lines"}
_SIZE_RE = re.compile(r"(?<![\w.,])(" + _NUM + r")\s+(rows?|records?|items?|entry|entries|quer(?:y|ies)|users?|lines?)\b", re.I)  # the noun right after the number
_RUN_WORD = re.compile(r"(?<![\w])(?:speed|benchmark\w*|bench|perf\w*|stress|timing|timed?|insert\w*|look\s*up|throughput)(?![\w])", re.I)
SIZE_MIN = 1000
MAX_TARGETS = 3


def _to_number(token: str) -> float:
    """'100,000' / '100_000' / '100k' / '1.5m' -> 100000.0 / 100000.0 / 100000.0 / 1500000.0."""
    t = token.strip().replace(",", "").replace("_", "")
    mult = 1
    if t and t[-1] in "kK":
        mult, t = 1000, t[:-1]
    elif t and t[-1] in "mM":
        mult, t = 1_000_000, t[:-1]
    try:
        return float(t) * mult
    except ValueError:
        return 0.0


def _sentence(text: str, start: int, end: int) -> str:
    """The sentence or line around text[start:end]: cut at a line break or a period followed by a space."""
    a = max(text.rfind("\n", 0, start), text.rfind(". ", 0, start) + 1)
    cuts = [i for i in (text.find("\n", end), text.find(". ", end)) if i >= 0]
    return text[a:min(cuts) if cuts else len(text)]


def numeric_targets(task: str) -> list[Target]:
    """The checkable numbers a task states: a pass or match rate it must reach ("at least 98% pass") and a size a run
    must be done at ("speed test with 100,000 rows"). At most MAX_TARGETS; [] when nothing is clearly a target."""
    text = str(task or "")
    found: list[Target] = []
    seen: set = set()
    for rx in (_PCT_BEFORE, _PCT_AFTER):
        for m in rx.finditer(text):
            shown = f"at least {m.group(1)}%" if rx is _PCT_BEFORE else f"{m.group(1)}% or more"
            value = float(m.group(1))
            if not (0 < value <= 100) or not _PASS_RE.search(_sentence(text, m.start(), m.end())):
                continue
            if value not in seen:
                seen.add(value)
                found.append(Target("percent", value, "%", shown))
    best: dict[str, Target] = {}
    for m in _SIZE_RE.finditer(text):
        value = _to_number(m.group(1))
        unit = _SIZE_NOUNS.get(m.group(2).lower())
        if value < SIZE_MIN or not unit or not _RUN_WORD.search(_sentence(text, m.start(), m.end())):
            continue
        if unit not in best or value > best[unit].value:
            best[unit] = Target("size", value, unit, f"{m.group(1)} {m.group(2)}")
    found.extend(best.values())
    return found[:MAX_TARGETS]


# a line about coverage, progress or a resource is never a pass rate (whole line, not a window before the number)
_NOT_A_SCORE = re.compile(r"(?<![\w])(?:cov|coverage|cpu|total|progress|done|processed|fetched|downloaded|loaded|complete\w*|memory|disk|battery|ram)(?![\w])", re.I)
_PYTEST_PCT = re.compile(r"\[\s*\d+%\s*\]")
_FRACTION = re.compile(r"(?<![\w./:-])(\d+)\s*(?:/|\s+of\s+|\s+\w+\s+of\s+)\s*(\d+)(?![\w./:-])", re.I)
_SKIP_LINE = re.compile(r"^\s*(?:FAIL|FAILED|sqlite:|minisql:|expected|got)\b", re.I)


def _line_score(line: str) -> float | None:
    if "%|" in line or _SKIP_LINE.match(line) or _NOT_A_SCORE.search(line):
        return None  # a progress bar, a mismatch dump, or a coverage, progress or resource line
    line = _PYTEST_PCT.sub(" ", line)  # pytest's "[ 98%]" is progress through the run, not a rate
    passes = list(_PASS_RE.finditer(line))
    if not passes:
        return None  # a number with no pass, match, correct or score word is not a pass rate
    best: tuple[int, float] | None = None
    for m in re.finditer(_PCT, line):
        dist = min(min(abs(m.start() - p.end()), abs(p.start() - m.end())) for p in passes)
        value = float(m.group(1))
        if value <= 100 and (best is None or dist <= best[0]):
            best = (dist, value)
    if best is not None:
        return best[1]
    for m in _FRACTION.finditer(line):
        a, b = int(m.group(1)), int(m.group(2))
        if 0 < b and a <= b:
            return a * 100.0 / b
    return None


def score_of(text: str) -> float | None:
    """The pass rate a check's output shows, as a percent: a percent on a line with a pass, match, correct, ok or score
    word, or a fraction on such a line ('523/536', '523 of 536 passed'). The last such line wins; None when no line
    qualifies (a bare progress bar or a coverage figure is not a pass rate)."""
    result = None
    for line in re.split(r"[\r\n]+", str(text or "")):
        got = _line_score(line)
        if got is not None:
            result = got
    return result


def _unit_forms(unit: str) -> str:
    u = str(unit or "").strip().lower()
    stems = {u, u[:-1] if u.endswith("s") else u + "s"}
    if u.endswith("ies"):
        stems.add(u[:-3] + "y")
    return "|".join(sorted((re.escape(s) for s in stems if s), key=len, reverse=True))


def size_of(text: str, unit: str) -> int | None:
    """The largest number written next to `unit` in a command or output: '20,000 rows', 'rows: 20000', '--rows 100000',
    '100k rows', and a number after a script name ('python speed.py 5000'). None when there is none."""
    body = str(text or "")
    forms = _unit_forms(unit)
    if not forms:
        return None
    pats = [
        r"(?<![\w.,])(" + _NUM + r")\s+(?:[A-Za-z-]+\s+){0,2}?(?:" + forms + r")\b(?!\s*(?:/|per\b))",
        r"\b(?:" + forms + r")\b\s*[:=]\s*(" + _NUM + r")(?![\w.])",
        r"(?<![\w-])--?(?:" + forms + r"|n|count|size|num)(?:\s+|=)(" + _NUM + r")(?![\w.])",
    ]
    values = [_to_number(m.group(1)) for p in pats for m in re.finditer(p, body, re.I)]
    for m in re.finditer(r"\b[\w.-]+\.(?:py|js|mjs|ps1|sh)\b((?:[ \t]+(?:--?[\w-]+(?:=\S+)?|\S+))*)", body):
        values += [_to_number(a) for a in re.findall(r"(?<![\w.=-])(" + _NUM + r")(?![\w.:-])", m.group(1))]
    values = [v for v in values if v > 0]
    return int(max(values)) if values else None


def target_short(t: Target, observed: float) -> bool:
    """True when `observed` falls short of the target. Unrounded: 97.57 is short of 98."""
    return float(observed) < float(t.value)
