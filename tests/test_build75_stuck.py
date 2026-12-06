"""Build 75, item 156: a resume that changed a file the task wrote, or got a check passing for the first time, is not a strike.
Everything goes through the real path: _collect_changed (what the agent reports) -> _moved_since_last_resume -> the strike counter."""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trigami.agent import MAX_AUTO_RESUMES  # noqa: E402
from trigami.ui.runner import Runner  # noqa: E402

BUDGET = {"status": "budget", "final": "", "run": "r", "model": "m"}
PLAN = {"total": 8, "done": 1, "steps": ["s"] * 8}


def make(ws):
    r = Runner.__new__(Runner)
    r._cancel_requested = threading.Event()
    r._auto_resumes, r._resume_progress = {}, {}
    r._last_max_steps, r._last_stream = None, False
    r._task_files = []
    r._run_audit = None
    r.queue_view = lambda: []
    events = []
    app = SimpleNamespace(chats=SimpleNamespace(record={"id": "c1"}), workspace=Path(ws),
                          bus=SimpleNamespace(publish=lambda k, d: events.append((k, d))))
    return r, app, events


def agent_reporting(*names, passed=()):
    """What the agent says it changed (as the review snapshot reports it: project-relative names)."""
    return SimpleNamespace(task_files=lambda: list(names), passed_commands=frozenset(passed), written_paths=[])


def stop_text(events):
    return " ".join(d["data"]["message"] for k, d in events if k == "agent" and d["data"]["message"].startswith("stopped"))


class StuckRuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / "a.py").write_text("one\n", encoding="utf-8")
        self.r, self.app, self.events = make(self.ws)
        self.r.MAX_NO_PROGRESS = 2
        self.r._collect_changed(agent_reporting("a.py"))
        self.assertIsNotNone(self.r._decide_resume(self.app, dict(BUDGET), dict(PLAN)))  # decision 1: the baseline

    def tearDown(self):
        self.tmp.cleanup()

    def decide(self, *names, passed=()):
        """A run ended: the agent reports the files it changed (the whole task's list, as the real snapshot diff does), then the decision."""
        self.r._collect_changed(agent_reporting("a.py", *names, passed=passed))
        return self.r._decide_resume(self.app, dict(BUDGET), dict(PLAN))

    def strikes(self):
        return self.r._resume_progress["c1"][1]

    def test_changed_file_is_not_a_strike(self):
        (self.ws / "a.py").write_text("two, longer\n", encoding="utf-8")
        self.assertIsNotNone(self.decide())
        self.assertEqual(self.strikes(), 0)

    def test_new_file_is_not_a_strike(self):
        (self.ws / "b.py").write_text("x", encoding="utf-8")
        self.decide("b.py")
        self.assertEqual(self.strikes(), 0)

    def test_identical_rewrite_is_a_strike(self):
        p = self.ws / "a.py"
        p.write_text("one\n", encoding="utf-8")
        os.utime(p, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns + 5_000_000_000))  # new time, same bytes
        self.decide()
        self.assertEqual(self.strikes(), 1)

    def test_scratch_write_is_a_strike(self):
        (self.ws / ".trigami").mkdir()
        (self.ws / ".trigami" / "scratch.txt").write_text("x", encoding="utf-8")
        self.decide(".trigami/scratch.txt")
        self.assertEqual(self.strikes(), 1)

    def test_file_outside_the_project_is_a_strike(self):
        with tempfile.TemporaryDirectory() as other:
            (Path(other) / "z.py").write_text("x", encoding="utf-8")
            self.decide(str(Path(other) / "z.py"), "../z.py")
        self.assertEqual(self.strikes(), 1)

    def test_a_file_the_task_wrote_that_disappeared_is_a_strike(self):
        (self.ws / "a.py").unlink()
        self.decide()
        self.assertEqual(self.strikes(), 1)

    def test_a_changing_log_or_database_file_is_a_strike(self):
        names = ["run.log", "data.db", "data.sqlite3", "data.db-wal", "app.lock", "m.pyc", "__pycache__/m.cpython-312.pyc"]
        for n in names:
            (self.ws / n).parent.mkdir(exist_ok=True)
            (self.ws / n).write_text("first", encoding="utf-8")
        self.decide(*names)  # the first sight of these is the new baseline: still ignored, so a strike
        self.assertEqual(self.strikes(), 1)
        for i, n in enumerate(names):
            (self.ws / n).write_text(f"second, longer {i}", encoding="utf-8")
        self.decide(*names)
        self.assertEqual(self.strikes(), 2)

    def test_files_the_task_never_wrote_are_not_progress_and_are_not_hashed(self):
        for i in range(300):  # more than the old walk limit logic would care about; none of them is the task's
            (self.ws / f"f{i}.txt").write_text(f"x{i}", encoding="utf-8")
        hashed = []
        real = Runner._file_digest
        Runner._file_digest = staticmethod(lambda path, cap: hashed.append(Path(path).name) or real(path, cap))
        try:
            self.decide()  # a.py unchanged
            for i in range(300):
                (self.ws / f"f{i}.txt").write_text(f"changed {i}", encoding="utf-8")
            self.decide()
        finally:
            Runner._file_digest = staticmethod(real)
        self.assertEqual(hashed, [])  # a.py kept its (size, mtime): nothing was read at all
        self.assertEqual(self.strikes(), 2)

    def test_only_the_task_files_are_hashed_and_at_most_the_cap(self):
        names = []
        for i in range(Runner.PROGRESS_FILES_MAX + 30):
            (self.ws / f"t{i}.txt").write_text(f"x{i}", encoding="utf-8")
            names.append(f"t{i}.txt")
        hashed = []
        real = Runner._file_digest
        Runner._file_digest = staticmethod(lambda path, cap: hashed.append(Path(path).name) or real(path, cap))
        try:
            self.decide(*names)
        finally:
            Runner._file_digest = staticmethod(real)
        self.assertLessEqual(len(hashed), Runner.PROGRESS_FILES_MAX)
        self.assertTrue(set(hashed) <= set(names))

    def test_newly_passing_check_is_not_a_strike(self):
        self.decide(passed={"pytest -q"})
        self.assertEqual(self.strikes(), 0)
        # the same command passing again later is not new
        self.decide(passed={"pytest -q"})
        self.assertEqual(self.strikes(), 1)

    def test_two_real_no_progress_resumes_still_stop(self):
        self.decide()
        self.assertEqual(self.strikes(), 1)
        self.assertIsNone(self.decide())
        self.assertIn("no plan step was finished and no project file changed in the last 2 resumes", stop_text(self.events))

    def test_a_change_resets_the_run_of_strikes(self):
        self.decide()
        self.assertEqual(self.strikes(), 1)
        (self.ws / "a.py").write_text("changed again\n", encoding="utf-8")
        self.decide()
        self.assertEqual(self.strikes(), 0)

    def test_resume_cap_stops_a_run_that_keeps_changing_files(self):  # build 76: the cap is 10 resumes (was the 2 extra turns)
        got = []
        for i in range(MAX_AUTO_RESUMES + 3):
            f = self.ws / "a.py"
            f.write_text(f"v{i}\n", encoding="utf-8")  # same size every time: only the content and the file time tell runs apart
            # The progress check reuses a file's digest when its size and time are unchanged, and a coarse clock tick (about 15 ms
            # on Windows) can leave two quick writes with one time. Give every write its own time, as minutes between resumes do.
            os.utime(f, ns=(f.stat().st_atime_ns, 2_000_000_000_000_000_000 + i * 5_000_000_000))
            got.append(self.decide())
        self.assertTrue(any(g is None for g in got))
        self.assertGreater(sum(g is not None for g in got), 2)
        self.assertLessEqual(sum(g is not None for g in got), MAX_AUTO_RESUMES)
        self.assertIn("limit of 10 automatic resumes", stop_text(self.events))

    def test_resume_ceiling_still_stops(self):
        self.r._extra_turns = 0
        self.r._auto_resumes["c1"] = self.r.MAX_AUTO_RESUMES
        (self.ws / "a.py").write_text("moved\n", encoding="utf-8")
        self.assertIsNone(self.decide())
        self.assertIn("limit of 10 automatic resumes", stop_text(self.events))

    def test_note_user_start_clears_the_baseline(self):
        self.r._task_passed = frozenset({"x"})
        self.r.app = self.app
        self.r.note_user_start()
        self.assertNotIn("c1", self.r._resume_files)
        self.assertEqual(self.r._task_passed, frozenset())


if __name__ == "__main__":
    unittest.main()
