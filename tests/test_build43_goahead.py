"""Build 43: a model that asks for the go-ahead before it has done any work is answered once; a run with no tool call
never ends as done when the task was a plain instruction."""

import unittest

from trigami.gate import asks_for_go_ahead, is_work_task

from .gate_helpers import GateCase, call, plan_done, plan_set, say

# The Qwen3.8 27B reply that ended its first calculator run on 1.6.0 (the matrix log keeps only this much of it).
Q27 = ("Nothing is built yet. I have thought through the design: a calculator module with parse and evaluate functions, "
       "and a test file. Please give me the go-ahead and I will start writing the files.")


class WordsTests(unittest.TestCase):
    def test_the_27b_reply_is_a_request_for_the_go_ahead(self):
        self.assertTrue(asks_for_go_ahead(Q27))
        self.assertTrue(asks_for_go_ahead("Shall I proceed with the implementation?"))
        self.assertTrue(asks_for_go_ahead("Do you want me to start?"))
        self.assertFalse(asks_for_go_ahead("I built the calculator and all 12 tests pass."))
        self.assertFalse(asks_for_go_ahead("Done. Tests: 12 passed."))

    def test_plain_instructions_are_work_and_questions_are_not(self):
        self.assertTrue(is_work_task("Build a command-line calculator in Python with unit tests"))
        self.assertTrue(is_work_task("Please fix the bug in the parser file"))
        self.assertTrue(is_work_task("Can you add a test for the divide function?"))
        self.assertFalse(is_work_task("What does the parser do?"))
        self.assertFalse(is_work_task("Write a haiku about spring"))
        self.assertFalse(is_work_task(""))


class GoAheadRuns(GateCase):
    TASK = "Build a small calculator module with tests"

    def run_agent(self, turns, **kw):
        from .test_build43_append_only import Recorder
        prov = Recorder(*turns)
        agent = self.agent(prov, max_steps=20, **kw)
        return agent.run(self.TASK), prov

    def test_go_ahead_is_sent_once_and_the_run_continues(self):
        res, prov = self.run_agent([say(Q27), plan_set("write it"), call("write_file", path="calc.txt", content="x = 1\n"),
                                    plan_done(1), say("Wrote calc.txt.")], go_ahead=True)
        self.assertEqual(res.status, "done")
        self.assertEqual(len(prov.sent), 5)
        self.assertIn("Go ahead", prov.sent[1][-1])
        self.assertTrue((self.root / "calc.txt").exists())

    def test_it_also_works_for_a_plain_instruction_without_braveheart(self):
        res, prov = self.run_agent([say(Q27), call("write_file", path="calc.txt", content="x = 1\n"), say("Done.")])
        self.assertEqual(res.status, "done")
        self.assertIn("Go ahead", prov.sent[1][-1])

    def test_asking_again_after_the_go_ahead_is_pushed_back_then_reported_as_no_work(self):
        res, prov = self.run_agent([say(Q27)] * 5, go_ahead=True)
        self.assertEqual(res.status, "no_work")
        self.assertNotEqual(res.status, "done")
        self.assertIn("without doing any of the work", res.final)
        self.assertEqual(len(prov.sent), 4)  # the first reply, "Go ahead", then two nudges

    def test_a_reply_without_a_tool_call_is_nudged_not_accepted(self):
        res, prov = self.run_agent([say("I would write a calculator."), call("write_file", path="calc.txt", content="x = 1\n"), say("Done.")])
        self.assertEqual(res.status, "done")
        self.assertIn("not done any of the work", prov.sent[1][-1])

    def test_a_question_task_ends_as_before(self):
        from .test_build43_append_only import Recorder
        prov = Recorder(say("It parses and evaluates expressions."))
        res = self.agent(prov, max_steps=10).run("What does a calculator module do?")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(prov.sent), 1)

    def test_braveheart_does_not_turn_a_plain_question_into_a_failed_run(self):
        from .test_build43_append_only import Recorder
        prov = Recorder(say("It parses and evaluates expressions."))
        res = self.agent(prov, max_steps=10, go_ahead=True).run("What does the calculator module do?")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(prov.sent), 1)

    def test_an_answer_with_code_in_it_is_not_reported_as_no_work(self):
        code = say("Here it is:\n```python\ndef rev(s):\n    return s[::-1]\n```")
        res, prov = self.run_agent([code, code, code])
        self.assertEqual(res.status, "done")

    def test_a_real_question_to_the_user_still_stops_the_run(self):
        res, prov = self.run_agent([say("Which language do you want, Python or JavaScript?")])
        self.assertEqual(res.status, "done")
        self.assertEqual(len(prov.sent), 1)


if __name__ == "__main__":
    unittest.main()
