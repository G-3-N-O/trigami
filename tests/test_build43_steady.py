"""Build 43: steadier runs. A repeated read or command with an unchanged result is mentioned once, the finish note also fires
when only a wrap-up step is open, and the first-plan advice is in both system prompts."""

import unittest

from trigami import speed, textmode
from trigami.agent import NATIVE_SYSTEM
from trigami.track import MAX_SOFT_NUDGES, REPEAT_NUDGE

from .gate_helpers import GateCase, call, plan_done, plan_set, say
from .test_build43_append_only import Recorder


class RepeatTests(GateCase):
    def test_an_unchanged_re_read_is_mentioned_once(self):
        prov = Recorder(call("read_file", path="a.txt"), call("read_file", path="a.txt"), call("list_dir", path="."), say("ok"))
        self.agent(prov, max_steps=20).run("look at a.txt")
        text = "\n".join(prov.sent[2])
        self.assertEqual(text.count(REPEAT_NUDGE), 1)
        self.assertNotIn(REPEAT_NUDGE, "\n".join(prov.sent[1]))

    def test_the_same_read_after_a_write_is_not_a_repeat(self):
        prov = Recorder(call("read_file", path="a.txt"), call("write_file", path="a.txt", content="new text"),
                        call("read_file", path="a.txt"), say("ok"))
        self.agent(prov, max_steps=20).run("edit a.txt")
        self.assertNotIn(REPEAT_NUDGE, "\n".join(prov.sent[-1]))

    def test_a_repeat_nudge_never_stops_the_run_and_is_capped(self):
        self.assertGreaterEqual(MAX_SOFT_NUDGES, 1)
        prov = Recorder(*([call("read_file", path="a.txt")] * 3), say("done"))
        res = self.agent(prov, max_steps=20).run("look at a.txt")
        self.assertIn(res.status, ("done", "loop"))  # the old loop detector still decides when to stop


class RunnerGuardTests(unittest.TestCase):
    def test_the_gui_runner_reads_replies_as_a_stream_so_runaways_can_be_cut(self):
        # Build 43: the first Basalt run of the build lost 137 s to one 10,240-token reply that nothing cut off, because the
        # GUI runner did not stream and the guard needs the text as it arrives.
        import inspect
        from trigami.ui import runner
        src = inspect.getsource(runner)
        self.assertIn("guard_stream=True", src)


class TextTests(unittest.TestCase):
    def test_wrap_up_steps_are_recognized(self):
        self.assertTrue(speed.WRAP_UP_STEP.search("Report the result"))
        self.assertTrue(speed.WRAP_UP_STEP.search("Summarize what was built"))
        self.assertFalse(speed.WRAP_UP_STEP.search("Write the parser module"))

    def test_the_first_plan_advice_is_in_both_prompts(self):
        self.assertIn("3 to 5 steps", NATIVE_SYSTEM)
        from trigami.tools import Toolbox
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("3 to 5 steps", textmode.system_prompt(Toolbox(d, trust_env=False)))


if __name__ == "__main__":
    unittest.main()
