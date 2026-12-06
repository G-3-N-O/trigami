"""Build 67, items 43 and 44 (an invoice run): a plan step that says to run the tests is never ticked when the tests were
blocked or never ran, and the card agrees; a lesson's program and error signature come from the real command and the real error."""

import unittest

from trigami import runcard, wisdom
from trigami.gate import RUN_TESTS_STEP, Gate
from trigami.nextstep import EXIT_FAILED, add_next
from trigami.wisdom_learn import command_program, error_signature, harness_free

STEP = "Run tool + tests, verify outputs"
PASS = "exit code 0\nRan 3 tests in 0.002s\n\nOK\n"


class PlanTests(unittest.TestCase):
    def gate(self):
        g = Gate(None)
        g.plan_changed([STEP], [False], "set")
        return g

    def test_step_regex(self):
        for t in (STEP, "Run the tests", "Verify the tests pass", "Check tests", "Run unit tests and fix failures"):
            self.assertTrue(RUN_TESTS_STEP.search(t), t)
        for t in ("Write the invoice tool", "Install reportlab", "Build the exe"):
            self.assertFalse(RUN_TESTS_STEP.search(t), t)

    def test_blocked_test_run_refuses_the_tick(self):
        g = self.gate()
        g.on_result("shell", {"command": "python invoice.py"}, "ok", "exit code 0\nPASS invoice written\n")  # the program ran fine
        g.note_blocked("shell", {"command": "python -m pytest -q"}, "denied", "DENIED: not allowed")
        why = g.check_done(1, STEP)
        self.assertIn("blocked", why)
        self.assertIn("pytest", why)

    def test_running_the_program_is_not_running_the_tests(self):
        g = self.gate()
        g.on_result("shell", {"command": "python invoice.py"}, "ok", "exit code 0\nPASS invoice written\n")
        self.assertIn("no passing test run", g.check_done(1, STEP))

    def test_a_passing_test_run_allows_the_tick_and_clears_the_block(self):
        g = self.gate()
        g.note_blocked("shell", {"command": "python -m pytest"}, "declined", "DECLINED: the user did not approve")
        g.on_result("shell", {"command": "python -m unittest -v"}, "ok", PASS)
        self.assertIsNone(g.check_done(1, STEP))
        self.assertFalse(g.blocked_tests is not None and not g._test_run_seen())

    def test_non_test_commands_are_not_remembered_as_blocked(self):
        g = self.gate()
        g.note_blocked("shell", {"command": "pip install --user reportlab"}, "denied", "DENIED: x")
        self.assertIsNone(g.blocked_tests)

    def test_card_agrees_with_the_plan(self):
        facts = {"tests": "", "plan_done": [STEP, "Write the tool"], "plan_open": [], "written": ["tool.py"],
                 "tests_blocked": "python -m pytest -q"}
        card = runcard.build_card("done", 5, 1.0, None, facts)
        self.assertEqual(card["done"][0], "Write the tool")
        self.assertTrue(any("tests did not run" in x for x in card["not_done"]))
        self.assertTrue(any(x.startswith("The test run was blocked") for x in card["not_verified"]))
        self.assertTrue(any("not checked by running tests" in x for x in card["not_verified"]))

    def test_card_keeps_a_passed_test_step(self):
        card = runcard.build_card("done", 5, 1.0, None, {"tests": "passed", "plan_done": [STEP], "plan_open": []})
        self.assertIn(STEP, card["done"])


class ProgramTests(unittest.TestCase):
    def test_exact_cases(self):
        cases = {
            "pip install --user reportlab openpyxl": "pip",
            "python -m pip install --user reportlab openpyxl": "pip",
            "py -m pip install reportlab": "pip",
            "py -3.12 -m pip install x": "pip",
            "pip3 install x": "pip",
            "pip3.12.exe install x": "pip",
            "python -m pytest -q tests": "pytest",
            "python -u -m pytest": "pytest",
            "C:\\Python313\\python.exe -m pytest": "pytest",
            "C:\\Python313\\Scripts\\pytest.exe -x": "pytest",
            "C:\\Tools\\git.exe status": "git",
            "/usr/bin/git log": "git",
            "cd app && pip install x": "pip",
            "cd app; python -m pytest": "pytest",
            "npm install && npm test": "npm",
            "python tool.py | findstr x": "python",
            "python -c \"print(1)\"": "python",
            "powershell -NoProfile -Command \"pip install x\"": "pip",
            "FOO=1 pip install x": "pip",
            "": "",
        }
        for cmd, want in cases.items():
            self.assertEqual(command_program(cmd), want, cmd)

    def test_never_a_flag(self):
        self.assertFalse(command_program("pip install --user reportlab").startswith("-"))

    def test_chain_quotes_do_not_split(self):
        self.assertEqual(command_program('echo "a && b" && pip install x'), "pip")

    def test_program_words_match_pip3_trigger(self):
        self.assertIn("pip", wisdom.program_words("pip3 install x"))
        self.assertIn("pip", wisdom.program_words("python -m pip install x"))


class SignatureTests(unittest.TestCase):
    def test_harness_note_is_never_the_signature(self):
        text = add_next("ok", "", "exit code 1\nsomething odd happened")
        self.assertIn(EXIT_FAILED, text)
        self.assertEqual(error_signature(text), "")
        self.assertEqual(wisdom.signature_of(text), "")
        self.assertNotIn("command failed", harness_free(text))

    def test_real_error_line_wins(self):
        out = ("exit code 1\nTraceback (most recent call last):\n  File \"t.py\", line 1, in <module>\n"
               "ModuleNotFoundError: No module named 'reportlab'")
        text = add_next("ok", "", out)
        self.assertEqual(error_signature(text), "modulenotfounderror no module named")

    def test_pip_error_line(self):
        out = "exit code 1\nCollecting x\nERROR: Could not find a version that satisfies the requirement zzz\n"
        self.assertTrue(error_signature(add_next("ok", "", out)).startswith("error could not find a version"))

    def test_denied_head_is_not_a_signature(self):
        self.assertEqual(error_signature("DENIED: this call is blocked by a rule"), "")

    def test_no_signature_rather_than_a_note(self):
        self.assertEqual(error_signature("[Harness note] Next: the command failed: do it again"), "")


if __name__ == "__main__":
    unittest.main()
