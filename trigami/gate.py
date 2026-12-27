"""The verification gate (build 27): the harness, not the model, decides what counts as done.

A small local model ticks plan steps it did not do and says "done" after a failed command. The gate keeps its own
evidence, taken from the UNtruncated tool output the executor reports (Executor.on_result), and uses it three ways:

  check_done(n, text)       a plan step may be marked done only if something real happened since it opened
  check_plan_set(...)       a new plan may not silently drop steps that are still open
  final_problem()           a final answer is held (at most twice a run) while steps are open or the last
                            shell command failed

A refusal is an `error: ...` line returned by the plan tool, never a policy deny: the run goes on and the model
can fix it. The gate never allows, denies or confirms a tool call, and it never reads what the model says about
its own work. Every decision is written to the audit log (row `gate`) and sent as a `gate` agent event.

Evidence rules (ARCHITECTURE 1.31): a step opens when it enters the plan or when the previous step is marked
done, whichever is later. To be marked done it needs at least one executed tool call since it opened; a step
that says to write, create, fix and so on needs a changed project file; a step that says to test, run, verify
or check needs a passing test result and no failing one after it.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from . import outcomes, pagecheck, testguard
from .evidence import (
    RUN_TOOLS, WRITE_TOOLS, half_written, head_of, machine_of, on_machine, place, plain, program_names,
    GATE_SKIP_DIRS, Target, diff_snapshots, failing_test_files, filtered_ok_summary, find_test_summary, missing_program, names_command, numeric_targets,
    passing_test, score_of, shell_exit_code, shell_failed, size_of, snapshot, summary_passes, target_short,
)

# A command that runs a project's tests (so a run that ends in a collection or import error, with no summary, still counts).
_TEST_RUNNER = re.compile(r"\b(unittest|pytest|py\.test|jest|vitest|mocha)\b|\b(npm|yarn|pnpm)\s+(run\s+)?test\b|"
                          r"\b(cargo|go|dotnet)\s+test\b", re.I)

# Build 67 (item 43): a script whose file name says it is a test, smoke test or validator (`python smoke_test.py`, `node app.test.js`,
# `pwsh validate.ps1`). Used only by the "run the tests" step rule below, never for the end-of-run test rerun.
_TEST_SCRIPT = re.compile(r"(?:^|[\s\\/\"'=])(?:test_[\w.-]*|[\w.-]*_tests?|tests?|[\w.-]*smoke[\w.-]*|validat[\w.-]*|verify[\w.-]*|check_[\w.-]*|[\w.-]*\.(?:test|spec))"
                          r"\.(?:py|js|mjs|cjs|ts|sh|ps1|rb|bat|cmd)\b", re.I)


# Build 95 (moved here in build 96): test runs `_TEST_RUNNER` does not see: npm/yarn/pnpm with a .cmd or .ps1 suffix, and gradle or maven
# runs. `_TEST_RUNNER` itself is left alone (it drives the end-of-run rerun); `is_test_command` is the one shared classifier.
_PKG_TEST = re.compile(r"(?<![\w.-])(?:npm|yarn|pnpm)(?:\.cmd|\.ps1)?\s+(?:run\s+)?test\b", re.I)
_BUILD_TOOLS = {"gradle": "gradle", "gradlew": "gradle", "mvn": "mvn", "mvnw": "mvn"}
# Flags whose next word is a value (an excluded task, a directory), never a task to run: `gradlew assembleDebug -x testDebugUnitTest`.
_VALUE_FLAGS = {
    "gradle": {"-x", "--exclude-task", "-p", "--project-dir", "-b", "--build-file", "-c", "--settings-file", "--tests"},
    "mvn": {"-pl", "--projects", "-f", "--file", "-p"},
}


def _build_tool_test(cmd: str) -> bool:
    """A gradle run whose task name starts with `test` (`gradlew.bat testDebugUnitTest`, `:app:testReleaseUnitTest`), or `mvn test`."""
    for seg in re.split(r"[;&|\n]+", cmd):
        words = seg.replace('"', " ").replace("'", " ").split()
        for i, w in enumerate(words):
            base = re.split(r"[\\/]", w)[-1].lower()
            base = re.sub(r"\.(?:bat|cmd|exe|ps1)$", "", base)
            tool = _BUILD_TOOLS.get(base)
            if tool is None:
                continue
            skip_flags = _VALUE_FLAGS[tool]
            rest, skip = [], False
            for x in words[i + 1:]:
                if skip:
                    skip = False
                elif x.startswith("-"):
                    skip = x.lower() in skip_flags
                else:
                    rest.append(x)
            if tool == "mvn":
                return any(x.lower() == "test" for x in rest)
            return any(x.rsplit(":", 1)[-1].lower().startswith("test") for x in rest)
    return False


_ASKS_ONLY = re.compile(r"\s--(?:version|help)(?!\S)")


def _without_questions(cmd: object) -> str:
    """Build 121: the command without the parts that only ask a program for its version or its help (`pytest --version`): they run no test."""
    return "".join(" " if _ASKS_ONLY.search(part) else part for part in re.split(r"([;&|\n])", str(cmd or "")))


def is_test_command(cmd: str) -> bool:
    """Build 96: a command that runs a project's tests (a test runner, a test script, npm/yarn/pnpm test, a gradle or maven test task).
    One rule for the judge and for the result card. Import and smoke checks (`real_check`) are not tests."""
    cmd = _without_questions(cmd)
    return bool(_TEST_RUNNER.search(cmd) or _TEST_SCRIPT.search(cmd) or _PKG_TEST.search(cmd) or _build_tool_test(cmd))


UNCOUNTED_TOOLS = frozenset({"plan", "decide", "remember", "forget"})  # bookkeeping, not work
WRITE_WORDS = re.compile(r"\b(write|create|implement|add|build|make|update|fix|change|edit)\b", re.I)
TEST_WORDS = re.compile(r"\b(test|tests|run|verify|check)\b", re.I)
# Build 67 (item 43): a step that says to run or check the TESTS. Running the program itself does not prove it.
RUN_TESTS_STEP = re.compile(r"\b(run|running|execute|verify|check|pass|passes|passing)\b[^.\n]*\b(tests?|test suite|unit tests?)\b"
                            r"|\b(tests?|test suite|unit tests?)\b[^.\n]*\b(verify|check|pass|passes|passing)\b", re.I)
# Build 61, item 7f: a step that copies or backs something up needs a copy that finished cleanly, not just any tool call (a
# timed-out robocopy used to leave the step tickable). See Gate._note_copy for what counts.
COPY_WORDS = re.compile(r"\b(copy|copies|back ?up|backup|archive|clone|mirror|duplicate)\b", re.I)
# Build 69 (item 80a): a step is a copy step only when a copy WORD is used as an action. Names inside the step (paths, `code`,
# "quoted", (parenthesized) text) are removed first, so a folder called Backup or archive does not count; a word used as a noun
# ("the backup folder", "each archive") does not count; and a step that only counts, lists, prints or reports never needs a copy.
_NAMES_IN_STEP = re.compile(r"`[^`]*`|\"[^\"]*\"|'[^']*'|\([^)]*\)|\[[^\]]*\]|\b[A-Za-z]:[\\/][^\s,;]*|[\w.~-]*[\\/][\w.\\/~-]*|\b[\w-]+\.[A-Za-z][A-Za-z0-9]{0,5}\b")
_LEAD_FILLER = re.compile(r"^[\s\d.)\-*#:]*(?:(?:then|and|also|next|now|finally|first|please|step\s*\d*)\b[\s,:]*)*", re.I)
READ_ONLY_VERBS = frozenset({"print", "show", "list", "count", "display", "report", "summarize", "summarise", "tell", "state", "say",
                             "output", "echo", "describe", "explain", "answer", "reply", "present", "share", "give", "tally", "read",
                             "view", "inspect", "measure", "name", "mention", "note", "confirm", "list"})
REPORT_VERBS = frozenset({"report", "summarize", "summarise", "tell", "state", "say", "describe", "explain", "answer", "reply",
                          "present", "share", "give", "conclude", "mention"})
_COPY_NOUN_BEFORE = re.compile(r"\b(?:the|each|every|both|that|this|those|these|same|its|their|our|your|old|existing)\s+$", re.I)
_COPY_NOUN_AFTER = re.compile(r"^\s+(?:folders?|director(?:y|ies)|dir|locations?|drives?|disks?|paths?|zips?|files?|sets?|copies)\b", re.I)


def _lead_verb(text: str) -> str:
    """The first real word of a step ("Print the number..." -> "print"), after numbering and filler like "then"."""
    rest = _LEAD_FILLER.sub("", str(text or ""), count=1)
    m = re.match(r"[A-Za-z]+", rest)
    return m.group(0).lower() if m else ""


_TEST_FOLDER_NAMES = frozenset({"tests", "test", "spec", "specs", "__tests__", "src", "lib", "app", "unit", "integration", "e2e", "source"})
_PROJECT_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", "package.json", "Cargo.toml", "go.mod", "requirements.txt", ".git", "pom.xml")


def _has_project_marker(folder: Path) -> bool:
    try:
        return any((folder / m).exists() for m in _PROJECT_MARKERS)
    except OSError:
        return False


def _separate_projects(root: Path) -> int:
    """How many folders directly under `root` look like projects of their own (a shared workspace folder holds several)."""
    try:
        return sum(1 for e in Path(root).iterdir() if e.is_dir() and not e.name.startswith(".") and _has_project_marker(e))
    except OSError:
        return 0


def is_copy_step(text: str) -> bool:
    """True when the step asks for something to be copied or backed up (see the notes above)."""
    plain = _NAMES_IN_STEP.sub(" ", str(text or ""))
    if _lead_verb(plain) in READ_ONLY_VERBS:
        return False
    for m in COPY_WORDS.finditer(plain):
        before, after = plain[:m.start()], plain[m.end():]
        if _COPY_NOUN_BEFORE.search(before) or _COPY_NOUN_AFTER.match(after):
            continue
        return True
    return False


def is_read_only_step(text: str) -> bool:
    """A step that only counts, lists, prints or reports (no write, no copy, no test run asked for)."""
    plain = _NAMES_IN_STEP.sub(" ", str(text or ""))
    return _lead_verb(plain) in READ_ONLY_VERBS and not RUN_TESTS_STEP.search(plain) and not WRITE_WORDS.search(plain)


def test_counts(summary: str) -> tuple[int | None, int | None]:
    """(failed, total) from a find_test_summary string ('4 failed, 15 passed', 'Ran 19 tests: FAILED (failures=4)'), None when unknown."""
    low = str(summary or "").lower()
    if low.startswith("ran "):
        m = re.match(r"ran (\d+) tests?", low)
        if not m:
            return None, None
        bad = sum(int(x) for x in re.findall(r"(?:failures|errors)=(\d+)", low))
        return bad, int(m.group(1))
    failed = sum(int(x) for x in re.findall(r"(\d+) (?:failed|errors?)", low))
    passed = sum(int(x) for x in re.findall(r"(\d+) passed", low))
    return (failed, failed + passed) if (failed or passed) else (None, None)


def failure_tail(text: str, limit: int = 1200) -> str:
    """A bounded tail of a failing test run that keeps the failing test names and the error lines (data for the model, not instructions)."""
    lines = [ln.rstrip()[:200] for ln in str(text or "").splitlines() if ln.strip() and not ln.startswith("exit code")]
    key = [ln for ln in lines if re.match(r"\s*(?:FAILED|ERROR|FAIL:|E\s{2,}|\w*(?:Error|Exception)\b|assert)", ln)]
    picked = (key[-25:] + lines[-1:]) if key else lines[-15:]
    out, seen = [], set()
    for ln in picked:
        if ln not in seen:
            seen.add(ln)
            out.append(ln)
    return "\n".join(out)[-limit:]


def _wrap_up_step(text: str) -> bool:
    from .speed import WRAP_UP_STEP  # local import: speed does not import gate, but keep gate light at import time
    return bool(WRAP_UP_STEP.search(str(text or "")) or re.search(r"(?:REPORT|summary)", str(text or "")))


def is_report_step(text: str) -> bool:
    """Item 81: "Report result", "Summarize what was done", "Tell the user ...": the answer itself is the work, so the step can
    be ticked without a tool call. A step that names a file or asks for a test run is not one."""
    t = str(text or "")
    if _lead_verb(t) not in REPORT_VERBS or RUN_TESTS_STEP.search(t) or _PATH_IN_STEP.search(t):
        return False
    return not re.search(r"\b(?:copy|copies|delete|remove|install|create|write to|save)\b", t, re.I)


_COPY_PROGRAMS = frozenset({"robocopy", "xcopy", "copy", "cp", "rsync", "scp", "tar", "zip", "unzip", "7z", "7za", "compress-archive",
                            "expand-archive", "copy-item", "cpi", "rclone", "mv", "move", "move-item"})
_LEADING_WORDS = frozenset({"then", "do", "else", "elif", "if", "while", "until", "!", "time", "sudo", "call", "nohup", "exec", "env",
                            "command", "builtin"})
_SEPARATORS = set(";|{(\n")


def _split_segments(command: str, amp: bool = True) -> list[str]:
    """The command cut into the pieces that each start a program: at `;` `&&` `||` `|` `&` (not `>&` or `&>`), braces,
    parentheses and line ends, but never inside quotes, and with comments (`# ...`, `rem ...`, `:: ...`) dropped. A backtick
    escapes the next character (PowerShell); a backslash does not (it ends Windows paths: "C:\\dir\\")."""
    segs: list[str] = []
    cur: list[str] = []
    quote = ""
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if quote:
            cur.append(c)
            if c == "`" and quote == '"' and i + 1 < n:
                cur.append(command[i + 1])
                i += 1
            elif c == quote:
                quote = ""
        elif c == "`" and i + 1 < n:
            cur.append(c + command[i + 1])
            i += 1
        elif c in "'\"":
            quote = c
            cur.append(c)
        elif c == "#" and (not cur or cur[-1] in " \t;|{(" ):  # a comment runs to the end of the line
            while i < n and command[i] != "\n":
                i += 1
            continue
        elif c in _SEPARATORS or (c == "&" and amp and not (i > 0 and command[i - 1] in ">&") and not (i + 1 < n and command[i + 1] in ">&")):
            segs.append("".join(cur))
            cur = []
        elif c == "&" and amp and i + 1 < n and command[i + 1] == "&":
            segs.append("".join(cur))
            cur = []
            i += 1
        else:
            cur.append(c)
        i += 1
    segs.append("".join(cur))
    return [s for s in segs if s.strip()]


def _tokens(segment: str) -> list[str]:
    """The words of one segment with their quotes taken off."""
    out: list[str] = []
    cur: list[str] = []
    quote = ""
    has = False
    for c in segment:
        if quote:
            if c == quote:
                quote = ""
            else:
                cur.append(c)
        elif c in "'\"":
            quote, has = c, True
        elif c in " \t\r":
            if cur or has:
                out.append("".join(cur))
            cur, has = [], False
        else:
            cur.append(c)
    if cur or has:
        out.append("".join(cur))
    return out


def _program_name(word: str) -> str:
    base = re.split(r"[\\/]", word.strip())[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def _copy_program(command: str, depth: int = 0) -> str:
    """The copy program a command RUNS ("robocopy", "cp", "git clone", ...) or "". Only the first word of each command counts, so a
    word inside `echo robocopy`, `Write-Host robocopy`, a comment or a quoted string never does. A leading `&`, a `cmd /c`,
    `powershell -Command` or `Start-Process` wrapper is looked through; `cd x; robocopy a b` counts."""
    if depth > 4:
        return ""
    command = re.sub(r"(?im)^[ \t]*(rem\b|::).*$", "", command)  # a cmd comment line
    for seg in _split_segments(command, amp=True):
        toks = _tokens(seg.strip().lstrip("&").strip())
        while toks and (toks[0].lower() in _LEADING_WORDS or (toks[0] == "." and len(toks) > 1)):
            toks = toks[1:]
        if not toks:
            continue
        prog = _program_name(toks[0])
        if prog in ("cmd", "powershell", "pwsh"):
            for k, t in enumerate(toks[1:], 1):
                low = t.lower()
                if (prog == "cmd" and low in ("/c", "/k", "/s")) or (prog != "cmd" and low.startswith("-c") and not low.startswith("-ex")):
                    if prog == "cmd" and low == "/s" and k + 1 < len(toks) and toks[k + 1].lower() in ("/c", "/k"):
                        continue
                    found = _copy_program(" ".join(toks[k + 1:]), depth + 1)
                    if found:
                        return found
                    break
            continue
        if prog in ("start-process", "saps", "start"):
            value_params = {"-argumentlist", "-workingdirectory", "-windowstyle", "-redirectstandardoutput", "-redirectstandarderror",
                            "-redirectstandardinput", "-verb", "-credential", "-environment", "-loaduserprofile"}
            k, target = 1, ""
            while k < len(toks):
                low = toks[k].lower()
                if low == "-filepath" or (low.startswith("-f") and len(low) > 1 and "-filepath".startswith(low)):
                    target = toks[k + 1] if k + 1 < len(toks) else ""
                    break
                if low in value_params:
                    k += 2
                    continue
                if low.startswith(("-", "/")):
                    k += 1
                    continue
                target = toks[k]
                break
            if target and _program_name(target) in _COPY_PROGRAMS:
                return _program_name(target)
            continue
        if prog in _COPY_PROGRAMS:
            return prog
        if prog == "git" and len(toks) > 1 and toks[1].lower() == "clone":
            return "git clone"
    return ""


_LISTING_COMMAND = re.compile(r"\b(dir|ls|get-childitem|gci|du|measure-object|test-path|stat|find|tree|wc|diff|compare-object|fc)\b", re.I)
_HEAD_EXIT = re.compile(r"exit code (-?\d+)(?:\n|$)")
_JOB_DONE = re.compile(r"job [0-9a-f]{12}: finished with exit code 0(?:\n|$)")
# A file named in a plan step: a backticked path, or a word with a file extension ("write parser.py", "dist/app.exe").
_PATH_IN_STEP = re.compile(r"`([^`\s]+)`|(?<![\w/.\\-])((?:[\w.-]+[/\\])*[\w-]+\.[A-Za-z][A-Za-z0-9]{0,5})(?![\w/-])")
# A command that is itself a check: its name says so.
_CHECK_COMMAND = re.compile(r"smoke|validat|verif|self[-_ ]?test|health[-_ ]?check|\bcheck(?!out)|\blint|\btest", re.I)
# Output that says a check passed or a program came up and stayed up.
_PASS_OUTPUT = re.compile(r"\b(all checks passed|checks? passed|validation (passed|ok|succeeded)|valid(ated)?\b|"
                          r"smoke (test )?(passed|ok)|verified|0 errors|no (errors|problems|issues)|"
                          r"still running|stayed (up|alive)|is running|process (is )?(alive|running)|"
                          r"started (ok|successfully)|(?<!not )ok\b|success(ful(ly)?)?)\b", re.I)
_FAIL_OUTPUT = re.compile(r"\b(traceback|exception|fatal|failed|failure|error:|(?<!no )(?<!0 )errors? found|invalid|not found)\b", re.I)
_LAUNCH_COMMAND = re.compile(r"\.exe\b|start-process|get-process", re.I)

# ---- "still running" is not proof (build 38a) -------------------------------------------------------------------
# A GUI app or a packaged exe can sit on an error dialog ("Unhandled exception in script") and still be a live process.
# A command that LAUNCHES a program needs a real signal: the app's own exit code from a smoke run, an import check, or a
# window title that is not an error. Output that only says the process is alive never proves anything.
_AT_CMD_START = r"(?:^|[;&|(\n])\s*"  # a program name counts as a launch only where a command starts
_DETACHED_LAUNCH = re.compile(r"\bstart-process\b|\bget-process\b|\bsubprocess\.popen\b|\bpopen\s*\(|"
                              + _AT_CMD_START + r"(?:start\s+[\"'\w.\\/]|tasklist\b|pgrep\b|ps\s+(?:aux|-e))", re.I)
_NOT_A_PROGRAM = frozenset({"python", "python3", "py", "pip", "pip3", "pyinstaller", "nuitka", "git", "node", "npm", "npx", "yarn",
                            "iscc", "cargo", "dotnet", "msbuild", "powershell", "pwsh", "cmd", "bash", "sh", "make", "cmake", "dir",
                            "ls", "echo", "type", "cat", "copy", "move", "del", "rm", "cp", "mv", "where", "which", "signtool",
                            "7z", "tar", "robocopy", "xcopy", "go", "rustc", "java", "javac", "mvn", "gradle", "ruby", "php"})
_SMOKE_FLAG = re.compile(r"(?<![\w-])--?(smoke[-_]?test|smoke|self[-_]?test|selftest|version|headless|no[-_]?gui|check|test[-_]mode|import[-_]check)\b", re.I)
_IMPORT_CHECK = re.compile(r"\bpython[\w.]*\s+(?:-\w\s+)*-c\s+[\"'].*\bimport\b|\bimportlib\b|\bnode\s+-e\s+[\"'].*\brequire\b", re.I)
_WINDOW_TITLE = re.compile(r"(?im)^\s*(?:main\s*window\s*title|window\s*title|mainwindowtitle|title)\s*[:=]\s*(\S.*?)\s*$")
_ERROR_TITLE = re.compile(r"unhandled exception|fatal error|failed to execute script|traceback|not responding|\bcrash(ed)?\b|"
                          r"\bexception\b|^\W*error\W*$|application error|runtime error", re.I)
# An error dialog or a crash report shown by a program, anywhere in the output.
_ERROR_DIALOG = re.compile(r"unhandled exception in script|fatal error detected|failed to execute script|"
                           r"(main\s*window\s*title|window\s*title|title)\s*[:=]\s*\W*(error|exception|traceback)\b", re.I)

_GUI_STEP = re.compile(r"\.exe\b|\bexe\b|\bgui\b|\bwindow\b|\blaunch|\bpackaged\b|\binstaller\b", re.I)
GUI_PROOF_HELP = ("A program that is still running is NOT proof it works (a GUI exe can sit on an error dialog). Prove it "
                  "with a smoke run's exit code (a windowed exe returns at once, so use Start-Process -Wait -PassThru and "
                  "its ExitCode), an import check, or a window title that is not an error; after any patch later than "
                  "the last packaging step, rebuild and re-run that check.")
GATE_STALE_BUILD = ("You gave a final answer, but you changed source files after the last packaging step ({build}) and have "
                    "not run a real check since: the packaged program may not match the code any more. Rebuild if needed, then "
                    "run the program's smoke test (--smoke-test or --self-test; a windowed exe returns at once, so use "
                    "$p = Start-Process <exe> -ArgumentList --smoke-test -Wait -PassThru; exit $p.ExitCode), an import check "
                    "(python -c \"import app.ui; app.ui.main\") or look at the window title, and fix what fails. "
                    "A program that is merely still running proves nothing.")
# A command that packages a program.
_BUILD_COMMAND = re.compile(r"\bpyinstaller\b|\bnuitka\b|cx_freeze|py2exe|\bbriefcase\b|electron-builder|"
                            r"dotnet\s+publish|\bmsbuild\b|\biscc\b|npm\s+run\s+(build|dist|package)|\bcargo\s+build\b|"
                            r"\bsetup\.py\s+(build|bdist)", re.I)
_SOURCE_EXTS = (".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".ps1", ".cs", ".rs", ".go", ".java", ".kt", ".swift", ".c", ".cpp", ".h", ".rb", ".php", ".spec")


_ALIVE_PHRASES = re.compile(r"still running|stayed (up|alive)|is running|process (is )?(alive|running)|(still|is) alive|"
                            r"responding|started (ok|successfully)", re.I)


def launches_program(command: str, text: str = "") -> bool:
    """The command starts a program and walks away from it: Start-Process, Get-Process, a process listing, or an exe
    whose output only says it is alive. A foreground run of a command-line exe that exits 0 is not a launch."""
    cmd = str(command or "")
    if _DETACHED_LAUNCH.search(cmd):
        return True
    if not _LAUNCH_COMMAND.search(cmd) or not _ALIVE_PHRASES.search(str(text or "")):
        return False
    words = cmd.replace('"', " ").replace("'", " ").replace("&", " ").split()
    first = re.split(r"[\\/]", words[0])[-1].lower() if words else ""
    first = first[:-4] if first.endswith(".exe") else first
    return first not in _NOT_A_PROGRAM


def real_check(command: str) -> bool:
    """The command is itself a real check of a program: an import check, or a smoke / self-test / version run of an exe
    (or any command that says smoke or self-test)."""
    cmd = str(command or "")
    if _IMPORT_CHECK.search(cmd):
        return True
    if not _SMOKE_FLAG.search(cmd):
        return False
    words = cmd.replace('"', " ").replace("'", " ").replace("&", " ").split()
    first = re.split(r"[\\/]", words[0])[-1].lower() if words else ""
    first = first[:-4] if first.endswith(".exe") else first
    runs_exe = bool(_LAUNCH_COMMAND.search(cmd)) and first not in _NOT_A_PROGRAM
    return runs_exe or bool(re.search(r"smoke|self[-_]?test", cmd, re.I))


def blind_exe_run(command: str, text: str) -> bool:
    """A smoke run of an exe whose exit code means nothing: a windowed (GUI-subsystem) exe started straight from the shell
    returns at once and reports no exit code, so `app.exe --smoke-test` shows 0 even when the app ignores the flag. It
    proves something only through `Start-Process ... -Wait -PassThru` (and its ExitCode) or by printing something."""
    cmd = str(command or "")
    if _IMPORT_CHECK.search(cmd):
        return False
    words = cmd.replace('"', " ").replace("'", " ").replace("&", " ").split()
    first = re.split(r"[\\/]", words[0])[-1].lower() if words else ""
    first = first[:-4] if first.endswith(".exe") else first
    if re.search(r"start-process", cmd, re.I):
        return not (re.search(r"-wait\b", cmd, re.I) and re.search(r"exitcode", cmd, re.I))
    if first in _NOT_A_PROGRAM or not _LAUNCH_COMMAND.search(cmd):
        return False
    body = plain(text)
    if body.lstrip().lower().startswith("exit code"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
    return not body.strip()


def smoke_ok(command: str, text: str) -> bool:
    """A real check ran (an import check, or a smoke / self-test / version run) and its result can be believed."""
    return real_check(command) and not blind_exe_run(command, text)


def error_dialog(text: str) -> bool:
    """The output shows an error dialog or a crash report from a program (PyInstaller's 'Unhandled exception in script',
    'Fatal error detected', a window title that says Error)."""
    body = str(text or "")
    if _ERROR_DIALOG.search(body):
        return True
    return any(_ERROR_TITLE.search(m.group(1)) for m in _WINDOW_TITLE.finditer(body))


def strong_signal(command: str, text: str, code: int | None = 0) -> bool:
    """A launch that proved something: it exited 0 AND (the command is a smoke run or an import check, or the output
    shows a window title that is not an error), and the output shows no error dialog."""
    if code != 0 or error_dialog(text):
        return False
    cmd = str(command or "")
    if (_SMOKE_FLAG.search(cmd) or _IMPORT_CHECK.search(cmd)) and not blind_exe_run(cmd, text):
        return True
    return any(not _ERROR_TITLE.search(m.group(1)) for m in _WINDOW_TITLE.finditer(str(text or "")))


def alive_only(command: str, text: str, code: int | None = 0) -> bool:
    """True for a command that launched a program and shows no real signal: all it can say is that the process is alive."""
    return launches_program(command, text) and not strong_signal(command, text, code)


# Build 87: reading a run's own shell records against the numbers a task states.
_SCRIPT_NAME = re.compile(r"[\w.-]+\.(?:py|js|mjs|ps1|sh|rb|bat|cmd)\b", re.I)
_SPEED_RUN = re.compile(r"speed|bench|perf|stress|timing|throughput|insert|populate|scale|(?<![\w-])--?(?:rows|records|items|entries|queries|users|lines)\b", re.I)
_SPEED_OUTPUT = re.compile(r"\b(?:benchmark\w*|throughput|inserts?|inserted|look\s*ups?|speed)\b|rows\s*(?:/|per)\s*s", re.I)


def _script_of(command: str) -> str:
    """The first script file a command runs ('grade.py' in 'cd x; python grade.py 520 7 > out.txt'), lowercase, or ''."""
    m = _SCRIPT_NAME.search(str(command or ""))
    return m.group(0).lower() if m else ""


KEPT_SHELL_RECORDS = 200
KEPT_OUTPUT_CHARS = 3000
MAX_CORRECTIVES = 2  # held final answers per run

# Build 97: the one line every send-back of a final answer carries (holds, review, goldfish, finish check, nudges): the answer goes straight
# to the person who asked, who never sees these notes, and its numbers must match the last test run.
OWNER_LINE = ("Your next answer goes straight to the person who asked, who does not see this note: start with the result of their request, "
              "not a reply to this note, and make every number in it and in any report match your last test run.")


def owner_note(text: str) -> str:
    """`text` with the owner line appended (after a blank line), unless it already carries it."""
    text = str(text or "")
    return text if OWNER_LINE in text else text.rstrip() + "\n\n" + OWNER_LINE


GATE_OPEN_STEPS = ("You gave a final answer, but these plan steps are not done:\n{steps}\n"
                   "Which of them are really done? Mark those done with the plan tool, and finish the rest, or tell me plainly "
                   "why you cannot and what you need from me. Do not mark a step done until the work is really done.")
GATE_PAGE_CHECK = ("You gave a final answer, but view_page's page check failed for {pages} and nothing has passed since:\n{detail}\n"
                   "A web page that shows up but throws errors or has dead buttons is not working. Fix the cause (a script error on "
                   "the first line usually means a wrong script tag, for example a module loaded as a classic script), then run "
                   "view_page on it again. If you cannot fix it, say plainly that the page does not work and why.")
GATE_FAILED_SHELL = ("You gave a final answer, but the last command you ran failed:\n{command}\n"
                     "Fix the problem and run it again, or tell me plainly that it failed and why. Do not say the "
                     "work is done while a command is failing.")

# Phrases anywhere in the last paragraph that ask for the user's say-so ("I want your OK before deleting anything").
_ASKS_ANYWHERE = re.compile(
    r"\b(your (ok|okay|approval|permission|go-ahead|go ahead|confirmation|decision)"
    r"|before i (proceed|go ahead|continue|delete|run)|before proceeding"
    r"|confirm (that|whether|if)|let me know (if|whether|which|when|how)"
    r"|waiting (for|on) (your|you|a reply|an answer|input|approval|confirmation)"
    r"|do you want me|awaiting your)\b", re.I)
_HAND_OFFS = ("do you want", "would you like", "should i", "shall i", "which ", "can you", "could you",
              "please confirm", "let me know which", "tell me which")


def _norm_path(path: object) -> str:
    """A path as the gate compares it: lowercase, forward slashes, no leading ./"""
    p = str(path or "").strip().strip("`'\"").replace("\\", "/").lower()
    while p.startswith("./"):
        p = p[2:]
    return p


def is_code_file(path: str) -> bool:
    """A path (as `_norm_path` leaves it) that names a code or test file: the files whose change makes an earlier test run stale."""
    return path.endswith(_SOURCE_EXTS) or testguard.is_test_path(path)


def _names_check(command: str) -> bool:
    """The command runs tests, or a program or script whose own name says it is a check."""
    return is_test_command(command) or real_check(command) or any(
        _CHECK_COMMAND.search(name) for part in _split_segments(command) for name in program_names(part))


def _is_check(rec: dict) -> bool:
    """A shell record of a test run or another check."""
    return bool(rec["summary"]) or _names_check(rec["command"])


def _newest_each(records: list[dict]) -> list[dict]:
    """The newest of these shell records for each machine."""
    return list({r.get("machine", ""): r for r in records}.values())


def _edits_files(command: str) -> bool:
    """A command that writes or edits files, as the tracker judges it."""
    from .track import _FILE_WRITER, _QUOTED
    return bool(_FILE_WRITER.search(_QUOTED.sub(" ", command)))


def validating_run(rec: dict) -> bool:
    """A shell record that validated something without a unittest/pytest summary (build 36): it exited 0 and either
    its own name says it is a check (smoke, validate, verify, check, lint, test) or its output says it passed, or
    it launched a program (an .exe, Start-Process) and the output shows it came up, and nothing in the tail
    reads as a failure. Evidence is still required: a plain `dir` or `echo` is neither."""
    if rec.get("code") != 0:
        return False
    command, text = str(rec.get("command", "")), str(rec.get("text", ""))
    tail = plain(text).partition("\n")[2]
    if _FAIL_OUTPUT.search(tail):
        return False
    if error_dialog(text):
        return False
    if real_check(command):
        return smoke_ok(command, text)  # a blind exe run (no exit code, no output) proves nothing
    if launches_program(command, tail):  # build 38a: a launch needs a real signal; "still running" is not one
        return strong_signal(command, tail)
    if _CHECK_COMMAND.search(command):
        return True
    if _LAUNCH_COMMAND.search(command):
        return bool(_PASS_OUTPUT.search(tail))
    return bool(_PASS_OUTPUT.search(tail)) and bool(re.search(r"\b(python|node|pwsh|powershell|py|cargo|npm|dotnet)\b|\.(py|ps1|js|bat|cmd)\b", command, re.I))


def proves(rec: dict, step_text: str) -> bool:
    """Whether a shell record counts as passing evidence for a check/test step. A launch counts only with a real signal."""
    command, text = str(rec.get("command", "")), str(rec.get("text", ""))
    if error_dialog(text):
        return False
    if smoke_ok(command, text) and rec.get("code") == 0:
        return True
    if launches_program(command, text) and not find_test_summary(text):
        return strong_signal(command, text, rec.get("code"))
    return passing_test(text, command, step_text) or validating_run(rec)


# Build 43: a model that has done nothing yet and asks for the go-ahead to START the work it was given ("Nothing is built
# yet. Give me the go-ahead and I will start"). Narrow on purpose: it is only used when no work call was made in the run.
_GO_AHEAD = re.compile(
    r"go[- ]?ahead|\b(shall|should|may|can|could) i (now |then )?(proceed|start|begin|continue|build|implement|write|create)\b"
    r"|\b(do you|would you) (want|like) me to\b|\bwant me to (start|begin|proceed|build|implement|write|create|go)\b"
    r"|\bready to (start|begin|proceed|build|implement)\b|\bonce you (confirm|approve|say|give|let me know)\b"
    r"|\bpermission to (start|begin|proceed|build|write|create|implement)\b|\bawait(ing)? (your|the) (approval|confirmation|instruction|word)\b"
    r"|\b(confirm|approve) (and|so) i\b|\blet me know (when|if you(?:'d| would)? like)", re.I)
_PROJECT_WORDS = re.compile(r"\b(files?|code|program|app|apps|script|scripts|tests?|functions?|modules?|calculator|project|repo|bug|class|api|folders?|directory|website|page|cli|library|package|py|js|html|css|json|csv|database|server|game|tool|feature)\b")
_TASK_VERBS = ("build", "create", "write", "make", "implement", "add", "fix", "update", "change", "refactor", "rename", "remove",
               "delete", "generate", "set up", "setup", "install", "convert", "port", "migrate", "debug", "run", "modify",
               "extend", "improve", "optimize", "develop", "design", "scaffold", "put together", "turn", "finish", "complete")


def _page_key(args: object) -> str:
    """The page a view_page call looked at, by file name (the same page by path or by http://localhost/ is one page)."""
    url = str(args.get("url", "")) if isinstance(args, dict) else ""
    path = url.replace("\\", "/").split("#")[0].split("?")[0].rstrip("/")
    name = path.rsplit("/", 1)[-1].lower()
    return name if name and "." in name else "index.html"


def asks_for_go_ahead(final: str) -> bool:
    """True when a reply asks for permission or a go-ahead to begin (as opposed to reporting)."""
    return bool(_GO_AHEAD.search(str(final or "")[-1500:]))


_BUDGET_OUT = re.compile(
    r"(?i)(?:(?:model[- ]call|step|call|run|tool)s?\W+(?:budget|limit|cap)\W+(?:\w+\W+){0,3}?(?:exhaust|reach|hit|exceed|used up|spent|ran out|run out|over)"
    r"|(?:budget|limit)\W+(?:\w+\W+){0,4}?(?:exhaust|reached|hit|exceeded|used up|spent)"
    r"|(?:ran|run|running|out) (?:out )?of (?:model[- ]calls|steps|calls|budget|model[- ]call budget)"
    r"|(?:out of|no more) (?:model[- ]calls|steps|calls)"
    r"|(?:reached|hit|exceeded) (?:\w+ ){0,3}(?:limit|budget) (?:of|on) (?:\w+ ){0,2}(?:model[- ]calls|steps|calls)"
    r"|(?:stopped|stopping|ended|paused)\W+(?:\w+\W+){0,3}?(?:step|call|model[- ]call)s? (?:limit|budget))")
_BUDGET_NEXT = re.compile(r"(?i)\b(?:another|a new|a fresh|the next|next|continue|resume|re-?run|run (?:it )?again|pick (?:it )?up)\b")


def reports_budget_out(final: str) -> bool:
    """True when a final message says the run stopped because the model-call (step) budget ran out, and points at another run
    or a continue. Narrow on purpose: a bare "budget" (a budget-tracker app) does not count, and neither does a real question
    that is not about carrying on."""
    text = " ".join(str(final or "").split())
    return bool(_BUDGET_OUT.search(text)) and bool(_BUDGET_NEXT.search(text))


_FINISHED = re.compile(
    r"(?i)(?:^|[\n.!:*#>-]\s*)\W*(?:done|finished|complete[d]?|all done|all set|everything (?:is )?(?:done|complete|finished|in place)"
    r"|the (?:task|work|job|implementation|program|tool|script) is (?:done|finished|complete[d]?|ready)"
    r"|i(?:'ve| have) (?:finished|completed|implemented|built|written|fixed|done)\b)")
_UNFINISHED = re.compile(
    r"(?i)\b(?:still (?:need|have|has|to do|open|remain|missing|fail|not)|remaining (?:step|work|item|task)s?|not (?:yet )?(?:finished|done|complete|working|implemented)"
    r"|(?:can ?not|can't|could not|couldn't|unable to) (?:finish|complete)|next,? (?:i will|i'll|step)|i will (?:now |next |then )?(?:continue|go on|carry on)"
    r"|i'll (?:now |next |then )?(?:continue|go on|carry on)|to be continued|work in progress|progress report)\b")


def says_finished(final: str) -> bool:
    """Build 56. True when a final message plainly says the work is finished ("Done.", "All done", "I have implemented...") and
    says nothing that points at more work to do. Used so that plan steps the model never ticked do not start an automatic
    "Continue" turn after it said it was done (that cost a 20-minute run nine more minutes). Narrow on purpose: a progress
    report, a budget report and a question all return False."""
    text = " ".join(str(final or "").split())
    if not text or reports_budget_out(text) or asks_the_user(text):
        return False
    return bool(_FINISHED.search(text)) and not _UNFINISHED.search(text)


_RULE_WORDS = re.compile(
    r"(?i)\b(?:must|must not|mustn't|should|shall|never|always|only|exactly|each|every|unless|do not|don't|cannot|can't|at least|at most|"
    r"no more than|no fewer than|has to|have to|need to|required|ignore|treat|when|if)\b")
_BULLET = re.compile(r"^\s*(?:[-*+\u2022]|\d{1,2}[.)]|[a-z][.)])\s+")
SPEC_RULES_MIN = 3
SPEC_RULES_MAX = 12
SPEC_RULE_CHARS = 200


def spec_rules(task: str) -> list[str]:
    """Build 56. The stated rules of a task text: every bullet or numbered line, and every sentence with a rule word (must, never,
    always, only, exactly, each, every, unless, do not, ...), in order, each cut to SPEC_RULE_CHARS, at most SPEC_RULES_MAX. The
    run's finish check shows these back to the model so it tests each one. Fewer than SPEC_RULES_MIN rules means the task is
    not a spec, and the list comes back empty (a short instruction is not checked rule by rule)."""
    rules: list[str] = []
    for line in str(task or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [line] if _BULLET.match(line) else [p.strip() for p in re.split(r"(?<=[.!?])\s+", line) if p.strip()]
        for part in parts:
            if _BULLET.match(part) or _RULE_WORDS.search(part):
                text = _BULLET.sub("", part)
                if len(text) >= 12 and text not in rules:
                    rules.append(text[:SPEC_RULE_CHARS])
    return rules[:SPEC_RULES_MAX] if len(rules) >= SPEC_RULES_MIN else []


def is_work_task(task: str) -> bool:
    """True when the task text is a plain instruction to make or change something (not a question): it starts with an
    imperative verb (optionally after "please", "can you", "could you", "i want you to"...) and is not a question."""
    t = " ".join(str(task or "").split()).lower()
    if not t:
        return False
    t = re.sub(r"^(please|ok(ay)?|hey|so|now|then)[,: ]+", "", t)
    t = re.sub(r"^(can|could|would|will) you (please )?", "", t)
    t = re.sub(r"^(i (want|need|would like|'d like) (you )?to |you (should|need to|must) |let's |lets )", "", t)
    if any(t.startswith(v + " ") or t == v for v in _TASK_VERBS):
        return bool(_PROJECT_WORDS.search(t))  # "write a haiku" needs no tool; "write a calculator" does
    return False


def asks_the_user(final: str) -> bool:
    """True when a final answer is a real question to the user, so the run must wait for them. Conservative:
    a question mark in the last paragraph's last sentence, or a hand-off phrase that opens a sentence in the last
    paragraph. "I don't need anything from you, unless you'd rather..." is a report, not a question."""
    paras = [p.strip() for p in str(final).strip().split("\n\n") if p.strip()]
    if not paras:
        return False
    last = paras[-1]
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", last) if s.strip()]
    if sentences and "?" in sentences[-1]:
        return True
    if last.rstrip("\"')*_ ").endswith("?") or _ASKS_ANYWHERE.search(last):
        return True
    return any(s.lower().lstrip("-*#> 0123456789.)").startswith(_HAND_OFFS) for s in sentences)



_PLAN_NOISE = re.compile(r"[^a-z0-9 ]+")
_PLAN_LEAD = re.compile(r"^\s*(?:[-*]|\d+[.)])\s*")


def plan_key(text: str) -> str:
    """A plan step for comparing: lowercase, no leading number or bullet, no punctuation, one space between words."""
    t = _PLAN_LEAD.sub("", str(text).lower())
    return " ".join(_PLAN_NOISE.sub(" ", t).split())


def _covered(key: str, pool: set) -> bool:
    words = [w for w in key.split() if len(w) >= 3]
    return bool(words) and sum(w in pool for w in words) * 2 >= len(words)


class Gate:
    """Evidence and step openings for one agent. `root` is the project folder (for the file-change check);
    `audit` an AuditLog; `emit(kind, data)` the agent's event sink. The Agent sets the last two when they are
    missing, so a bare Gate(root) works."""

    def __init__(self, root: str | Path | None = None, audit=None, emit: Callable[[str, dict], None] | None = None):
        self.root = Path(root) if root else None
        self.audit = audit
        self.emit = emit
        self.task = ""  # build 87: the task text, for the numeric targets it states (the Agent sets it with set_task)
        self.away = ""  # build 125: the machine this run's project is on (the Agent sets it), "" for a project here
        self.start_run()

    def start_run(self) -> None:
        """Forget everything: a new run starts with no evidence and no openings (the Agent loads its plan next)."""
        self.task = ""
        self.edit_review = None
        self.calls = 0  # executed tool calls that did real work (not plan, decide, remember, forget)
        self.shells: list[dict] = []  # one record per shell call: command, code, summary, failed, text
        self.prior_shells: list[dict] = []  # build 95: shell records of the segment before an automatic resume; only the finish-check menu reads them
        self.pictures: list[dict] = []  # build 126: pictures the model was shown (call, machine, path); only the finish-check menu reads them
        self.steps: list[str] = []
        self.done: list[bool] = []
        self.openings: dict[str, dict] = {}
        self.page_checks: dict[str, tuple[bool, str]] = {}  # build 54: page -> (passed, the check's text); the last view_page result of each
        self._snap: tuple[int, dict | None] | None = None  # (self.calls when taken, snapshot or None)
        self._run_snap: dict | None = None  # the project folder when the first plan was set
        self.written: set[str] = set()  # paths write_file wrote this run (lowercase, forward slashes)
        self.copy_events: list[tuple[int, str]] = []  # (call number, kind) of what happened that bears on a copy or backup step (item 7f)
        # Stale packaged build (build 38a): call numbers of the last packaging command, the last source write and the
        # last real check (a smoke run, an import check, a non-error window title); whether a source file was written
        # after a packaging step.
        self.last_build = self.last_write = self.last_proof = 0
        # Build 125: `last_write` and `last_test_write` are the newest write on any machine, so an earlier test pass goes stale wherever the
        # file is. These two are the newest on this computer only: what to run or read in the project folder here is asked of them.
        self.local_write = self.local_test_write = 0
        self.away_write = 0  # call number of the newest call that changed a file on another machine
        # Per machine, the call number of the newest call that changed code or tests there, that may have (a script), and that wrote any file.
        # A test run there proves the code there only when its own number is higher (farchange.py says what a command did).
        self.changed_there: dict[str, int] = {}
        self.unsure_there: dict[str, int] = {}
        self.touched_there: dict[str, int] = {}
        self.patched_after_build = False
        self.build_command = ""
        self._built_snap: dict | None = None  # the project right after the last packaging command, then after each later look
        self.tests_before: dict[str, str] | None = None  # test files as the run found them (testguard.capture)
        self.last_test_write = 0  # call number of the last write_file to a test file
        self.end_tests: dict | None = None  # build 88: the newest failing end-of-run test rerun: command, detail, tail, counts, names, at_call
        self.last_end_fail: dict | None = None  # build 88: the failure a hold sent back (counts, snapshot), until a real fix is seen
        self.end_reran: dict[str, int] = {}  # build 94: command (whitespace-normalized) the end check reran itself -> call number of that rerun
        self._rerunning = False  # build 88: True while the harness's own end-of-run rerun goes through the shell
        self.end_suspect = ""  # build 88: why a pass after a failing end rerun is not accepted as fixed ("" when it is)
        self._judged: tuple[int, str] | None = None  # build 88 review: (call count, why) of the newest pass that was not accepted: no second rerun until a call happens
        self.widen_suite = False  # build 88 review: the Agent sets it for a run with no ceiling only; then the end rerun is the whole tests folder and a pass is confirmed
        self.blocked_tests: dict | None = None  # build 67: the last test command that was denied or declined (never ran): {"call", "command", "why"}

    def note_blocked(self, name: str, args: object, status: str, text: str) -> None:
        """Build 67 (item 43): a shell call that never ran (denied by a rule, or declined at a card). It leaves no shell record,
        so without this a blocked test run looked like no attempt at all. Only test commands are kept."""
        if name not in RUN_TOOLS or status not in ("denied", "declined"):
            return
        command = str(args.get("command", "")) if isinstance(args, dict) else ""
        runs = _without_questions(command)
        if _TEST_RUNNER.search(runs) or _TEST_SCRIPT.search(runs):
            self.blocked_tests = {"call": self.calls, "command": command[:200], "why": str(text or "")[:200]}

    def _test_run_seen(self) -> bool:
        """A test command that really ran in this run and did not fail: a passing summary, or a test runner that exited 0."""
        for rec in self.shells:
            if rec["failed"] or rec.get("test_state") == "zero":
                continue
            if rec["summary"] and summary_passes(rec["summary"]):
                return True
            if rec["code"] == 0 and is_test_command(rec["command"]):
                return True
        return False

    def tests_not_run_why(self, text: str) -> str:
        """Build 67 (item 43): why a step that says to run or check the tests cannot be done: the attempt was blocked, or no test
        run was seen. Running the program itself is not running the tests. "" when the step is not such a step or tests ran."""
        if not RUN_TESTS_STEP.search(text) or self._test_run_seen():
            return ""
        if self.blocked_tests is not None:
            return (f"the attempt to run the tests was blocked (`{self.blocked_tests['command'][:100]}`), so the tests have not run; "
                    "say so plainly or run them another way, but do not mark this step done")
        if any(r["summary"] or is_test_command(r["command"]) for r in self.shells):
            return ""  # tests ran and failed: the ordinary rule below says so
        return "this step says to run the tests, but no passing test run has been seen in this run (running the program itself does not count)"

    def capture_tests(self) -> None:
        """Remember the project's test files now (the start of the run), once per run."""
        if self.tests_before is None and self.root is not None:
            self.tests_before = testguard.capture(self.root)

    def end_check(self, run_shell: Callable[[str], object] | None) -> tuple[str, str]:
        """The last look before a run may call itself done (build 41): (status, note), or ('', '') when all is well.
        1. If the run changed code and the project's test command is known (the run itself ran one), run it again
           through `run_shell(command)` -> ToolResult (the ordinary shell path, so policy and approvals still apply).
           A nonzero exit, or a failing summary, makes the run "tests_failed" with the summary. Skipped when the run's
           own last test run passed after its last code change, and when no test command is known.
        2. Compare the test files with the start of the run (testguard): weakened is "tests_weakened", changed
           is "test_changes" (still done, with the files named)."""
        report = testguard.compare(self.tests_before, self.root)
        wstatus, wnote = testguard.describe(report)
        rec = next((r for r in reversed(self.shells) if r.get("tool") == "shell" and (
            r["summary"] or (_TEST_RUNNER.search(_without_questions(r["command"])) and not missing_program(r["command"], r["text"])))), None)
        changed = self.local_write > 0 or self.local_test_write > 0 or bool(report["weakened"] or report["modified"])
        self.end_suspect = ""
        if self.edit_review and (self.local_write or self.edit_review.last_artifact):
            # Own freshness for all local suites together. Never replay the same
            # command again via the legacy single-suite end check below.
            self.edit_review.check(self, run_shell)
            rec = None
            if self.edit_review.state == "failed" and wstatus != "tests_weakened":
                return "tests_failed", wnote
        cached = self.end_tests
        if cached is not None and cached["at_call"] == self.calls and cached.get("status"):
            return cached["status"], cached["note"] + (" " + wnote if wnote else "")  # build 88: nothing ran since: the same verdict, no second run
        if self._judged is not None and self._judged[0] == self.calls and self._judged[1] and self.widen_suite:
            self.end_suspect = self._judged[1]  # the same pass, nothing ran since: the same verdict, no second run
            return wstatus, wnote
        confirm = self.widen_suite and self.last_end_fail is not None  # build 88: after a failure was sent back, the pass is confirmed by a fresh whole-suite run
        if rec is not None and (changed or confirm) and run_shell is not None and not (
                not rec["failed"] and not confirm and rec["call"] > max(self.local_write, self.local_test_write)):
            command = self._whole_suite_command(rec["command"]) if self.widen_suite else rec["command"]
            self._rerunning = True
            self.end_reran[" ".join(str(rec["command"]).split())] = self.calls
            try:
                res = run_shell(command)
            except Exception:
                res = None
            finally:
                self._rerunning = False
            if res is not None and getattr(res, "status", "") == "ok":
                text = str(getattr(res, "text", ""))
                summary = find_test_summary(text)
                if shell_failed(text) or (summary and not summary_passes(summary)):
                    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("exit code")]
                    detail = summary or (lines[-1] if lines else "exit code " + str(shell_exit_code(text)))
                    foreign = self._foreign_failure_note(text, command, report)
                    if foreign:  # item 81: the failures belong to other folders, not to what this run made
                        self.note("end_tests_other_folders", command=command[:200], summary=detail[:200])
                        return "", (foreign + (" " + wnote if wnote else ""))
                    self.note("end_tests_failed", command=command[:200], summary=detail[:200])
                    failed, total = test_counts(summary)
                    self.end_tests = {"command": command, "detail": detail, "tail": failure_tail(text), "failed": failed, "total": total,
                                      "names": failing_test_files(text), "at_call": self.calls}
                    self.last_end_fail = {"total": total, "snap": self._snapshot_now(), "names": list(self.end_tests["names"])}
                    msg = (f"Not done: the project's tests do not pass. `{command[:120]}` reported: "
                           f"{detail[:160] or 'a failure'}.")
                    self.end_tests.update(status="tests_failed", note=msg)
                    return "tests_failed", (msg + (" " + wnote if wnote else ""))
                self.end_tests = None
                if self.widen_suite:
                    self._judge_pass(summary)
        broken = [k for k, (ok, _t) in self.page_checks.items() if not ok]
        if broken:  # build 54: the run goes on being "done", but its text never claims a page works that the check failed
            self.note("end_page_check_failed", pages=", ".join(broken)[:200])
            pnote = ("Not verified: the page check failed for " + ", ".join(broken)[:160] + " (console errors or buttons that do nothing), "
                     "so it may not work.")
            wnote = (wnote + " " if wnote else "") + pnote
        if wstatus:
            self.note("end_" + wstatus, files=", ".join(p for p, _ in report["weakened"]) or ", ".join(report["modified"]))
        return wstatus, wnote

    def _whole_suite_command(self, command: str) -> str:
        """Build 88: a pytest run that named one file or test is rerun over the project's whole `tests` folder, so the counts are real
        ("4 of 19"). Anything else (another runner, no tests folder, a folder already named) is rerun as the model ran it."""
        try:
            if (self.root is None or not (Path(self.root) / "tests").is_dir() or not re.search(r"\bpytest\b", command)
                    or re.search(r"(?:^|[\s;&|])cd\s", command)):  # a command that changes folder first may be a subfolder project: leave it
                return command
            toks = command.split()
            narrow = [t for t in toks if re.search(r"\.py(?:::|$)|::", t) and not t.startswith("-")]
            if not narrow:
                return command
            kept, put = [], False
            for t in toks:
                if t in narrow:
                    if not put:
                        kept.append("tests")
                        put = True
                    continue
                kept.append(t)
            return " ".join(kept)
        except Exception:
            return command

    def _judge_pass(self, summary: str) -> None:
        """A passing end rerun after a failure that was sent back: fixed only when the test count did not drop and a non-test file
        changed since the failure; otherwise `end_suspect` says why and the failure stays on record."""
        prev = self.last_end_fail
        if prev is None:
            return
        _failed, total = test_counts(summary)
        why = ""
        if total is not None and prev.get("total") is not None and total < prev["total"]:
            why = f"the suite now has {total} tests where the failing run had {prev['total']}"
        else:
            now = self._snapshot_now()
            before = prev.get("snap")
            if now is not None and before is not None:
                diff = diff_snapshots(before, now)
                # any changed file that is not a test counts: a fix may be a .json, .toml, requirements.txt, .yaml or .md fixture
                if not any(not testguard.is_test_path(p) and not p.lower().endswith((".pyc", ".pyo", ".log", ".tmp"))
                           for k in ("added", "modified") for p in diff[k]):
                    why = "no code file changed since the failure, only tests (or nothing)"
        self._judged = (self.calls, why)
        if why:
            self.end_suspect = why
            self.note("end_tests_failed", command="(the rerun)", summary=("not accepted as fixed: " + why)[:200])
        else:
            self.last_end_fail = None

    def end_failure_line(self) -> str:
        """"4 of 19 project tests fail (transactions)." from the newest failing end rerun, else ""."""
        e = self.end_tests
        if not e:
            return ""
        names = []
        for n in e.get("names") or []:
            n = re.sub(r"^(?:.*/)?", "", n.split("::")[0])
            n = re.sub(r"^test_", "", re.sub(r"\.py$", "", n))
            if n and n not in names:
                names.append(n)
        where = f" ({', '.join(names[:3])}{', ...' if len(names) > 3 else ''})" if names else ""
        if e.get("failed") and e.get("total"):
            return f"{e['failed']} of {e['total']} project tests fail{where}."
        return f"the project's tests fail{where}."

    def targets_met_line(self, task: str | None = None) -> str:
        """"Targets met: grade 98.8%, speed test 100,000 rows." for the stated targets the shell records show met, else ""."""
        task = self.task if task is None else task
        parts: list[str] = []
        try:
            targets = numeric_targets(task)
            for t in (x for x in targets if x.kind == "percent"):
                seen = self._percent_seen(task)
                if seen is not None and not target_short(t, seen[0]):
                    shown = f"{seen[0]:.2f}".rstrip("0").rstrip(".")
                    name = re.sub(r"\.\w+$", "", seen[1]) if seen[1] and seen[1] != "the check" else "pass rate"
                    parts.append(f"{name} {shown}%")
            for t in (x for x in targets if x.kind == "size"):
                got = self._size_seen(t.unit)
                if got is not None and not target_short(t, got):
                    parts.append(f"speed test {got:,} {t.unit}")
        except Exception:
            return ""
        return ("Targets met: " + ", ".join(parts) + ".") if parts else ""

    def _foreign_failure_note(self, text: str, command: str, report: dict) -> str:
        """Item 81: a test rerun at a shared workspace root can collect other projects' tests. "" when the failing tests are (or
        may be) this run's own; else the plain note saying the failures were outside what the run touched, so they do not fail it.
        Failures count as foreign only when every named failing test file lies in a top-level folder that holds no file this run
        wrote or changed, and that is not a plain tests/src folder (which belongs to the project at the root) or is a folder of
        its own (it has a project marker). When the output names no file, only a bare runner at a root that holds two or more
        separate projects is let off."""
        if self.root is None:
            return ""
        touched = {p.lower() for p in self.written} | self._changed_in_run()
        touched |= {str(p).replace("\\", "/").lower() for p in (report.get("modified") or [])}
        touched |= {str(p).replace("\\", "/").lower() for p, _w in (report.get("weakened") or [])}
        tops = {t.split("/", 1)[0] for t in touched if "/" in t}
        root_low = str(self.root).replace("\\", "/").lower().rstrip("/") + "/"
        named = []
        for f in failing_test_files(text):
            f = f[len(root_low):] if f.startswith(root_low) else f
            named.append(f.removeprefix("./"))
        if named:
            for f in named:
                top = f.split("/", 1)[0] if "/" in f else ""
                if (not top or top in tops or top.startswith(".trigami") or top == ".scratch"
                        or (top in _TEST_FOLDER_NAMES and not _has_project_marker(self.root / top))):
                    return ""  # a root-level test file, a folder the run touched, or the project's own tests folder
            folders = ", ".join(sorted({f.split("/", 1)[0] for f in named})[:4])
            return (f"Not counted against this run: tests failed only in other folders ({folders}), which this run did not touch, "
                    "so they do not fail this run.")
        bare = not any(re.search(r"[\\/]|\.py$|\.js$|::", tok) for tok in command.split()[1:])
        if bare and _separate_projects(self.root) >= 2:
            return ("Not counted against this run: the test run covered other projects in the same workspace folder and does not say "
                    "which tests failed, so it does not fail this run.")
        return ""

    # ---- evidence ---------------------------------------------------------------------------------------
    def on_result(self, name: str, args: object, status: str, full_text: str) -> None:
        """Executor callback: `full_text` is the output before truncation."""
        if status != "ok" or name in UNCOUNTED_TOOLS:
            return
        text = str(full_text)
        if name == "view_page":  # build 54: the page check (console errors, click-through) is evidence like a shell result
            verdict = pagecheck.failed(text)
            if verdict is not None:
                self.page_checks[_page_key(args)] = (not verdict, text[text.find("Page check:"):][:400])
        if name in RUN_TOOLS:
            self.calls += 1
            command = str(args.get("command", "")) if isinstance(args, dict) else ""
            machine = machine_of(name, args)
            code = shell_exit_code(text)
            summary = find_test_summary(text)
            if not summary and code == 0 and _TEST_RUNNER.search(command):
                summary = filtered_ok_summary(text)  # items 63/71: only the per-test "... ok" lines were kept by a filter
            self.shells.append({
                "end_rerun": self._rerunning, "call": self.calls, "tool": name, "machine": machine, "command": command, "code": code,
                "summary": summary, "failed": shell_failed(text), "head": self._head_exit(name, text),
                # The head (the exit code) and the tail (where a test summary sits) are all that is judged.
                "text": head_of(text) + "\n" + plain(text)[-KEPT_OUTPUT_CHARS:],
            })
            self._trim_records()
            rec = self.shells[-1]
            if self.edit_review:
                from .editreview import classify
                classify(rec, text)
                if not machine:  # build 125: it runs what it knows again in the project folder, so it only knows what ran there
                    self.edit_review.observe(rec, self.root)
            outcomes.note("check", rec)
            self._note_copy(name, command, text)
            if machine and code == 0 and _edits_files(command):
                self.away_write = self.calls
            if machine and not text.startswith("error"):  # it ran there; whatever its exit code, it may have written before it failed
                self._mark_there(machine, command, bool(summary))
            if rec["code"] == 0 and not machine and _BUILD_COMMAND.search(command):
                self.last_build, self.build_command = self.calls, command.strip()[:80]
                self._built_snap = self._snapshot_now()  # the source as it was packaged
            elif self.last_build:
                self._watch_source()  # a command may have patched a source file (a patch script, Set-Content)
            if strong_signal(command, text, rec["code"]) and (launches_program(command, text) or real_check(command)):
                self.last_proof = self.calls
        elif half_written(name, text):  # ... but this one may have left half a file, so an earlier pass there proves nothing any more
            if is_code_file(_norm_path(args.get("path", ""))):
                self.changed_there[machine_of(name, args)] = self.calls
        elif not text.startswith("error"):  # a tool that failed did nothing
            self.calls += 1
            self._note_copy_tool(name, text)
            if name == "remote_job_start" and isinstance(args, dict):
                self._mark_there(machine_of(name, args), args.get("command"))
            if name in WRITE_TOOLS and isinstance(args, dict):
                machine, path = machine_of(name, args), _norm_path(args.get("path", ""))
                is_test, is_source = testguard.is_test_path(path), path.endswith(_SOURCE_EXTS)
                self.written.add(place(path, machine))
                if is_test:
                    self.last_test_write = self.calls
                if is_source:
                    self.last_write = self.calls
                if machine:
                    self.away_write = self.touched_there[machine] = self.calls
                    if is_source or is_test:
                        self.changed_there[machine] = self.calls
                    return  # the packaged build, the source watch and the edit review below are about the project folder here
                if is_test:
                    self.local_test_write = self.calls
                if is_source:
                    self.local_write = self.calls
                    if self.edit_review:
                        self.edit_review.written(self.root, args["path"])
                    self.patched_after_build = self.patched_after_build or self.last_build > 0
                elif self.edit_review:
                    self.edit_review.artifact(self.root, args["path"], self.calls)
                if self.last_build:
                    self._watch_source(own_write=True)

    def _mark_there(self, machine: str, command: object, tested: bool = False) -> None:
        """What a command did to the files of its machine. A change before the command's own last check is one that check has seen."""
        from .farchange import BEFORE, effect
        did = effect(command, tested)
        for marks, at in ((self.changed_there, did.code), (self.unsure_there, did.unsure)):
            if at:
                marks[machine] = max(marks.get(machine, 0), self.calls - (at == BEFORE))
        if did.wrote:
            self.touched_there[machine] = self.calls

    def _trim_records(self) -> None:
        """Keep the newest shell records. In a run that uses other machines a check that failed stays until one on its machine follows, or
        200 looks around on another machine would make the failure forgotten."""
        old, kept = self.shells[:-KEPT_SHELL_RECORDS], self.shells[-KEPT_SHELL_RECORDS:]
        if not old:
            return
        failing = []
        if any(r["machine"] for r in self.shells):
            for i, r in enumerate(old):
                if r["failed"] and not r["end_rerun"] and _is_check(r) and not any(
                        x["machine"] == r["machine"] and _is_check(x) for x in [*old[i + 1:], *kept]):
                    failing.append(r)
        self.shells[:] = failing + kept

    @staticmethod
    def _head_exit(tool: str, text: str) -> int | None:
        """The exit code from Trigami's OWN head line of a shell or remote_run result, and nowhere else: output a machine
        prints (even a line reading "exit code 0") is never looked at. A local shell result starts with the line; a remote
        one starts with a label line, then optionally a `note:` line, then the line (evidence.plain). A timeout has no such line (None)."""
        m = _HEAD_EXIT.match(plain(text))
        return int(m.group(1)) if m else None

    def _note_copy(self, tool: str, command: str, text: str) -> None:
        """Item 7f: what a shell or remote_run call says about a copy. Kinds, by call number: "clean_copy" (a copy command that
        ended with exit code 0, or 1 to 7 for robocopy, which means files were copied), "run_ok" (any other command that
        exited 0), "listing" (a listing or size check that exited 0), "run_bad" (a nonzero exit or no exit at all: a timeout)."""
        code = self._head_exit(tool, text)
        program = _copy_program(command)  # build 62: the program a command runs, not a word that appears in it
        if code is None:
            kind = "run_bad"
        elif program and (code == 0 or (1 <= code <= 7 and program == "robocopy")):
            kind = "clean_copy"
        elif code != 0:
            kind = "run_bad"
        elif _LISTING_COMMAND.search(command) and not program:
            kind = "listing"
        else:
            kind = "run_ok"
        self.copy_events.append((self.calls, kind))

    def _note_copy_tool(self, name: str, text: str) -> None:
        """A tool other than a shell: a file read or written (a read followed by a write is a copy), a background job that
        finished cleanly (its own head line, not the job's output)."""
        if name in ("read_file", "remote_read_file"):
            self.copy_events.append((self.calls, "read"))
        elif name in ("write_file", "remote_write_file"):
            self.copy_events.append((self.calls, "write"))
        elif name == "remote_job_check" and _JOB_DONE.match(text.split("\n", 1)[1] if "\n" in text else ""):
            self.copy_events.append((self.calls, "clean_copy"))

    def _copy_proven(self, after: int) -> bool:
        """True when the calls after number `after` show a copy that worked: a clean copy command or a finished job; a file read and
        then written; or a command that exited 0 followed by a listing of the result, with no failed or timed-out command in
        between or after (a listing of a half-made copy proves nothing)."""
        ev = [(n, k) for n, k in self.copy_events if n > after]
        if any(k == "clean_copy" for _, k in ev):
            return True
        last_bad = max((n for n, k in ev if k == "run_bad"), default=0)
        ev = [(n, k) for n, k in ev if n > last_bad]
        read_at = [n for n, k in ev if k == "read"]
        if any(k == "write" and any(r < n for r in read_at) for n, k in ev):
            return True
        ok_at = [n for n, k in ev if k == "run_ok"]
        return any(k == "listing" and any(o < n for o in ok_at) for n, k in ev)

    def _watch_source(self, own_write: bool = False) -> None:
        """Since the last packaging command: a source file changed on disk without write_file (a patch script ran, a
        command edited it) counts as a late patch just like a write_file does. The baseline moves on every look, so one
        change is counted once."""
        now = self._snapshot_now()
        if now is None:
            self._built_snap = None
            return
        before = self._built_snap
        self._built_snap = now
        if own_write or before is None:
            return
        for path, stat in now.items():
            low = path.lower()
            if low.endswith(_SOURCE_EXTS) and not low.startswith(("build/", "dist/")) and before.get(path) != stat:
                self.last_write = self.local_write = self.calls
                self.patched_after_build = True
                return

    def tests_green(self) -> bool:
        """Build 42: the project's own tests passed (a real test summary, exit code 0) AFTER the last code or test
        file was written, and nothing failed since. Read-only: it changes no verdict. Build 125: nor is a check still failing on another machine,
        and what changed on a machine passed there. A change here is proven by any later pass: people edit here, copy it over and test there."""
        if self.edit_review and self.local_write and self.edit_review.state not in ("", "passed"):
            return False
        if self._failing_elsewhere():
            return False
        for rec in reversed(self.shells):
            if rec.get("test_state") in ("zero", "unknown"):
                return False
            if rec["failed"]:
                return False
            if rec["summary"] and summary_passes(rec["summary"]) and rec["code"] in (0, None):
                return rec["call"] > max(self.local_write, self.local_test_write) and all(self._pass_there(m) for m in self.changed_there)
        return False

    def _pass_there(self, machine: str) -> int:
        """Call number of the newest passing test run on this machine, 0 when the code there changed or anything there failed after it."""
        for rec in reversed(self.shells):
            if rec["machine"] != machine:
                continue
            if rec["failed"] or rec.get("test_state") in ("zero", "unknown"):
                return 0
            if rec["summary"] and summary_passes(rec["summary"]) and rec["code"] in (0, None):
                return rec["call"] if rec["call"] > self.changed_there.get(machine, 0) else 0
        return 0

    def change_unsure(self) -> bool:
        """Something ran on a machine after the pass there and may have changed the code (a script, a build). For the words on the end card
        only: asking for a test run after every script would make each task slower."""
        return any(at > self._pass_there(m) > 0 for m, at in self.unsure_there.items())

    def edited_at(self, machine: str = "") -> int:
        """A test run on this machine proves nothing when its call number is not above this one: the newest change to code or tests there or
        here. Here the edit review judges a change to the code itself, when it is on."""
        here = max(self.local_write, self.local_test_write) if self.edit_review or self.root is None else self.local_test_write
        return max(here, self.changed_there.get(machine, 0))

    def elsewhere(self, machine: str, changed: list[str] | tuple = ()) -> bool:
        """A test run on this machine says nothing about what this run changed: that was on other machines only. `changed`: the project files
        here that are not as the run found them (a script may have changed one)."""
        if not self.changed_there or machine in self.changed_there or self.local_write or self.local_test_write:
            return False
        return not any(is_code_file(_norm_path(p)) for p in changed if p not in self.written)

    def last_shell_failed(self) -> bool:
        return self.failing_command() is not None

    def failing_command(self) -> dict | None:
        """The record of the command that keeps the work from being done: the last one the model ran, when it failed, else a check that is
        still failing on another machine."""
        own = [r for r in self.shells if not r.get("end_rerun")]  # build 88: the harness's own end-of-run rerun is not the model's command
        if own and self.edit_review and own[-1].get("test_state") and self.edit_review.state == "passed" and not own[-1].get("machine"):
            return self._failing_elsewhere()  # all recorded suites passed after the last edit
        return own[-1] if own and own[-1]["failed"] else self._failing_elsewhere()

    def _failing_elsewhere(self) -> dict | None:
        """Build 125: a pass on one machine never settles a failure on another. The newest check of each machine other than the one the last
        command ran on, when it failed. Only a check counts: a failed look around (`which node`) asks for nothing."""
        own = [r for r in self.shells if not r.get("end_rerun")]
        seen = {own[-1].get("machine", "")} if own else set()
        if self.edit_review and self.edit_review.state == "passed":
            seen.add("")  # the tests here passed after the last edit here
        for rec in reversed(own):
            if rec.get("machine", "") not in seen and _is_check(rec):
                seen.add(rec.get("machine", ""))
                if rec["failed"]:
                    return rec
        return None

    def _snapshot_now(self) -> dict | None:
        """A snapshot of the project folder, or None when there is no folder or the scan was cut short. Shared by
        every opening at the same tool-call count, since nothing can have changed between them."""
        if self.root is None:
            return None
        if self._snap is not None and self._snap[0] == self.calls:
            return self._snap[1]
        try:
            snap, complete = snapshot(self.root, GATE_SKIP_DIRS)
        except OSError:
            snap, complete = {}, False
        self._snap = (self.calls, snap if complete else None)
        return self._snap[1]

    # ---- openings ---------------------------------------------------------------------------------------
    def _open(self, text: str) -> dict:
        # The snapshot is only needed to judge a step that says to write something, so only those take one.
        return {"calls": self.calls,
                "snap": self._snapshot_now() if WRITE_WORDS.search(text) else None}

    def plan_changed(self, steps: list[str], done: list[bool], kind: str = "set") -> None:
        """The plan moved. A `done` mark opens every step that is still open from now on; a `set` keeps the
        opening of a step whose text it kept and opens the new ones now."""
        old = self.openings
        if self._run_snap is None and self.root is not None:
            self._run_snap = self._snapshot_now()  # the project as the plan found it, for "changed in this run"
        old_done = self.done
        self.steps, self.done = list(steps), list(done)
        # Steps ticked out of order: a step BEFORE the highest newly ticked one has been open since earlier, and the
        # work done meanwhile may well be its own, so it keeps its opening. Steps after it open now, as before.
        newly = [i for i, d in enumerate(done) if d and not (i < len(old_done) and old_done[i])]
        latest = max(newly) if newly and kind == "done" else -1
        new: dict[str, dict] = {}
        for i, (text, is_done) in enumerate(zip(steps, done)):
            if is_done:
                continue
            if kind == "done" and not (i < latest and text in old):
                new[text] = self._open(text)
            else:
                new[text] = old[text] if text in old else self._open(text)
        self.openings = new

    def reopen(self, texts: list[str]) -> None:
        """A review sent these steps back: they open again from now on."""
        for text in texts:
            # "fresh": a reviewer sent it back, so earlier evidence no longer counts: it needs new work.
            self.openings[text] = {**self._open(text), "fresh": True}

    # ---- decisions --------------------------------------------------------------------------------------
    def note(self, decision: str, **fields) -> None:
        """Audit row and `gate` event for one decision."""
        data = {"decision": decision, **fields}
        if self.audit is not None:
            try:
                self.audit.event("gate", **data)
            except Exception:
                pass
        if self.emit is not None:
            try:
                self.emit("gate", data)
            except Exception:
                pass

    def _why_not_done(self, n: int, text: str) -> str:
        op = self.openings.get(text)
        if op is None:
            return ""
        strict = self.tests_not_run_why(text)
        if strict:
            return strict
        if is_report_step(text):
            self.note("report_step_ok", step=n)
            return ""  # item 81: the answer itself is the work; no tool call is needed to say what was done
        why = self._why_not_done_since(op, text)
        if why and not op.get("fresh") and self._earlier_evidence(text):
            return ""  # the work was done before the step opened (steps ticked late or out of order): the evidence stands
        if why and is_read_only_step(text) and self._read_only_done_earlier(op):
            return ""  # item 80a: a counting or listing step whose command already ran and exited 0 since the step before it opened
        return why

    def _read_only_done_earlier(self, op: dict) -> bool:
        """A command that worked ran after the previous open step opened (the model counted first and ticked after)."""
        starts = [o["calls"] for o in self.openings.values() if o is not op and o["calls"] <= op["calls"]]
        since = max(starts, default=0)
        return any(r["call"] > since and not r["failed"] and r.get("head") == 0 for r in self.shells)

    def _why_not_done_since(self, op: dict, text: str) -> str:
        if self.calls <= op["calls"]:
            return "no tool call has run since this step opened, so there is no sign any work was done"
        if WRITE_WORDS.search(text) and self.away and max(self.touched_there.values(), default=0) <= op["calls"]:
            return f"this step is about writing or changing something, but no file on {self.away} has changed since it opened"
        if WRITE_WORDS.search(text) and op["snap"] is not None and self.away_write <= op["calls"]:
            now = self._snapshot_now()
            if now is not None and not any(diff_snapshots(op["snap"], now).values()):
                return "this step is about writing or changing something, but no project file has changed since it opened"
        if is_copy_step(text) and not self._copy_proven(op["calls"]):
            return ("this step is about copying or backing something up, but no copy that finished cleanly has been seen since it "
                    "opened (a copy command that ended with exit code 0, a background job that finished with exit code 0, or a "
                    "command that worked followed by a listing of the result); a copy that timed out or failed does not count")
        if TEST_WORDS.search(text):
            recs = [r for r in self.shells if r["call"] > op["calls"]]
            relevant = [r for r in recs if r["summary"] or names_command(r["command"], text)]
            if any(r["failed"] for r in _newest_each(relevant)):
                return "the last test run since this step opened failed"
            if not any(proves(r, text) for r in recs):
                return "this step is about testing or checking, but no passing test run has been seen since it opened"
        return ""

    def _earlier_evidence(self, text: str) -> bool:
        """True when what the step asks for already shows in this run's own record, whenever it happened: a file it
        names was written (or appeared) in this run, or a checking step has a passing run and nothing failed after it.
        A step that names no file and does not check anything gets nothing from this: it needs fresh work."""
        if TEST_WORDS.search(text) and self.shells:
            relevant = [r for r in self.shells if r["summary"] or names_command(r["command"], text) or validating_run(r)]
            if relevant and not any(r["failed"] for r in _newest_each(relevant)) and any(
                    proves(r, text) for r in self.shells):
                return True
        if TEST_WORDS.search(text) and _GUI_STEP.search(text):
            return False  # a built exe appearing proves nothing about a launch/check step: it needs a real check run
        if WRITE_WORDS.search(text) or TEST_WORDS.search(text):
            named ={_norm_path(a or b) for a, b in _PATH_IN_STEP.findall(text)}
            named.discard("")
            if named:
                changed = self._changed_in_run()
                if any(p in self.written or p in changed or any(c.endswith("/" + p) for c in changed | self.written)
                       for p in named):
                    return True
                if self.away and any(self._wrote_by_command(r, named) for r in self.shells):
                    return True
        return False

    @staticmethod
    def _wrote_by_command(rec: dict, named: set[str]) -> bool:
        """This command on a machine worked, clearly wrote a file, and has one of these names in it."""
        from .farchange import effect
        if not rec["machine"] or rec["failed"] or not any(n in rec["command"].lower() for n in named):
            return False
        did = effect(rec["command"], bool(rec["summary"]))
        return bool(did.code or did.wrote and not did.unsure)

    def _changed_in_run(self) -> set[str]:
        """Project files added or modified since the first plan was set (lowercase), from the folder itself, so a file a
        command made (a built exe, a generated report) counts too."""
        if self._run_snap is None:
            return set()
        now = self._snapshot_now()
        if now is None:
            return set()
        d = diff_snapshots(self._run_snap, now)
        return {_norm_path(p) for p in (*d["added"], *d["modified"])}

    # ---- numeric targets of the task (build 87) ---------------------------------------------------------
    def set_task(self, task: str) -> None:
        """The task text of this run. Call it after start_run (which forgets it)."""
        self.task = str(task or "")

    def last_score(self) -> float | None:
        """The pass rate the newest shell output that shows one printed (a percent), or None. Shell records only."""
        for rec in reversed(self.shells):
            got = score_of(rec.get("text", ""))
            if got is not None:
                return got
        return None

    def _percent_seen(self, task: str) -> tuple[float, str] | None:
        """(score, script name) of the newest scored shell record, preferring a record whose command runs a script the task names."""
        scored = [(r, score_of(r.get("text", ""))) for r in self.shells]
        scored = [(r, v) for r, v in scored if v is not None]
        if not scored:
            return None
        named = {m.group(0).lower() for m in _SCRIPT_NAME.finditer(task)}
        pick = [(r, v) for r, v in scored if _script_of(r.get("command", "")) in named] or scored
        rec, value = pick[-1]
        return value, _script_of(rec.get("command", "")) or "the check"

    def _size_seen(self, unit: str) -> int | None:
        """The largest size written next to `unit` in a speed or benchmark style shell record (its command or output)."""
        found = [size_of(r.get("command", "") + "\n" + r.get("text", ""), unit) for r in self.shells
                 if _SPEED_RUN.search(r.get("command", "")) or _SPEED_OUTPUT.search(r.get("text", ""))]
        found = [v for v in found if v]
        return max(found) if found else None

    def _target_check(self, task: str) -> tuple[str, str, float | None, Target, str] | None:
        """(kind, message, observed, target, script) for the first stated target the shell records show unmet, else None."""
        targets = numeric_targets(task)
        for t in (x for x in targets if x.kind == "percent"):
            seen = self._percent_seen(task)
            if seen is not None and target_short(t, seen[0]):
                value, script = seen
                shown = f"{value:.2f}".rstrip("0").rstrip(".")
                if float(f"{value:.2f}") >= t.value:
                    shown = f"{value:.4f}".rstrip("0").rstrip(".")
                return ("target_short", f"Target not met: {script} shows {shown}%; the task asks {t.text}. "
                        "Keep fixing the mismatches and run it again.", value, t, script)
        for t in (x for x in targets if x.kind == "size"):
            seen_size = self._size_seen(t.unit)
            want = f"{int(t.value):,} {t.unit}"
            if seen_size is None:  # no run seen at all: one send-back line per run (size_unseen_line), never a refusal or a hold
                return ("size_unseen", f"The task asks for a run with {want}; no run at that size has been seen. "
                        "Run it at the full size.", None, t, "")
            if target_short(t, seen_size):
                return ("size_short", f"The task asks for a run with {want}; the largest run seen used {seen_size:,} {t.unit}. "
                        "Run it at the full size.", float(seen_size), t, "")
        return None

    def target_problem(self, task: str | None = None) -> tuple[str, str, float | None] | None:
        """(kind, plain message, observed) when a stated numeric target of the task is unmet by what the shell records show,
        else None. kind is "target_short" (a pass rate) or "size_short" (a run smaller than the task asks). Observed values come
        only from shell records, never from the model's own words. No score seen yet means no problem for a pass rate."""
        got = self._target_check(self.task if task is None else task)
        return None if got is None or got[0] == "size_unseen" else got[:3]

    def size_unseen_line(self, task: str | None = None) -> str:
        """The one line to send back when the task states a size and no run at all has been seen (else ""). It never refuses a plan
        tick and never ends a run: the caller says it once per run."""
        got = self._target_check(self.task if task is None else task)
        return got[1] if got is not None and got[0] == "size_unseen" else ""

    def _target_why(self, n: int, text: str) -> str:
        """Why step `n` may not be ticked while a stated target is unmet: only a step that names the target, or the last open step."""
        got = self._target_check(self.task)
        if got is None:
            return ""
        kind, message, _, target, script = got
        if kind == "size_unseen":
            return ""
        low = str(text or "").lower()
        last_open = all(d for i, d in enumerate(self.done, 1) if i != n)
        if kind == "target_short":
            names = (f"{target.value:g}%" in low or f"{target.value:g} %" in low or f">={target.value:g}" in low or bool(re.search(rf"(?<![\d.]){int(target.value)}(?![\d])", low)) or bool(script and script in low))
        else:
            digits = f"{int(target.value):,}"
            names = bool(digits in low or digits.replace(",", "") in low or target.unit in low
                         or re.search(r"\b(?:speed|benchmark\w*|performance|stress|scale)\b", low))
        return message.rstrip(".") if (names or last_open) else ""

    def _earlier_open_why(self, n: int, text: str, also_done=()) -> str:
        """Build 88: a report step (or the last step) is not ticked while earlier plan steps are open. The refusal asks
        which of them are really done, so the model can tick them (even in the same call) or do them."""
        if len(self.steps) < 2 or n != len(self.steps) and not is_report_step(text):
            return ""
        skip = set(also_done or ())
        open_before = [i for i in range(1, min(n, len(self.steps) + 1)) if i <= len(self.done) and not self.done[i - 1] and i not in skip]
        if not open_before:
            return ""
        nums = ", ".join(str(i) for i in open_before)
        listed = "; ".join(f"{i}. {self.steps[i - 1][:60]}" for i in open_before[:3])
        more = f" and {len(open_before) - 3} more" if len(open_before) > 3 else ""
        return (f"steps {nums} before it are still open ({listed}{more}). A report or last step is ticked only after the work before it. "
                f"Which of them are really done? Mark those first (plan done steps \"{nums.replace(' ', '')}\" in one call is fine) or finish them")

    def check_done(self, n: int, text: str, also_done=()) -> str | None:
        """None when step `n` (1-based, with this text) may be marked done, else the refusal line. `also_done`: steps ticked in the
        same call that already passed their own check."""
        why = self._earlier_open_why(n, text, also_done) or self._target_why(n, text) or self._why_not_done(n, text)
        if not why:
            self.note("done_ok", step=n)
            return None
        self.note("done_refused", step=n, reason=why)
        return f"error: step {n} cannot be marked done yet: {why}. Do the work, then mark it."

    def check_plan_set(self, old_steps: list[str], old_done: list[bool], new_steps: list[str],
                       retire: frozenset | set | None = None, why: str = "") -> str | None:
        """None when a new plan keeps the unfinished work, else the refusal line (build 48).

        A step that is open in the old plan is kept when the new plan has it word for word (numbers, bullets, case
        and punctuation ignored), when the model retires it on purpose (`retire` = old step numbers, with a `why`),
        or when the new plan has at least as many NEW steps as steps that went missing (reworded or split), or when
        the new steps together still cover most of the words of each missing step (merged). Only silently losing
        unfinished work is refused."""
        old_keys = [plan_key(s) for s in old_steps]
        new_keys = [plan_key(s) for s in new_steps]
        have = set(new_keys)
        missing = [i for i, (k, d) in enumerate(zip(old_keys, old_done), 1) if not d and k not in have]
        retire = set(retire or ())
        if retire:
            self.note("plan_retired", steps=sorted(retire), why=(why or "")[:200])
        missing = [i for i in missing if i not in retire]
        if not missing:
            return None
        fresh = [k for k in new_keys if k not in set(old_keys)]
        if len(fresh) >= len(missing):
            return None  # reworded or split: the count of open work items did not shrink
        pool = set(" ".join(fresh).split())
        if fresh and all(_covered(old_keys[i - 1], pool) for i in missing):
            return None  # merged
        nums = ", ".join(str(i) for i in missing)
        self.note("plan_set_refused", reason=f"drops open steps {nums}")
        listed = "; ".join(f"{i}. {old_steps[i - 1][:80]}" for i in missing)
        return (f"error: the new plan drops open steps {nums} ({listed}). That is not a stall: nothing was lost yet. "
                "Call plan set again with every finished step as it was and one line for each unfinished step "
                "(you may reword, split or merge them, but keep the same work), or, if a step is truly not needed "
                f"any more, add drop: \"{nums}\" and why: one sentence saying why.")

    def final_problem(self) -> tuple[str, str] | None:
        """(kind, corrective message) when a final answer should be held, else None."""
        open_steps = [f"{i}. {s}" for i, (s, d) in enumerate(zip(self.steps, self.done), 1) if not d and not is_report_step(s)]
        if open_steps:
            return "open_steps", GATE_OPEN_STEPS.format(steps="\n".join(open_steps))
        broken = [(k, t) for k, (ok, t) in self.page_checks.items() if not ok]
        if broken:
            return "page_check", GATE_PAGE_CHECK.format(pages=", ".join(k for k, _ in broken)[:200], detail="\n".join(t for _, t in broken)[:900])
        failing = self.failing_command()
        if failing is not None:
            machine = failing.get("machine", "")
            words = GATE_FAILED_SHELL.format(command=failing["command"][:300] + on_machine(machine))
            if failing is not [r for r in self.shells if not r.get("end_rerun")][-1]:
                words = words.replace("the last command you ran failed", f"the last check you ran on {machine or 'this computer'} failed", 1)
            return "failed_shell", words
        if self.patched_after_build and self.last_proof < max(self.local_write, self.last_build):
            return "stale_build", GATE_STALE_BUILD.format(build=self.build_command or "the build")
        return None
