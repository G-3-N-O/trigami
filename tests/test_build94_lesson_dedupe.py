"""Build 94: saving the same lesson text again in one run is a no-op (one stored lesson, one audit row, a short result for the model)."""
import sys
import tempfile
from pathlib import Path

from trigami import wisdom as W
from trigami.wisdom import Wisdom, WisdomRun

from .gate_helpers import GateCase, ScriptProvider, call, say

FAIL = f'& "{sys.executable}" -c "raise SystemExit(3)"'
OK = f'& "{sys.executable}" -c "pass"'
WRONG, WORKS = "the first file name was wrong", "list the folder before reading a file"


class LessonDedupeTests(GateCase):
    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        self.wisdom = Wisdom(Path(self._home.name))
        self.wisdom.set_setting("auto_approve", "off")

    def run_agent(self, *saves):
        """One run: a failing command, a working one, then the given save_lesson calls; returns (agent, run, provider)."""
        p = ScriptProvider(call("shell", command=FAIL), call("shell", command=OK),
                           *[call("save_lesson", wrong=w, works=k) for w, k in saves], say("done"))
        agent = self.agent(p)
        run = WisdomRun(self.wisdom, "proj1", set())
        agent.wisdom_run = run
        agent.executor.toolbox.specs["save_lesson"] = W.tool_spec(run)
        self.assertEqual(agent.run("read a").status, "done")
        return agent, run, p

    def lesson_rows(self):
        return [r for r in self.audit_rows() if r["tool"] == "save_lesson"]

    def test_three_identical_saves_store_one_lesson_and_one_audit_row(self):
        _a, run, _p = self.run_agent((WRONG, WORKS), (WRONG, WORKS), (WRONG, WORKS))
        self.assertEqual(self.wisdom.counts()["learned"], 1)
        self.assertEqual(len(self.lesson_rows()), 1)
        self.assertEqual(run.saved, 1)

    def test_whitespace_only_difference_is_the_same_lesson(self):
        self.run_agent((WRONG, WORKS), ("  " + WRONG + "\n", WORKS + "  "))
        self.assertEqual(len(self.lesson_rows()), 1)
        self.assertEqual(self.wisdom.counts()["learned"], 1)

    def test_repeat_returns_a_short_success_like_result(self):
        agent, run, _p = self.run_agent((WRONG, WORKS))
        self.assertTrue(run.is_repeat(WRONG, WORKS))
        res = agent.executor.run("save_lesson", {"wrong": WRONG, "works": WORKS})
        self.assertEqual(res.status, "ok")
        self.assertIn("Already saved", res.text)
        self.assertFalse(res.text.startswith("error"))
        self.assertEqual(len(self.lesson_rows()), 1)  # the repeat wrote no audit row

    def test_reworded_save_of_the_same_fix_is_a_no_op(self):
        # the observed triples: the same fix told again in shorter words (same scope and trigger = the store's twin)
        _a, run, _p = self.run_agent((WRONG, WORKS), ("file name was wrong", "list the folder first"), ("wrong name", "list folder"))
        self.assertEqual(len(self.lesson_rows()), 1)
        self.assertEqual(self.wisdom.counts()["learned"], 1)
        self.assertEqual(run.saved, 1)
        row = self.wisdom._bank_view()[0]
        self.assertEqual((row["wrong"], row["works"]), (WRONG, WORKS))  # the first text stays; nothing was rewritten

    def _manual_run(self, sig, program="pytest"):
        run = WisdomRun(self.wisdom, "proj1", set())
        run.fixed = {"tool": "shell", "words": {"x"}, "machine": "", "sig": sig, "program": program}
        run.fixed_source = "retry"
        return run

    def test_a_lesson_with_a_different_trigger_is_saved(self):
        run = self._manual_run("import error one")
        self.assertTrue(run.save(WRONG, WORKS).startswith("Saved"))
        run.fixed = dict(run.fixed, sig="timeout error two", program="npm")
        self.assertFalse(run.is_repeat("another wrong thing", "another way that works"))
        self.assertTrue(run.save("another wrong thing", "another way that works").startswith("Saved"))
        self.assertEqual(run.saved, 2)
        self.assertEqual(self.wisdom.counts()["learned"], 2)

    def test_same_trigger_reworded_returns_already_saved(self):
        run = self._manual_run("import error one")
        run.save(WRONG, WORKS)
        self.assertEqual(run.save("shorter wrong", "shorter works"), WisdomRun.ALREADY_SAVED)
        self.assertEqual(run.saved, 1)

    def test_too_long_refusal_names_the_length_and_the_limit(self):
        run = self._manual_run("import error one")
        out = run.save("w" * 200, "k" * 150)  # 200 + space + 150 = 351
        self.assertEqual(out, f"error: not saved: this lesson is 351 characters (what went wrong plus what works); the limit is "
                              f"{W.MAX_LESSON_CHARS}. Shorten it to {W.MAX_LESSON_CHARS} or fewer and save it once.")

    def test_a_refused_too_long_save_does_not_block_the_shorter_retry(self):
        run = self._manual_run("import error one")
        self.assertIn("limit is", run.save("w" * 200, "k" * 200))
        self.assertTrue(run.save(WRONG, WORKS).startswith("Saved"))  # the real MiniJSON 1 pattern: refusals first, then the save

    def test_same_text_in_a_new_run_is_not_blocked_by_this_rule(self):
        self.run_agent((WRONG, WORKS))
        _a, run2, _p = self.run_agent((WRONG, WORKS))
        self.assertEqual(run2.saved, 1)  # a new run is not a repeat; the store merges the same text into the one existing lesson
        self.assertEqual(self.wisdom.counts()["learned"], 1)

    def test_a_refused_save_is_not_remembered_as_saved(self):
        run = WisdomRun(self.wisdom, "proj1", set())
        self.assertTrue(run.save(WRONG, WORKS).startswith("error"))  # no fix has happened yet
        self.assertFalse(run.is_repeat(WRONG, WORKS))
