"""Build 76, item 164: a moving run resumes up to MAX_AUTO_RESUMES (10) times; two resumes in a row without progress stop it
(stuck message); the cap has its own message; the goldfish send-back is unaffected by the resumes."""
import sys
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trigami import agent as agent_mod  # noqa: E402
from trigami.agent import MAX_AUTO_RESUMES, MAX_EXTRA_TURNS  # noqa: E402
from trigami.ui.runner import Runner  # noqa: E402

BUDGET = {"status": "budget", "final": "", "run": "r", "model": "m"}


def plan(done, total=40):
    return {"total": total, "done": done, "steps": ["s"] * total}


class Rows:
    def __init__(self):
        self.rows = []

    def event(self, kind, **f):
        self.rows.append((kind, f))


class ResumeCapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = Runner.__new__(Runner)
        r._cancel_requested = threading.Event()
        r._auto_resumes, r._resume_progress = {}, {}
        r._last_max_steps, r._last_stream = None, False
        r._task_files = []
        r._run_audit = Rows()
        r.queue_view = lambda: []
        self.events = []
        self.app = SimpleNamespace(chats=SimpleNamespace(record={"id": "c1"}), workspace=Path(self.tmp.name),
                                   bus=SimpleNamespace(publish=lambda k, d: self.events.append(d)))
        self.r = r

    def tearDown(self):
        self.tmp.cleanup()

    def decide(self, done):
        return self.r._decide_resume(self.app, dict(BUDGET), plan(done))

    def stop_text(self):
        return " ".join(d["data"]["message"] for d in self.events if d["data"]["message"].startswith("stopped"))

    def test_constants(self):
        self.assertEqual(MAX_AUTO_RESUMES, 10)
        self.assertEqual(Runner.MAX_AUTO_RESUMES, 10)
        self.assertEqual(MAX_EXTRA_TURNS, MAX_AUTO_RESUMES + 1)

    def test_a_moving_run_resumes_past_two_up_to_ten_then_stops_with_the_cap_message(self):
        got = [self.decide(d) for d in range(1, 12)]  # a plan step ticked every time
        self.assertTrue(all(g is not None for g in got[:10]), got)
        self.assertIsNone(got[10])
        self.assertEqual(self.r._auto_resumes["c1"], 10)
        text = self.stop_text()
        self.assertIn("it reached the limit of 10 automatic resumes for one task, with 29 of 40 plan steps still open. Type continue to let it go on", text)
        self.assertNotIn("stuck", text)
        self.assertIn("resume_cap_hit", [k for k, _ in self.r._run_audit.rows])

    def test_two_resumes_in_a_row_without_progress_stop_with_the_stuck_message(self):
        self.assertIsNotNone(self.decide(1))  # baseline
        self.assertIsNotNone(self.decide(1))  # strike 1
        self.assertIsNone(self.decide(1))     # strike 2
        text = self.stop_text()
        self.assertIn("no plan step was finished and no project file changed in the last 2 resumes", text)
        self.assertIn("it is stuck. Give it a new instruction, or a hint, to carry on", text)
        self.assertNotIn("limit of", text)

    def test_progress_resets_the_strikes(self):
        self.decide(1)
        self.decide(1)  # strike 1
        self.assertEqual(self.r._resume_progress["c1"][1], 1)
        self.assertIsNotNone(self.decide(2))
        self.assertEqual(self.r._resume_progress["c1"][1], 0)
        self.assertIsNotNone(self.decide(2))  # strike 1 again, not a stop
        self.assertEqual(self.stop_text(), "")

    def decide_steps(self, *steps):
        rows = [{"text": text, "done": done} for text, done in steps]
        return self.r._decide_resume(self.app, dict(BUDGET),
                                     {"steps": rows, "total": len(rows), "done": sum(s["done"] for s in rows)})

    def test_reordering_and_reticking_the_same_step_is_not_new_work(self):
        self.assertIsNotNone(self.decide_steps(("Read files", True), ("Run checks", False)))
        self.assertIsNotNone(self.decide_steps(("Run checks", False), ("Read files", False)))
        self.assertIsNone(self.decide_steps(("Run checks", False), ("READ FILES.", True)))
        self.assertEqual(self.r._auto_resumes["c1"], 2)
        self.assertIn("it is stuck", self.stop_text())

    def test_count_only_plan_cannot_oscillate_until_the_cap(self):
        self.assertIsNotNone(self.decide(1))
        self.assertIsNotNone(self.decide(0))
        self.assertIsNone(self.decide(1))

    def test_newly_completed_step_counts_when_plan_length_changes(self):
        self.decide_steps(("Read files", True), ("Run checks", False), ("Review", False))
        self.decide_steps(("Read files", True), ("Run checks", False), ("Review", False))
        self.assertIsNotNone(self.decide_steps(("Run checks", True), ("Review", False)))
        self.assertEqual(self.r._resume_progress["c1"][1], 0)
        self.r.app = self.app
        self.r.note_user_start()
        self.decide_steps(("Read files", False), ("Run checks", False))
        self.decide_steps(("Read files", False), ("Run checks", False))
        self.assertIsNotNone(self.decide_steps(("Read files", True), ("Run checks", False)))
        self.assertEqual(self.r._resume_progress["c1"][1], 0)

    def test_extra_turn_count_no_longer_stops_resumes(self):
        self.r._extra_turns = MAX_EXTRA_TURNS
        self.assertIsNotNone(self.decide(1))

    def test_a_new_task_starts_the_count_over(self):
        self.r._auto_resumes["c1"] = MAX_AUTO_RESUMES
        self.r._extra_turns, self.r._goldfish_done = 7, True
        self.r.app = self.app
        self.r.note_user_start()
        self.assertEqual((self.r._extra_turns, self.r._goldfish_done), (0, False))
        self.assertNotIn("c1", self.r._auto_resumes)
        self.assertIsNotNone(self.decide(1))


class FollowUpStartTests(unittest.TestCase):
    def setUp(self):
        from trigami.ui.runner import _Resume
        self.follow = _Resume("first", "c1", [{"text": "Review files", "done": False}])
        self.chat = SimpleNamespace(record={"id": "c1"}, context=unittest.mock.Mock(return_value="prior turns"),
                                    begin=unittest.mock.Mock(return_value=("before",)), restore=unittest.mock.Mock())
        self.r = Runner.__new__(Runner)
        self.r.app = SimpleNamespace(chats=self.chat, last_run={"run": "first"}, pending_resume=True, run_id=None)
        self.r._lock = threading.Lock()
        self.r._job_thread = self.r._resume_plan = None
        self.r._cancel_requested = threading.Event()
        self.r._build = unittest.mock.Mock(side_effect=RuntimeError("fixture refused setup"))

    def test_a_failed_setup_restores_the_chat_and_does_not_leave_a_plan(self):
        with self.assertRaisesRegex(RuntimeError, "fixture refused setup"):
            self.r.start("continue", origin="ui", _resume=self.follow)
        self.chat.begin.assert_called_once_with("continue")
        self.chat.restore.assert_called_once_with(("before",))
        self.assertIsNone(self.r._resume_plan)

    def test_stale_or_canceled_follow_up_never_begins_a_turn(self):
        from trigami.ui.store import ApiError
        for chat, run, pending, canceled in [("c2", "first", True, False), ("c1", "other", True, False),
                                            ("c1", "first", False, False), ("c1", "first", True, True)]:
            with self.subTest(chat=chat, run=run, pending=pending, canceled=canceled):
                self.chat.record["id"] = chat
                self.r.app.last_run["run"] = run
                self.r.app.pending_resume = pending
                if canceled:
                    self.r._cancel_requested.set()
                with self.assertRaises(ApiError):
                    self.r.start("continue", origin="ui", _resume=self.follow)
        self.chat.context.assert_not_called()
        self.chat.begin.assert_not_called()
        self.r._build.assert_not_called()


class GoldfishAfterResumesTests(unittest.TestCase):
    """The goldfish check reads extra_turns_used against MAX_EXTRA_TURNS: still allowed after 10 resumes, and only once."""

    def agent(self, used):
        a = agent_mod.Agent.__new__(agent_mod.Agent)
        a.spec_check, a.goldfish_done, a._work_calls, a._written = True, False, 1, {("a.py", 1)}
        a.max_steps, a._hold_cap = 40, None  # build 97: the goldfish asks whether an end hold's overrun is on
        a.extra_turns_used = used
        a.gate = None
        a.executor = SimpleNamespace(toolbox=SimpleNamespace(root=None))
        a._changed_files = lambda: []
        a.audited = []
        a._audit_event = lambda kind, **f: a.audited.append(kind)
        return a

    def run_goldfish(self, a):
        with unittest.mock.patch.object(agent_mod, "spec_rules", return_value=["rule"]), \
             unittest.mock.patch.object(agent_mod, "asks_the_user", return_value=False), \
             unittest.mock.patch.object(agent_mod.goldfish, "collect_files", return_value=[]):
            return a._goldfish("task", [], None, 1, "done")

    def test_still_possible_after_ten_resumes(self):
        a = self.agent(MAX_AUTO_RESUMES)
        self.assertFalse(self.run_goldfish(a))  # no files to review: returns False, but only after the cap check
        self.assertTrue(a.goldfish_done)
        self.assertNotIn("extra_turn_cap_hit", a.audited)

    def test_only_once_per_task(self):
        a = self.agent(MAX_AUTO_RESUMES)
        self.assertFalse(self.run_goldfish(a))
        a.audited.clear()
        self.assertFalse(self.run_goldfish(a))  # second try: goldfish_done short-circuits, no cap row either
        self.assertEqual(a.audited, [])

    def test_the_cap_still_guards_the_goldfish(self):
        a = self.agent(MAX_EXTRA_TURNS)
        self.assertFalse(self.run_goldfish(a))
        self.assertIn("extra_turn_cap_hit", a.audited)
        self.assertFalse(a.goldfish_done)


if __name__ == "__main__":
    unittest.main()
