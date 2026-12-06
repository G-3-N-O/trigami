"""WP3 (cleanup program): "did the run make progress" has four DIFFERENT meanings, each owned by trigami/growth.py now.
This file freezes the OLD code (copied from the commit before the move) and compares it with the live code over tables of cases:

1. wrote-new-content / first passing check   (was Agent._real_progress; hashes of the write call; drives the step-count stall rule)
2. bytes on disk                             (growth.EvidenceJudge.wrote_new_content; SHA-256 history; drives step raises)
3. workspace map between resumes             (was Runner._content_map and _moved_since_last_resume; drives auto-resume strikes)
4. plan tick                                 (track.Plan; stays in track.py, only the clock rule lives there: no evidence question)

The old copies never change. A difference here means a behavior change."""
import fnmatch
import hashlib
import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trigami import growth, runfiles  # noqa: E402
from trigami.agent import CHECK_COMMAND, Agent  # noqa: E402
from trigami.evidence import find_test_summary, shell_exit_code, summary_passes  # noqa: E402
from trigami.ui.runner import Runner  # noqa: E402


# ======================================================================================================================
# 1. OLD Agent._real_progress, frozen
# ======================================================================================================================
def old_real_progress(self, tool, args, status, text):
    if status != "ok" or (text or "").startswith("error") or not isinstance(args, dict):
        return False
    if tool == "edit_file":
        path = str(args.get("path", "")).lower()
        self.__dict__.setdefault("_last_write", {}).pop(path, None)
        self._written.add((path, hash((str(args.get("old_text", "")), str(args.get("new_text", "")))), "edit"))
        return True
    if tool == "write_file":
        path = str(args.get("path", "")).lower()
        digest = hash(str(args.get("content", "")))
        key = (path, digest, args.get("append") is True)
        last = self.__dict__.setdefault("_last_write", {})
        if args.get("append") is not True:
            if last.get(path) == digest:
                return False
            last[path] = digest
        else:
            last.pop(path, None)
            if key in self._written:
                return False
        self._written.add(key)
        return True
    if tool in ("shell", "remote_run"):
        command = str(args.get("command", "")).strip()
        summary = find_test_summary(text or "")
        passed = summary_passes(summary) if summary else (shell_exit_code(text or "") == 0 and bool(CHECK_COMMAND.search(command)))
        if passed and command not in self._passed_cmds:
            self._passed_cmds.add(command)
            return True
    return False


def W(path, content, **kw):
    return ("write_file", {"path": path, "content": content, **kw}, "ok", "wrote")


def E(path, old, new):
    return ("edit_file", {"path": path, "old_text": old, "new_text": new}, "ok", "edited")


def S(cmd, text, tool="shell"):
    return (tool, {"command": cmd}, "ok", text)


PASS5 = "exit code 0\n5 passed in 0.1s"
FAIL2 = "exit code 1\n2 failed, 3 passed in 0.2s"
UT_OK = "exit code 0\nRan 4 tests in 0.01s\n\nOK"
EXIT0 = "exit code 0\nfine"
EXIT1 = "exit code 1\nbad"

AGENT_SEQUENCES = {
    "same bytes twice": [W("a.py", "x"), W("a.py", "x")],
    "A B A is a change": [W("a.py", "A"), W("a.py", "B"), W("a.py", "A"), W("a.py", "A")],
    "path case": [W("A.PY", "x"), W("a.py", "x")],
    "append twice same": [W("a.py", "p1", append=True), W("a.py", "p1", append=True), W("a.py", "p2", append=True)],
    "append then full same as before": [W("a.py", "x"), W("a.py", "y", append=True), W("a.py", "x")],
    "full then append then full same as append": [W("a.py", "x"), W("a.py", "y", append=True), W("a.py", "y")],
    "append false is not append": [W("a.py", "x", append=False), W("a.py", "x", append=False)],
    "append truthy string is not append": [W("a.py", "x", append="true"), W("a.py", "x", append="true")],
    "edit always counts": [E("a.py", "o", "n"), E("a.py", "o", "n")],
    "edit resets last write": [W("a.py", "x"), E("a.py", "x", "z"), W("a.py", "x")],
    "other files independent": [W("a.py", "x"), W("b.py", "x"), W("a.py", "x"), W("b.py", "x")],
    "not ok": [("write_file", {"path": "a.py", "content": "x"}, "error", "boom"), W("a.py", "x")],
    "error text": [("write_file", {"path": "a.py", "content": "x"}, "ok", "error: denied"), W("a.py", "x")],
    "args not a dict": [("write_file", "oops", "ok", "x"), ("shell", None, "ok", PASS5)],
    "missing content": [("write_file", {"path": "a.py"}, "ok", "x"), ("write_file", {"path": "a.py"}, "ok", "x")],
    "test summary passes once": [S("pytest", PASS5), S("pytest", PASS5), S("pytest -q", PASS5)],
    "test summary fails": [S("pytest", FAIL2), S("pytest", PASS5)],
    "unittest ok": [S("python -m unittest", UT_OK), S("python -m unittest", UT_OK)],
    "check word exit 0": [S("make build", EXIT0), S("make build", EXIT0), S("  make build  ", EXIT0)],
    "non-check exit 0": [S("ls", EXIT0), S("echo hi", EXIT0)],
    "check word exit 1": [S("make build", EXIT1)],
    "no exit line": [S("make build", "just text"), S("pytest", "5 passed in 0.1s")],
    "checkout is not a check": [S("git checkout main", EXIT0)],
    "remote run": [S("pytest", PASS5, tool="remote_run"), S("pytest", PASS5)],
    "other tool": [("read_file", {"path": "a.py"}, "ok", "text"), ("web_search", {"query": "q"}, "ok", PASS5)],
    "mixed run": [W("a.py", "1"), S("pytest", FAIL2), E("a.py", "1", "2"), S("pytest", PASS5), W("a.py", "2"), S("pytest", PASS5)],
}


def fresh_agent():
    a = Agent.__new__(Agent)
    a._written, a._passed_cmds = set(), set()
    a._last_write = {}
    return a


class WroteNewContent(unittest.TestCase):
    def test_old_and_new_agree_over_every_sequence(self):
        for name, calls in AGENT_SEQUENCES.items():
            with self.subTest(name):
                old, new = fresh_agent(), fresh_agent()
                for i, (tool, args, status, text) in enumerate(calls):
                    self.assertEqual(old_real_progress(old, tool, args, status, text), new._real_progress(tool, args, status, text), f"call {i}")
                self.assertEqual(old._written, new._written)
                self.assertEqual(old._passed_cmds, new._passed_cmds)
                self.assertEqual(old._last_write, new._last_write)

    def test_the_public_growth_function_agrees_too(self):
        for name, calls in AGENT_SEQUENCES.items():
            with self.subTest(name):
                old = fresh_agent()
                written, last, passed = set(), {}, set()
                for i, (tool, args, status, text) in enumerate(calls):
                    self.assertEqual(old_real_progress(old, tool, args, status, text),
                                     growth.run_made_progress(written, last, passed, tool, args, status, text), f"call {i}")
                self.assertEqual(old._written, written)
                self.assertEqual(old._passed_cmds, passed)
                self.assertEqual(old._last_write, last)

    def test_the_agent_exposes_its_progress_state_read_only(self):
        a = fresh_agent()
        a._real_progress(*W("Dir\\B.py", "x")[:1], W("Dir\\B.py", "x")[1], "ok", "w")
        a._real_progress("shell", {"command": "pytest"}, "ok", PASS5)
        self.assertEqual(a.passed_commands, frozenset({"pytest"}))
        self.assertEqual(a.written_paths, ["dir\\b.py"])
        self.assertIsInstance(a.passed_commands, frozenset)


# ======================================================================================================================
# 2. bytes on disk: EvidenceJudge.wrote_new_content, frozen
# ======================================================================================================================
def old_file_changed(self, rel, h):
    if not h:
        return
    hist = self._hist.setdefault(rel, [])
    if hist and hist[-1] == h:
        return
    if h in hist:
        self._repeat = (self._step, f"{rel} was written back to an earlier version")
    else:
        self._files += 1
        self._file_count += 1
        self._file_sig = (self._step, f"{self._file_count} file change{'s' if self._file_count != 1 else ''} on disk")
    hist.append(h)


class BytesOnDisk(unittest.TestCase):
    def run_sequence(self, steps):
        """steps: list of (relpath, content or None for deleted). Drives a real judge (write results) and a frozen-old twin."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            judge = growth.EvidenceJudge(root)
            twin = growth.EvidenceJudge(root)
            for i, (rel, content) in enumerate(steps, 1):
                p = root / rel
                if content is None:
                    p.unlink(missing_ok=True)
                else:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(content.encode())
                ctx = SimpleNamespace(step=i, status="ok", args={"path": rel}, text="wrote", name="write_file")
                judge.after_tool_call(ctx)
                twin._step = i
                r = twin._rel(rel)
                if r:
                    old_file_changed(twin, r, twin._hash(r))
                self.assertEqual((judge._files, judge._file_count, judge._file_sig, judge._repeat, judge._hist),
                                 (twin._files, twin._file_count, twin._file_sig, twin._repeat, twin._hist), f"step {i}")
            return judge

    def test_cases(self):
        cases = {
            "new content": [("a.py", "1"), ("a.py", "2")],
            "same bytes again": [("a.py", "1"), ("a.py", "1")],
            "back to an earlier version": [("a.py", "1"), ("a.py", "2"), ("a.py", "1")],
            "two files": [("a.py", "1"), ("b.py", "1"), ("a.py", "1")],
            "deleted file": [("a.py", "1"), ("a.py", None), ("a.py", "1")],
            "noise path": [("__pycache__/x.pyc", "1"), (".trigami/x", "2")],
            "nested": [("d/e/a.py", "1"), ("d/e/a.py", "2")],
        }
        for name, steps in cases.items():
            with self.subTest(name):
                self.run_sequence(steps)

    def test_the_public_name_matches_the_hook_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("1")
            j = growth.EvidenceJudge(root)
            j.wrote_new_content("a.py", j._hash("a.py"))
            (root / "a.py").write_text("2")
            j.wrote_new_content("a.py", j._hash("a.py"))
            self.assertEqual(j._file_count, 2)  # 1 and 2 are both new in this run
            (root / "a.py").write_text("1")
            j.wrote_new_content("a.py", j._hash("a.py"))
            self.assertEqual(j._file_count, 2)
            self.assertIn("written back", j._repeat[1])


# ======================================================================================================================
# 3. workspace map between resumes: Runner._content_map and _moved_since_last_resume, frozen
# ======================================================================================================================
class OldResume:
    PROGRESS_FILES_MAX = 200
    PROGRESS_FILE_BYTES = 8 * 1024 * 1024
    _NOT_PROGRESS = ("*.log", "*.db", "*.db-*", "*.sqlite*", "*.lock", "*.pyc")

    def __init__(self):
        self._task_files = []
        self._task_passed = frozenset()
        self._new_passes = False

    @staticmethod
    def _file_digest(path, cap):
        h = hashlib.blake2b(digest_size=16)
        with open(path, "rb") as fh:
            h.update(fh.read(cap))
        return h.hexdigest()

    def _content_map(self, ws, old):
        root = Path(ws)
        try:
            real_root = root.resolve()
        except OSError:
            return {}
        out = {}
        for name in list(self._task_files):
            if len(out) >= self.PROGRESS_FILES_MAX:
                break
            rel = runfiles._relative(root, name)
            if not rel or rel in out:
                continue
            parts = rel.split("/")
            if ".trigami" in parts or ".scratch" in parts or "__pycache__" in parts or any(fnmatch.fnmatch(parts[-1].lower(), g) for g in self._NOT_PROGRESS):
                continue
            path = root / rel
            try:
                st = path.lstat()
                if not stat.S_ISREG(st.st_mode):
                    continue
                path.resolve().relative_to(real_root)
                prev = old.get(rel)
                if prev and prev[0] == st.st_size and prev[1] == st.st_mtime_ns:
                    out[rel] = prev
                else:
                    out[rel] = (st.st_size, st.st_mtime_ns, self._file_digest(path, self.PROGRESS_FILE_BYTES))
            except (OSError, ValueError):
                continue
        return out

    def moved(self, app, chat_id):
        passes, self._new_passes = bool(self._new_passes), False
        try:
            ws = getattr(app, "workspace", None)
            if ws is None:
                return passes
            store = self.__dict__.setdefault("_resume_files", {})
            old = store.get(chat_id)
            now = self._content_map(ws, old or {})
            store[chat_id] = now
            if old is None:
                return passes
            moved = any(k not in old or v[2] != old[k][2] for k, v in now.items())
            return passes or moved
        except Exception:
            return passes

    def collect(self, names, passed):
        new = set(passed) - set(self._task_passed)
        self._new_passes = bool(new)
        self._task_passed = frozenset(set(self._task_passed) | new)
        for f in names:
            f = str(f).replace("\\", "/")
            if f not in self._task_files:
                self._task_files = list(self._task_files) + [f]


def new_runner():
    r = Runner.__new__(Runner)
    r._task_files = []
    return r


def fake_agent(names, passed=()):
    """Carries the progress state under the old private names and the new public ones, so the same case runs before and after."""
    names, passed = list(names), set(passed)
    return SimpleNamespace(_changed_files=lambda: list(names), _written=set(), _passed_cmds=set(passed),
                           task_files=lambda: list(names), passed_commands=frozenset(passed), written_paths=[])


class WorkspaceMoved(unittest.TestCase):
    """Each case: list of rounds. A round is {"write": {rel: content or None (delete)}, "report": [names], "passed": [cmds]}."""

    def play(self, rounds, outside=None):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            if outside:
                (Path(tmp) / "outside.txt").write_text("o")
            new, old = new_runner(), OldResume()
            app = SimpleNamespace(workspace=ws)
            for i, rd in enumerate(rounds):
                for rel, content in rd.get("write", {}).items():
                    p = ws / rel
                    if content is None:
                        p.unlink(missing_ok=True)
                    else:
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_text(content)
                        # same size and mtime must not hide a content change: bump mtime explicitly when asked
                        if rd.get("same_mtime"):
                            os.utime(p, ns=(rd["same_mtime"], rd["same_mtime"]))
                names = rd.get("report", [])
                passed = rd.get("passed", [])
                new._collect_changed(fake_agent(names, passed))
                old.collect(names, passed)
                got, want = new._moved_since_last_resume(app, "c1"), old.moved(app, "c1")
                self.assertEqual(got, want, f"round {i}: {rd}")
                self.assertEqual(new._resume_files, old._resume_files, f"round {i} map")
                self.assertEqual(new._task_files, old._task_files)
                self.assertEqual(new._task_passed, old._task_passed)

    def test_cases(self):
        r = lambda **kw: kw  # noqa: E731
        cases = {
            "baseline only": [r(write={"a.py": "1"}, report=["a.py"])],
            "same content": [r(write={"a.py": "1"}, report=["a.py"]), r(write={"a.py": "1"}, report=["a.py"])],
            "changed content": [r(write={"a.py": "1"}, report=["a.py"]), r(write={"a.py": "22"}, report=["a.py"])],
            "same size changed bytes": [r(write={"a.py": "1"}, report=["a.py"]), r(write={"a.py": "2"}, report=["a.py"])],
            "new file": [r(write={"a.py": "1"}, report=["a.py"]), r(write={"b.py": "1"}, report=["a.py", "b.py"])],
            "deleted file": [r(write={"a.py": "1", "b.py": "1"}, report=["a.py", "b.py"]), r(write={"b.py": None}, report=["a.py", "b.py"])],
            "passed command, no write": [r(write={"a.py": "1"}, report=["a.py"]), r(report=["a.py"], passed=["pytest"])],
            "passed command twice": [r(write={"a.py": "1"}, report=["a.py"]), r(report=["a.py"], passed=["pytest"]), r(report=["a.py"], passed=["pytest"])],
            "first call with a pass": [r(write={"a.py": "1"}, report=["a.py"], passed=["pytest"])],
            "log and db do not count": [r(write={"a.py": "1", "x.log": "1", "y.db": "1", "z.lock": "1", "q.pyc": "1"}, report=["a.py"]),
                                        r(write={"x.log": "2", "y.db": "2"}, report=["a.py", "x.log", "y.db", "z.lock", "q.pyc"])],
            "scratch and trigami do not count": [r(write={"a.py": "1"}, report=["a.py"]),
                                                 r(write={".trigami/n": "1", ".scratch/s": "1", "__pycache__/m": "1"}, report=["a.py", ".trigami/n", ".scratch/s", "__pycache__/m"])],
            "file outside the workspace": [r(write={"a.py": "1"}, report=["a.py"]), r(report=["a.py", "../outside.txt"])],
            "absolute outside": [r(write={"a.py": "1"}, report=["a.py"]), r(report=["a.py", "C:\\Windows\\win.ini", "/etc/passwd"])],
            "reported but never written": [r(write={"a.py": "1"}, report=["a.py"]), r(report=["a.py", "ghost.py"])],
            "backslash names": [r(write={"d/a.py": "1"}, report=["d\\a.py"]), r(write={"d/a.py": "33"}, report=["d\\a.py"])],
            "directory reported": [r(write={"d/a.py": "1"}, report=["d/a.py"]), r(report=["d/a.py", "d"])],
            "nothing reported": [r(), r()],
            "deleted then back": [r(write={"a.py": "1"}, report=["a.py"]), r(write={"a.py": None}, report=["a.py"]), r(write={"a.py": "1"}, report=["a.py"])],
            "pass then same files": [r(write={"a.py": "1"}, report=["a.py"], passed=["x"]), r(report=["a.py"], passed=["x"]), r(report=["a.py"], passed=["x", "y"])],
        }
        for name, rounds in cases.items():
            with self.subTest(name):
                self.play(rounds, outside=True)

    def test_the_cap_of_task_files(self):
        names = [f"f{i}.py" for i in range(205)]
        self.play([dict(write={n: "1" for n in names}, report=names), dict(write={"f204.py": "9"}, report=names), dict(write={"f3.py": "9"}, report=names)])

    def test_no_workspace_returns_only_the_pass_flag(self):
        new, old = new_runner(), OldResume()
        new._collect_changed(fake_agent(["a.py"], ["pytest"]))
        old.collect(["a.py"], ["pytest"])
        app = SimpleNamespace(workspace=None)
        self.assertEqual(new._moved_since_last_resume(app, "c"), old.moved(app, "c"))
        self.assertEqual(new._moved_since_last_resume(app, "c"), old.moved(app, "c"))

    def test_a_broken_agent_is_ignored(self):
        new = new_runner()
        new._collect_changed(None)
        new._collect_changed(SimpleNamespace())
        self.assertEqual(new._task_files, [])

    def test_public_growth_functions(self):
        old_map = {"a": (1, 1, "x"), "b": (1, 1, "y")}
        for now, want in [({"a": (1, 1, "x")}, False), ({"a": (1, 2, "z")}, True), ({"a": (1, 1, "x"), "c": (1, 1, "q")}, True), ({}, False)]:
            self.assertEqual(growth.workspace_moved(old_map, now), want)
            self.assertEqual(growth.workspace_moved(old_map, now), any(k not in old_map or v[2] != old_map[k][2] for k, v in now.items()))


# ======================================================================================================================
# 4. plan tick: stays in track.py; it must not ask evidence questions
# ======================================================================================================================
class PlanTickStaysPlan(unittest.TestCase):
    def test_track_does_not_import_growth_at_module_level(self):
        text = (ROOT / "trigami" / "track.py").read_text(encoding="utf-8")
        self.assertNotIn("from . import growth", text.split("class ", 1)[0])  # growth imports track (Hook): a cycle otherwise

    def test_a_plan_tick_is_progress_for_the_tracker_and_never_for_the_evidence_rules(self):
        from trigami.track import PlanState
        p = PlanState(lambda *a, **k: None)
        p.call({"action": "set", "steps": "one\ntwo"})
        p.progressed = False
        p.call({"action": "done", "step": 1})
        self.assertTrue(p.progressed)
        # the evidence rules see only calls and files: a plan call is no write and no check
        self.assertFalse(growth.run_made_progress(set(), {}, set(), "plan", {"action": "done", "step": 1}, "ok", "Step 1 marked done."))


if __name__ == "__main__":
    unittest.main()
