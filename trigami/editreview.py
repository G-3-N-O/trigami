"""One bounded verification and repair cycle per run, independent of the model and its plan."""
from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

from . import review, testguard
from .gate import is_test_command, summary_passes, test_counts

# Only replay a direct test invocation, never arbitrary commands containing a test name.
_PATH = r"(?:[\w.-]+/)*[\w.-]+"
_DIRECT = re.compile(
    rf"(?:(?:(?:python3?|py) -m )?(?:pytest|unittest(?: discover)?)(?: (?:-q|-v|{_PATH}(?:::\w+)*))*"
    rf"|(?:node|python3?|py) {_PATH}\.(?:[cm]?js|py)|node --test"
    r"|(?:npm|yarn|pnpm)(?: run)? test|(?:cargo|dotnet) test|go test \./\.\.\.)")


def replayable(command):
    return (len(command) <= 240 and _DIRECT.fullmatch(command) is not None
            and not any(".." in arg.split("/") or (arg.startswith("-") and arg not in ("-q", "-v", "-m", "--test"))
                        for arg in command.split()))


_RATIO = re.compile(r"(?im)^[ \t]*(?:[\w.-]+[ \t]+)?(\d{1,7})/(\d{1,7})[ \t]+passed(?:[.! \t]|$)")
_ZERO = re.compile(r"(?im)^\s*(?:=+\s*)?(?:no tests (?:ran|found)|collected 0 items|0 tests\b|Ran 0 tests?\b|0 passed\b)")
_TAP = re.compile(r"(?m)^[ \t]*(?:#|ℹ)[ \t]+(tests|pass|fail)[ \t]+(\d{1,7})\s*$")
_UNAVAILABLE = re.compile(r"(?im)^(?:error: (?:blocked by|cannot find module .*[/\\]test\.[cm]?js)"
                          r"|.*(?:is not recognized as the name of a cmdlet|no module named pytest|permission denied)"
                          r"|public runner failed or timed out|command timed out)")
_SCRIPT = re.compile(r"(?:^|/)(?:test|tests|check|verify|validate|smoke)\.(?:[cm]?js|py)$", re.I)
MAX_FILES = 12
MAX_BYTES = 96_000
MAX_CHECKS = 4


def classify(rec, text):
    """Augment a test record before outcomes sees it. Tool transport success is not a verdict."""
    command = rec["command"]
    if re.match(r"(?i)^\s*(?:echo|cat|type|more|get-content|write-output|dir|ls)\s", command):
        return
    if rec["tool"] != "shell" or not (is_test_command(command) or command == "node --test"):
        return
    summary = rec["summary"]
    pairs = [(int(x), int(y)) for x, y in _RATIO.findall(text)]
    tap = {key: int(n) for key, n in _TAP.findall(text)}
    if pairs and all(x <= y for x, y in pairs):
        passed, total = map(sum, zip(*pairs))
        failed = total - passed
        summary = (f"{failed} failed, " if failed else "") + f"{passed} passed"
    elif {"tests", "pass", "fail"} <= tap.keys() and tap["tests"] == tap["pass"] + tap["fail"]:
        summary = (f"{tap['fail']} failed, " if tap["fail"] else "") + f"{tap['pass']} passed"
    zero = bool(_ZERO.search(text) or any(y == 0 for _, y in pairs) or tap.get("tests") == 0)
    bad = rec["failed"] or (summary and not summary_passes(summary))
    error = re.search(r"(?im)^[ \t]*(?:FAIL(?:ED)?(?:\s|:|$)|(?:Assertion|Syntax|Reference|Name|Type)Error\b"
                      r"|Code failed to load\b|[1-9]\d* failed\b|not ok \d+\b)[^\r\n]{0,128}", text)
    if error:
        bad = True
    if _UNAVAILABLE.search(text) and not error:
        state = "unknown"
    elif zero and not test_counts(summary)[0]:
        state = "zero"
    elif bad:
        state = "failed"
    elif summary and summary_passes(summary) and rec["code"] in (None, 0):
        state = "passed"
    else:
        state = "unknown"
    rec.update(summary=summary, failed=state == "failed", test_state=state)
    if state == "unknown" and _UNAVAILABLE.search(text):
        rec["unavailable"] = True
    if error:
        rec["diagnostic"] = error[0].strip()


class EditReview:
    def __init__(self, executor):
        self.executor = executor
        self.files = {}
        self.latest = {}
        self.passed_counts = {}
        self.used = set()
        self.checks = self.diagnostics = self.regressions = self.attempts = self.edits = 0
        self.pending = self.consumed = self.partial = False
        self.started = None
        self.elapsed = self.repair_time = 0.0
        self.state = self.detail = self.evidence = ""
        self.cache = {}
        self.blocked = False

    def metrics(self):
        return dict(checks=self.checks, diagnostics=self.diagnostics, attempts=self.attempts,
                    repairs=self.edits, regressions=self.regressions,
                    ms=round(self.elapsed * 1000), repair_ms=round(self.repair_time * 1000),
                    recovered=int(bool(self.edits and self.state == "passed")))

    def _source(self, root, rel):
        if not root or review.secret_file(rel) or not review._plain_inside(root, rel):
            return None
        if self.executor.policy.check("read_file", {"path": rel}).verdict != "allow":
            return None
        path = root / rel
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) <= MAX_BYTES:
            return hashlib.sha256(data).digest(), data.decode("utf-8-sig")
        return None

    def written(self, root, path):
        try:
            rel = Path(path)
            if rel.is_absolute():
                rel = rel.relative_to(root)
            name = rel.as_posix()
            if ".." in rel.parts or testguard.is_test_path(name) or _SCRIPT.search(name):
                return
            if name not in self.files and len(self.files) >= MAX_FILES:
                self.partial = True
                return
            source = self._source(root, name)
            if source:
                self.files[name] = source[0]
                if self.pending:
                    self.edits += 1
            else:
                self.partial = True
        except Exception:
            self.partial = True

    def allow_edit(self, root, tool, args):
        if self.consumed:
            return False
        self.consumed = True
        try:
            if tool != "edit_file" or args.get("replace_all") or not 0 < len(args["old_text"]) <= 4000 or len(args["new_text"]) > 4000:
                return False
            rel = Path(args["path"])
            if rel.is_absolute():
                rel = rel.relative_to(root)
            name = rel.as_posix()
            if name not in self.files:
                return False
            source = self._source(root, name)
            return bool(source and source[0] == self.files[name] and source[1].count(args["old_text"]) == 1)
        except Exception:
            return False

    def observe(self, rec):
        state = rec.get("test_state")
        if not state:
            return
        if rec.get("unavailable"):
            self.blocked = True
        cmd = rec["command"]
        if cmd not in self.latest and len(self.latest) >= MAX_CHECKS:
            self.partial = True
            return
        total = test_counts(rec["summary"])[1]
        if state == "passed":
            if total and total < self.passed_counts.get(cmd, 0):
                rec["test_state"] = "unknown"
        if state in ("failed", "zero") and self.latest.get(cmd, {}).get("test_state") == "passed":
            self.regressions += 1
        if total:
            self.passed_counts[cmd] = max(total, self.passed_counts.get(cmd, 0))
        self.latest[cmd] = rec

    def _scan(self, root):
        for rel, expected in self.files.items():
            source = self._source(root, rel)
            if not source or source[0] != expected:
                return "unknown", "Edited file changed outside the recorded write. Review it before retrying."
            key = (Path(rel).suffix, expected)
            if key not in self.cache:
                self.diagnostics += 1
                self.cache[key] = review.diagnostic(rel, source[1])
            kind, note = self.cache[key]
            if kind:
                return kind, f"{rel[:100]} — {note}"
        return "", ""

    def check(self, gate, run_shell):
        start = time.perf_counter()
        try:
            self._check(gate, run_shell)
        except Exception:
            self.state, self.detail = "unknown", "Final diagnostics could not be completed."
        finally:
            self.elapsed += time.perf_counter() - start

    def _requested_test(self, gate):
        # Without a prior invocation, only use an explicit, simple owner request
        # for an existing local test. Never infer a command from repository prose.
        task = gate.task.strip()
        if not gate.root or re.search(r"(?i)\b(?:not|never|only|skip|avoid|without|unless|don't|no)\b", task):
            return ""
        match = re.search(r"(?i)\brun +[^\w\s]?(node test\.js|python -m pytest(?: -q)?)(?=[^\w\s-]?(?:[.!]|$))", task)
        if not match:
            return ""
        cmd = match[1]
        if cmd == "node test.js" and review._plain_inside(gate.root, "test.js") and (gate.root / "test.js").is_file():
            return cmd
        if cmd.startswith("python") and any(p.endswith(".py") for p in gate.tests_before or {}):
            return cmd
        return ""

    def _check(self, gate, run_shell):
        wrote = max(gate.last_write, gate.last_test_write)
        self.state, self.detail = "", ""
        self.evidence = ""
        issue, note = self._scan(gate.root)
        if issue == "unknown":
            self.state, self.detail = issue, note
            return
        prior_checks = self.checks
        todo = dict(self.latest)
        if not todo and not self.blocked and not gate.blocked_tests:
            requested = self._requested_test(gate)
            if requested:
                todo[requested] = {"call": 0}
        for cmd, rec in todo.items():
            if rec["call"] > wrote:
                continue
            key = (cmd, wrote)
            if (not run_shell or self.blocked or gate.blocked_tests or key in self.used or self.checks >= MAX_CHECKS
                    or re.search(r"(?i)\b(?:do not|don't|never|cannot|must not|skip)\s+(?:re-?run|run|execute|use the shell)\b", gate.task)
                    or not replayable(cmd)):
                continue
            self.used.add(key)
            self.checks += 1
            gate._rerunning = True
            gate.end_reran[" ".join(cmd.split())] = gate.calls
            try:
                command = gate._whole_suite_command(cmd) if gate.widen_suite else cmd
                if command != cmd and replayable(command):
                    del self.latest[cmd]
                    if self.latest.get(command, {}).get("call", 0) > wrote:
                        self.checks -= 1
                        continue
                    cmd = command
                res = run_shell(cmd)
                if getattr(res, "status", "") != "ok":
                    self.blocked = True
            finally:
                gate._rerunning = False
        if self.checks != prior_checks:
            issue, note = self._scan(gate.root)
        evidence = []
        for cmd, rec in self.latest.items():
            state = rec["test_state"] if rec["call"] > wrote else "stale"
            title = cmd[:100] if replayable(cmd) else "project test command"
            shown = rec["summary"][:80] if state == "passed" else state
            evidence.append(f"{title} ({shown})")
            if state == "failed":
                summary = rec["summary"] if not summary_passes(rec["summary"]) else ""
                reason = summary or rec.get("diagnostic") or "test command failed, see tool output"
                self.state, self.detail = "failed", f"{title} — {reason}"
            elif state != "passed" and not self.state:
                self.state = "unknown"
                self.detail = "No tests ran." if state == "zero" else "No confirmed passing result after the last edit."
        self.evidence = ", ".join(evidence)
        if self.diagnostics and not self.evidence:
            self.evidence = "local source diagnostics only"
        if issue == "unknown" or ((self.blocked or gate.blocked_tests) and self.state != "failed"):
            self.state, self.detail = "unknown", note if issue == "unknown" else "Test command blocked or unavailable."
        elif issue and self.state != "failed":
            self.state, self.detail = issue, note
        elif not self.state:
            if self.partial or not self.latest:
                self.state, self.detail = "unknown", "Review incomplete." if self.partial else "No project test result for these edits."
            else:
                self.state = "passed"

    def message(self):
        if self.state == "passed" and not self.attempts:
            return ""
        title = {"passed": "Repair rechecked", "failed": "Final check failed",
                 "risk": "Unverified edge case", "unknown": "Not verified"}.get(self.state, "")
        if not title:
            return ""
        return " ".join(x for x in (title + ".", self.detail, "Checks — " + self.evidence if self.evidence else "") if x)
