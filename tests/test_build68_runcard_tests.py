"""Build 68 (item 61, the test agent's invoice run): one test command was blocked, then unittest ran and exited 0 with its output filtered
through Select-String. The card must not say "(the tests did not run)"; a failing run or no run still moves the step to Not done."""

import unittest
from types import SimpleNamespace

from trigami import runcard
from trigami.agent import Agent
from trigami.gate import Gate

STEP = "Run tool + tests, verify outputs"
BLOCKED = r'python .trigami\scratch\patch_zebra.py; cd InvoiceMaker; python -m unittest -v test_invoice_maker 2>&1 | Select-String -Pattern "ok|FAIL"'
RAN = r'cd InvoiceMaker; python -m unittest -v test_invoice_maker 2>&1 | Select-String -Pattern "ok|FAIL"'
FILTERED_OK = "exit code 0\ntest_a ... ok\ntest_b ... ok\ntest_c ... ok\n"  # the "Ran 3 tests" and "OK" lines were filtered away


def card_for(gate):
    facts = {"tests": "", "plan_done": [STEP, "Write the tool"], "plan_open": [], "written": ["tool.py"]}
    facts.update(Agent._card_facts(SimpleNamespace(gate=gate, _wisdom_facts=lambda: {})))  # the real Gate and the real fact builder
    return runcard.build_card("done", 5, 1.0, None, facts)


class FilteredTestRun(unittest.TestCase):
    def gate(self):
        g = Gate(None)
        g.plan_changed([STEP], [False], "set")
        return g

    def test_blocked_then_filtered_pass_keeps_the_step_done(self):
        g = self.gate()
        g.note_blocked("shell", {"command": BLOCKED}, "denied", "DENIED: not allowed")
        g.on_result("shell", {"command": RAN}, "ok", FILTERED_OK)
        card = card_for(g)
        self.assertIn(STEP, card["done"])
        self.assertFalse(any("tests did not run" in x for x in card["not_done"]))
        self.assertFalse(any(x.startswith("The test run was blocked") for x in card["not_verified"]))

    def test_a_failing_run_moves_the_step_to_not_done(self):
        g = self.gate()
        g.on_result("shell", {"command": RAN}, "ok", "exit code 1\ntest_a ... FAIL\n")
        card = card_for(g)
        self.assertNotIn(STEP, card["done"])
        self.assertTrue(any("tests did not run" in x for x in card["not_done"]))

    def test_nothing_run_moves_the_step_to_not_done(self):
        card = card_for(self.gate())
        self.assertNotIn(STEP, card["done"])
        self.assertTrue(any("tests did not run" in x for x in card["not_done"]))

    def test_blocked_and_never_run_still_says_blocked(self):
        g = self.gate()
        g.note_blocked("shell", {"command": BLOCKED}, "denied", "DENIED: not allowed")
        card = card_for(g)
        self.assertTrue(any(x.startswith("The test run was blocked") for x in card["not_verified"]))
        self.assertTrue(any("tests did not run" in x for x in card["not_done"]))


if __name__ == "__main__":
    unittest.main()
