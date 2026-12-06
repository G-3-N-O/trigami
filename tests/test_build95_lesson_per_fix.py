"""Build 95: one stored lesson per fix. Wisdom's own bookkeeping tools (a refused save_lesson above all) are never failures or fixes, and once
a lesson is stored for a fix every later save in the run is a no-op. Replays the near-copy runs LogSift 1 and MiniJSON 2 from build 94."""
import json
import tempfile
import unittest
from pathlib import Path

from trigami import wisdom as W
from trigami.wisdom import Wisdom, WisdomRun

ROWS = json.loads((Path(__file__).parent / "fixtures_build95_lessons.json").read_text(encoding="utf-8"))
LENGTH_MSG = f"the limit is {W.MAX_LESSON_CHARS}"


class LessonPerFixTests(unittest.TestCase):
    def setUp(self):
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        self.wisdom = Wisdom(Path(self._home.name))
        self.wisdom.set_setting("auto_approve", "off")
        self.run = WisdomRun(self.wisdom, "proj1", set())

    def fix(self, program="go", fail_cmd=None, ok_cmd=None):
        """A real fix: a failing shell call, then a passing one with the same command words."""
        self.run.note_call("shell", {"command": fail_cmd or f"{program} build ./... 2>&1"}, False, "undefined: helperName in addr.go line 12")
        self.run.note_call("shell", {"command": ok_cmd or f"{program} build ./... 2>&1 | Select-Object -First 40"}, True, "")

    def save(self, args):
        """What agent.py does: call the tool, then report the result to note_call (a result starting with "error" is not ok)."""
        out = self.run.save(args["wrong"], args["works"], args.get("tags"))
        self.run.note_call("save_lesson", args, not out.startswith("error"), out)
        return out

    SHORT = {"wrong": "a chained one-liner broke on parser errors", "works": "put the steps in a script file and run that"}

    def replay(self, rows, program):
        """The recorded saves, in order, after a real fix. Every row that fits the rules is refused or stored exactly as recorded; no row may
        change the failure bookkeeping, and once one lesson is stored every later save is ALREADY_SAVED."""
        self.fix(program)
        fixed, failed = self.run.fixed, self.run.failed_calls
        outs = [self.save(r) for r in rows]
        self.assertIs(self.run.fixed, fixed)  # a refused save is never "the fix"
        self.assertEqual((self.run.failed_calls, len(self.run.failures)), (failed, 1))
        stored = [i for i, o in enumerate(outs) if o.startswith("Saved")]
        self.assertLessEqual(len(stored), 1)
        for i, o in enumerate(outs):
            if stored and i > stored[0]:
                self.assertEqual(o, WisdomRun.ALREADY_SAVED)
            else:
                self.assertTrue(o.startswith("Saved") or o.startswith("error"), o)
        return outs

    def test_logsift_rows_390_394(self):
        # as recorded, none of these five fits the rules (300-character cap; one holds a command), so nothing is stored by them
        outs = self.replay(ROWS["logsift_390_394"], "powershell")
        self.assertTrue(all(o.startswith("error") for o in outs))
        self.assertIn(LENGTH_MSG, outs[0])
        self.assertEqual(self.wisdom.counts()["pending"], 0)
        # the one short save the model should have made stores one lesson; the recorded rows after it are all no-ops
        self.assertTrue(self.save(self.SHORT).startswith("Saved"))
        self.assertEqual([self.save(r) for r in ROWS["logsift_390_394"]], [WisdomRun.ALREADY_SAVED] * 4)
        self.assertEqual((self.wisdom.counts()["pending"], self.run.saved), (1, 1))

    def test_logsift_rows_24_25(self):
        outs = self.replay(ROWS["logsift_24_25"], "go")
        self.assertIn(LENGTH_MSG, outs[0])
        self.assertTrue(outs[1].startswith("Saved"))
        self.assertEqual((self.wisdom.counts()["pending"], self.run.saved), (1, 1))
        self.assertEqual(self.save(ROWS["logsift_24_25"][0]), WisdomRun.ALREADY_SAVED)  # the long original again: no new row

    def test_minijson2_rows_190_193(self):
        outs = self.replay(ROWS["minijson2_190_193"], "python")
        self.assertTrue(all(o.startswith("error") for o in outs))
        self.assertTrue(self.save(self.SHORT).startswith("Saved"))
        self.assertEqual([self.save(r) for r in ROWS["minijson2_190_193"]], [WisdomRun.ALREADY_SAVED] * 3)
        self.assertEqual((self.wisdom.counts()["pending"], self.run.saved), (1, 1))

    def test_over_long_retry_after_a_stored_save_is_a_repeat_before_the_length_check(self):
        self.fix()
        self.assertTrue(self.save({"wrong": "short wrong", "works": "short works"}).startswith("Saved"))
        self.assertTrue(self.run.is_repeat("w" * 400, "k" * 400))
        self.assertEqual(self.run.save("w" * 400, "k" * 400), WisdomRun.ALREADY_SAVED)

    def test_a_second_real_fix_can_store_another_lesson(self):
        self.fix("go")
        self.assertTrue(self.save({"wrong": "go build broke", "works": "re-add the helper"}).startswith("Saved"))
        self.assertEqual(self.save({"wrong": "again", "works": "again"}), WisdomRun.ALREADY_SAVED)
        self.fix("npm", fail_cmd="npm install left-pad --save", ok_cmd="npm install left-pad --save --legacy-peer-deps")
        self.run.fixed["sig"] = "peer dependency conflict"  # a different failure signature, so a different trigger from the first
        self.assertFalse(self.run.is_repeat("npm peer conflict", "use legacy peer deps"))
        self.assertTrue(self.save({"wrong": "npm peer conflict", "works": "use legacy peer deps"}).startswith("Saved"))
        self.assertEqual(self.run.saved, 2)
        self.assertEqual(self.wisdom.counts()["pending"], 2)

    def test_two_different_review_lessons_with_no_fix_both_store(self):
        self.assertIsNone(self.run.fixed)
        a = self.run.save_review("the gradle build skipped the unit tests", "run gradlew testDebugUnitTest and read the summary")
        self.assertTrue(a.startswith("Saved"), a)
        self.assertFalse(self.run.is_repeat("a markdown report listed stale numbers", "rewrite the report after the last test run"))
        b = self.run.save_review("a markdown report listed stale numbers", "rewrite the report after the last test run")
        self.assertTrue(b.startswith("Saved"), b)
        self.assertEqual(self.run.saved, 2)

    def test_refused_save_lesson_is_not_a_failure_or_a_fix(self):
        out = self.run.save("w" * 200, "k" * 200)  # no fix yet: refused
        self.assertTrue(out.startswith("error"))
        self.run.note_call("save_lesson", {}, False, out)
        self.assertEqual((self.run.failed_calls, self.run.failures, self.run.fixed, self.run.last), (0, [], None, None))
        self.assertEqual(self.run.review_notes, [])
        self.assertFalse(self.run._unresolved)
        # during an unresolved real failure a refused save adds nothing, and a later good save is not matched to it
        self.run.note_call("shell", {"command": "go build ./..."}, False, "undefined: x")
        before = (self.run.failed_calls, list(self.run.failures), self.run.fixed)
        self.run.note_call("save_lesson", {}, False, "error: not saved: too long")
        self.assertEqual((self.run.failed_calls, self.run.failures, self.run.fixed), before)
        self.run.note_call("save_lesson", {}, True, "Saved to Wisdom.")
        self.assertIsNone(self.run.fixed)
        self.assertTrue(self.run._unresolved)  # still waiting for the real fix

    def test_failed_calls_counts_only_real_failures(self):
        self.run.note_call("save_lesson", {}, False, "error: x")
        self.run.note_call("plan", {}, False, "error: y")
        self.assertEqual(self.run.failed_calls, 0)
        self.run.note_call("shell", {"command": "go build"}, False, "boom")
        self.assertEqual(self.run.failed_calls, 1)


if __name__ == "__main__":
    unittest.main()
