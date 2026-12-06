"""Build 94: a run must not end on an unmeasured claim. A final answer while a check the model ran is stale (project files changed after
its last run; Markdown and the check's own output aside) is held once with the check's command; the model reruns it; a failing rerun is
sent back once. The orders replay what the StockRoom 1 and MiniLang 1 runs did (command and write order from their audit logs; the outputs
are synthesized). Real Agent loop, Gate and EvidenceJudge; the model and the shell result are stand-ins. No network, no real model."""

from __future__ import annotations

import unittest

from trigami.gate import owner_note
from trigami.growth import EvidenceJudge

from .gate_helpers import call, say
from .test_build88_end import NARROW, PASS_19, EndCase, script

STOCK_CMD = "python -X utf8 test_stockroom.py"
LANG_CMD = 'python run_examples.py; Write-Output "examples_exit=$LASTEXITCODE"'
PASS_148 = "exit code 0\n148 of 148 passed"
FAIL_146 = "exit code 0\n146 of 148 passed"
HELD = "Files changed after you last ran"
BACK = "reports failures"


def wf(path, text="x = 1\n"):
    return call("write_file", path=path, content=text)


def sh(cmd):
    return call("shell", command=cmd)


class StaleCase(EndCase):
    def run_it(self, turns, results, task="Write the stock room and test it."):
        agent = self.make(script(*turns), results)
        res = self.run_agent(agent, task)
        return res

    def held(self):
        return [t for t in self.sent() if HELD in t]

    def back(self):
        return [t for t in self.sent() if BACK in t]

    def reasons(self):
        text = self.audit_path.read_text(encoding="utf-8") if self.audit_path.exists() else ""
        return [r for r in ("stale_check_failed", "stale_check") if r in text]


class OrderTests(StaleCase):
    def test_stockroom_order_one_hold_naming_the_command_as_typed(self):
        # test file written, run, then edited again in the last seconds, then the answer
        res = self.run_it([wf("test_stockroom.py"), sh(STOCK_CMD), wf("test_stockroom.py", "x = 2\n"), wf("REPORT.md", "# report\n"),
                           say("Done: 137 of 137."), say("Done: 137 of 137.")], [PASS_148])
        self.assertEqual(res.status, "done", res.final[:300])
        held = self.held()
        self.assertEqual(len(held), 1)
        self.assertIn(f"`{STOCK_CMD}`", held[0])
        self.assertEqual(held[0], owner_note(f"Files changed after you last ran `{STOCK_CMD}`. Run it again now, and make your answer and any report match what it shows."))  # build 97: the owner line
        self.assertEqual(self.back(), [])
        self.assertEqual(self.shell_calls, 1, "the harness never runs it")
        self.assertIn("stale_check", self.reasons())

    def test_minilang_order_names_the_main_check_not_the_scratch_check_that_ran_last(self):
        res = self.run_it([wf("examples/a.ml", "1\n"), sh(LANG_CMD), wf("examples/big_program.ml", "2\n"),
                           wf(".scratch/check_r3_r5.py", "print(1)\n"), sh("python .scratch/check_r3_r5.py; Write-Output \"exit=$LASTEXITCODE\""),
                           wf(".scratch/check_r3_r5.py", "print(2)\n"), sh("python .scratch/check_r3_r5.py; Write-Output \"exit=$LASTEXITCODE\""),
                           say("Done."), say("Done.")],
                          ["exit code 0\n62 of 62 passed", "exit code 0\n5 of 5 passed", "exit code 0\n5 of 5 passed"])
        self.assertEqual(res.status, "done", res.final[:300])
        held = self.held()
        self.assertEqual(len(held), 1)
        self.assertIn(f"`{LANG_CMD}`", held[0])
        self.assertNotIn("check_r3_r5", held[0])

    def test_check_then_report_written_no_hold(self):
        res = self.run_it([wf("test_stockroom.py"), sh(STOCK_CMD), wf("REPORT.md", "# report\n"), wf("notes/NOTES.MD", "n\n"), say("Done.")], [PASS_148])
        self.assertEqual(res.status, "done")
        self.assertEqual(self.held(), [])

    def test_a_check_that_writes_its_own_output_file_is_not_stale(self):
        agent = self.make(script(wf("test_stockroom.py"), sh(STOCK_CMD), say("Done.")), [PASS_148])

        def shell(k):
            (self.root / "mismatches.txt").write_text("none\n")
            (self.root / "out").mkdir(exist_ok=True)
            (self.root / "out" / "report.json").write_text("{}")
            return PASS_148
        self.shell_result = shell
        res = self.run_agent(agent, "Write the stock room and test it.")
        self.assertEqual(res.status, "done")
        self.assertEqual(self.held(), [])

    def test_a_non_markdown_change_made_by_a_later_shell_command_makes_it_stale(self):
        agent = self.make(script(wf("test_stockroom.py"), sh(STOCK_CMD), sh("python gen.py"), say("Done."), say("Done.")), [PASS_148])
        results = {1: PASS_148}

        def shell(k):
            if k == 2:
                (self.root / "data.json").write_text("{}")
            return results.get(k, "exit code 0\nwrote data.json")
        self.shell_result = shell
        res = self.run_agent(agent, "Write the stock room and test it.")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(self.held()), 1)


class AfterHoldTests(StaleCase):
    BASE = [wf("test_stockroom.py"), sh(STOCK_CMD), wf("test_stockroom.py", "x = 2\n"), say("Done.")]

    def test_rerun_passes_final_accepted_after_one_hold(self):
        res = self.run_it(self.BASE + [sh(STOCK_CMD), say("Done: 148 of 148.")], [PASS_148, PASS_148])
        self.assertEqual(res.status, "done")
        self.assertEqual(res.final, "Done: 148 of 148.")
        self.assertEqual(len(self.held()), 1)
        self.assertEqual(self.back(), [])

    def test_rerun_fails_exactly_one_send_back_then_the_next_final_is_accepted(self):
        res = self.run_it(self.BASE + [sh(STOCK_CMD), say("Done anyway."), say("Done anyway, really.")], [PASS_148, FAIL_146])
        self.assertEqual(res.status, "done")
        self.assertEqual(res.final, "Done anyway, really.")
        self.assertEqual(len(self.held()), 1)
        back = self.back()
        self.assertEqual(len(back), 1)
        self.assertEqual(back[0], owner_note(f"`{STOCK_CMD}` reports failures: 146 of 148 passed. Fix them, or correct your answer and report to match, then answer."))  # build 97: the owner line
        self.assertEqual(self.reasons(), ["stale_check_failed", "stale_check"])

    def test_model_never_reruns_final_accepted_after_the_one_hold(self):
        res = self.run_it(self.BASE + [say("Done again."), say("Done a third time.")], [PASS_148])
        self.assertEqual(res.status, "done")
        self.assertEqual(res.final, f"Done again.\n\nChanged after the last check run (`{STOCK_CMD}`): test_stockroom.py.")  # build 96: the judge line
        self.assertEqual(len(self.held()), 1)
        self.assertEqual(self.back(), [])

    def test_a_second_stale_check_after_the_hold_is_not_held_again(self):
        res = self.run_it(self.BASE + [sh(STOCK_CMD), wf("test_stockroom.py", "x = 3\n"), say("Done.")], [PASS_148, PASS_148])
        self.assertEqual(res.status, "done")
        self.assertEqual(len(self.held()), 1)


class WithBuild88Tests(StaleCase):
    def test_a_pytest_command_the_end_gate_already_reran_after_the_last_change_is_not_held_twice(self):
        res = self.run_it([wf("tx.py"), sh(NARROW), wf("tx.py", "x = 2\n"), say("Done.")], [PASS_19, PASS_19], task="Write tx.py so that the tests pass.")
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(self.shell_calls, 2, "the end gate reran the tests once")
        self.assertEqual(self.held(), [])


class CappedRunTests(StaleCase):
    """A run with a fixed step cap (no automatic raises: a cloud model, growth off). The final lands at step 4 after the last change."""
    TURNS = [wf("test_stockroom.py"), sh(STOCK_CMD), wf("test_stockroom.py", "x = 2\n"), say("Done."), sh(STOCK_CMD), say("Done: 148 of 148."),
             say("Done: 148 of 148.")]

    def capped(self, max_steps):
        agent = self.make(script(*self.TURNS), [PASS_148, PASS_148], max_steps=max_steps)
        agent.unmetered, agent.grow_mode = False, "off"
        self.assertFalse(agent._no_ceiling())
        return self.run_agent(agent, "Write the stock room and test it.")

    def test_final_at_the_limit_minus_one_is_held_with_room_made_for_the_rerun(self):
        # build 97: an end hold that is due gets the room it needs: the limit rises to step + 3 once, so the hold fires and the rerun fits
        res = self.capped(5)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(len(self.held()), 1)
        self.assertEqual(res.final, "Done: 148 of 148.")

    def test_final_at_the_limit_minus_two_is_held_with_room_made_for_the_rerun(self):
        res = self.capped(6)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(len(self.held()), 1)
        self.assertEqual(res.final, "Done: 148 of 148.")

    def test_a_capped_run_with_room_still_holds_and_ends_done(self):
        res = self.capped(7)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(len(self.held()), 1)
        self.assertEqual(res.final, "Done: 148 of 148.")


class JudgeUnitTests(unittest.TestCase):
    def test_most_often_run_stale_check_wins_ties_go_to_the_most_recent(self):
        j = EvidenceJudge(None)
        j._chg = 0
        for cmd in ("a", "b", "b"):
            j._note_check(cmd, cmd, "exit code 0\n3 of 3 passed", "", 100.0)
        j._chg = 1
        self.assertEqual(j.stale_check()["cmd"], "b")
        j._note_check("a", "a", "exit code 0\n3 of 3 passed", "", 100.0)
        j._note_check("a", "a", "exit code 0\n3 of 3 passed", "", 100.0)
        j._chg = 2
        self.assertEqual(j.stale_check()["cmd"], "a")  # a ran 3 times, b twice
        self.assertIsNone(j.stale_check(skip={"a", "b"}))


if __name__ == "__main__":
    unittest.main()
