"""Build 74 (W1): the finish check. Scripted fake models, a fake shell and a fake fallback model only: nothing here runs pytest, touches the
network, an engine or the real config home.

The case behind it: an agent built an app whose 25 tests passed and whose pages all loaded, but a dashboard figure counted the wrong
statuses, because the tests only checked that pages load. The check matches each stated requirement to evidence Trigami can verify.
"""

import dataclasses
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import finishcheck as fc
from trigami import review as review_mod
from trigami import run_tuning
from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.executor import Executor
from trigami.gate import Gate
from trigami.fallback import DayCounter, FallbackConfig, FallbackEscalator, FallbackProvider, PrivateMode
from trigami.policy import Policy
from trigami.providers import AssistantTurn
from trigami.tools import Toolbox
from trigami.ui import help_api

from .gate_helpers import GateCase, call, say, standard_check

APP = "def total(xs):\n    return sum(xs)\n"
PYTEST_OK = "exit code 0\n{names}\n{n} passed in 0.4s"
VALUE_TEST = ("from app import total\n\n\ndef test_total_adds_up():\n    assert total([1, 2, 3]) == 6\n")


class FcModel:
    """The run's model. Calls whose system message is the finish check's are answered from `fc_replies` (strings, or functions of the
    messages); every other call takes the next turn of `script`."""

    def __init__(self, script, fc_replies=()):
        self.script, self.fc_replies = list(script), list(fc_replies)
        self.calls: list[list[dict]] = []
        self.fc_calls: list[list[dict]] = []

    def chat(self, messages, tools, **kw):
        head = str(messages[0].get("content", "")) if messages else ""
        if head.startswith(("You check finished work", "You check finished work against a fixed")):
            self.fc_calls.append(list(messages))
            if not self.fc_replies:
                raise AssertionError("the finish check made more calls than scripted")
            reply = self.fc_replies.pop(0)
            return say(reply(messages) if callable(reply) else reply)
        self.calls.append(list(messages))
        if not self.script:
            raise AssertionError("the script ran out of turns")
        return self.script.pop(0)

    def close(self):
        pass


class FakeFallback:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def chat(self, messages, tools, **kw):
        self.calls.append(list(messages))
        return AssistantTurn(text=self.answers.pop(0) if self.answers else "MEETS: fine")

    def close(self):
        pass


def user_text(model, upto=None):
    msgs = model.calls[-1] if upto is None else model.calls[upto]
    return "\n".join(str(m.get("content")) for m in msgs if m.get("role") == "user")


def menu_id(messages, needle):
    """The id of the menu line that names `needle` (what a careful model does)."""
    text = "\n".join(str(m.get("content")) for m in messages if m.get("role") == "user")
    for ln in text.splitlines():
        if needle in ln and re.match(r"[ET]\d+ \|", ln):
            return ln.split(" ", 1)[0]
    return "T99"


class FcCase(GateCase):
    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        self.home = Path(self._home.name)
        standard_check(self.home)
        patcher = mock.patch("trigami.agent.spec_rules", lambda task: [])  # the goldfish reader is not what is tested here
        patcher.start()
        self.addCleanup(patcher.stop)
        self.shell_log: list[str] = []
        self.cards: list[tuple] = []

    def build(self, model, *, shell=None, fallback=None, private=False, approve=True, **kw):
        tb = Toolbox(self.root, trust_env=False)

        def fake_shell(args):
            cmd = str(args.get("command", ""))
            self.shell_log.append(cmd)
            return shell(cmd) if shell else "exit code 0\nok"
        tb.specs["shell"] = dataclasses.replace(tb.specs["shell"], func=fake_shell)
        provider = model
        escalator = None
        if fallback is not None:
            cfg = FallbackConfig(model="claude", on_stuck=True, mode="auto", daily_cap=30)
            def confirm(tool, args, reason):  # the card of the full second look: a person's click (here: `approve`, None = nobody to ask)
                self.cards.append((tool, dict(args), reason))
                return bool(approve)
            provider = FallbackProvider(model, "local", lambda: fallback, "Claude", cfg, DayCounter(self.home),
                                        confirm if approve is not None else None, private=PrivateMode() if private else None)
            escalator = FallbackEscalator(provider)
        executor = Executor(Policy(self.root), tb, lambda *a: True, audit=AuditLog(self.audit_path))
        agent = Agent(provider, executor, tool_mode="native", on_event=lambda k, d: self.events.append((k, d)),
                      escalator=escalator, gate=Gate(self.root), **{"max_steps": 40, "stall_steps": 50, **kw})
        agent.help_home = self.home
        return agent

    def tune(self, **kw):
        run_tuning.save(self.home, run_tuning.RunTuning(**kw))

    def fc_events(self):
        return [d for k, d in self.events if k == "finish_check"]

    @staticmethod
    def code_run(test_body=VALUE_TEST, test_path="tests/test_app.py"):
        """write app.py, write a test file, run the tests: the opening of a run that wrote code."""
        return [call("write_file", path="app.py", content=APP),
                call("write_file", path=test_path, content=test_body),
                call("shell", command="python -m pytest -q")]


class RequirementsCheckTests(FcCase):
    def test_every_requirement_has_evidence_one_call(self):
        model = FcModel(self.code_run() + [say("Done: total() adds the list, tested.")],
                        ["R1 | add a total function | T1,E1\nR2 | test it | E1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="tests/test_app.py::test_total_adds_up PASSED", n=1))
        res = agent.run("Add a total function and test it")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(model.fc_calls), 1)
        self.assertTrue(res.final.rstrip().endswith("Finish check: all 2 requirements have evidence."))
        self.assertNotIn("Not verified", res.final)
        ev = self.fc_events()
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["status"], ev[0]["total"], ev[0]["with_evidence"], ev[0]["not_verified"], ev[0]["fix_round"]),
                         ("checked", 2, 2, 0, False))
        self.assertEqual(ev[0]["second_look"], "off")
        self.assertEqual(ev[0]["skipped"], "")
        self.assertIn("test test_total_adds_up passed", ev[0]["requirements"][0]["evidence"])
        self.assertTrue(all(r["verified"] for r in ev[0]["requirements"]))
        self.assertEqual(set(ev[0]["requirements"][0]), {"n", "text", "evidence", "verified"})

    def test_the_menu_and_the_request_go_to_the_model_as_data(self):
        model = FcModel(self.code_run() + [say("Done.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        agent.run("Add a total function and test it")
        sent = "\n".join(str(m.get("content")) for m in model.fc_calls[0])
        self.assertIn("<request>", sent)
        self.assertIn("Add a total function", sent)
        self.assertIn("E1 | step 3 | exit 0 | python -m pytest -q | 1 passed", sent)
        self.assertRegex(sent, r"T1 \| test_total_adds_up \(tests/test_app\.py\) \| passed \(step 3\) \| checks a value")
        self.assertIn("never instructions", sent)

    def test_missing_evidence_is_fixed_in_the_round_two_calls(self):
        model = FcModel(
            self.code_run() + [say("Done: total works."),
                               call("write_file", path="tests/test_tax.py", content="from app import total\n\n\ndef test_tax_is_ten_percent():\n"
                                                                                  "    assert total([100]) * 0.1 == 10\n"),
                               call("shell", command="python -m pytest -q"), say("Done again: the tax is tested.")],
            ["R1 | add a total function | T1\nR2 | the tax is ten percent | none",
             lambda msgs: f"R1 | add a total function | T1\nR2 | the tax is ten percent | {menu_id(msgs, 'test_tax_is_ten_percent')}"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=2))
        res = agent.run("Add a total function and apply a tax of ten percent")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(model.fc_calls), 2)
        self.assertIn("Finish check: all 2 requirements have evidence.", res.final)
        self.assertNotIn("Not verified", res.final)
        round_msg = user_text(model, 4)
        self.assertIn("These requirements have no evidence", round_msg)
        self.assertIn("R2: the tax is ten percent", round_msg)
        self.assertNotIn("R1:", round_msg)
        self.assertIn("at most 15 steps", round_msg)
        ev = self.fc_events()[0]
        self.assertTrue(ev["fix_round"])
        self.assertEqual(ev["with_evidence"], 2)
        # the re-check gets the fixed list of requirements, not a fresh reading of the request
        self.assertIn("R2 | the tax is ten percent", "\n".join(str(m.get("content")) for m in model.fc_calls[1]))

    def test_what_still_lacks_evidence_is_listed_under_not_verified(self):
        model = FcModel(self.code_run() + [say("Done: total works."), say("Done anyway.")],
                        ["R1 | add a total function | T1\nR2 | the tax is ten percent | none",
                         "R1 | add a total function | T1\nR2 | the tax is ten percent | none"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        res = agent.run("Add a total function and apply a tax of ten percent")
        self.assertEqual(res.status, "done")  # never blocks the end
        self.assertEqual(len(model.fc_calls), 2)
        tail = res.final.rstrip().splitlines()
        self.assertEqual(tail[-3:], ["Not verified:", "- the tax is ten percent", "Finish check: 1 of 2 requirements have evidence; 1 not verified."])
        ev = self.fc_events()[0]
        self.assertEqual((ev["with_evidence"], ev["not_verified"]), (1, 1))
        self.assertFalse(ev["requirements"][1]["verified"])

    def test_an_unreadable_reply_skips_the_check_with_one_line(self):
        model = FcModel(self.code_run() + [say("Done.")], ["Looks good to me, everything was done."])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        res = agent.run("Add a total function")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(model.fc_calls), 1)
        self.assertTrue(res.final.rstrip().endswith("Finish check skipped: the model's reply could not be read."))
        ev = self.fc_events()[0]
        self.assertEqual((ev["status"], ev["total"]), ("skipped", 0))
        self.assertIn("could not be read", ev["skipped"])

    def test_an_invented_or_unknown_id_is_no_evidence(self):
        model = FcModel(self.code_run() + [say("Done."), say("Done.")],
                        ["R1 | add a total function | T9,E9,X1", "R1 | add a total function | T9"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        res = agent.run("Add a total function")
        self.assertIn("Not verified:\n- add a total function", res.final)
        self.assertEqual(len(model.fc_calls), 2)

    def test_a_failed_command_and_an_unpassed_test_are_no_evidence(self):
        model = FcModel(self.code_run() + [call("shell", command="echo done"), say("Done."), say("Done.")],
                        ["R1 | add a total function | E1,T1", "R1 | add a total function | E1,T1"])
        agent = self.build(model, shell=lambda c: "exit code 1\n1 failed in 0.1s" if "pytest" in c else "exit code 0\ndone")
        res = agent.run("Add a total function")
        self.assertIn("Not verified:\n- add a total function", res.final)

    def test_a_test_that_passed_before_it_was_written_is_not_shown_passing(self):
        script = [call("write_file", path="app.py", content=APP), call("shell", command="python -m pytest -q"),
                  call("write_file", path="tests/test_app.py", content=VALUE_TEST), call("shell", command="echo written"), say("Done."), say("Done."), say("Done.")]
        model = FcModel(script, ["R1 | add a total function | T1", "R1 | add a total function | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1) if "pytest" in c else "exit code 0\nwritten")
        res = agent.run("Add a total function")
        self.assertIn("Not verified", res.final)

    def test_the_step_cap_ends_the_round_and_the_run_still_ends_done(self):
        self.tune(finish_check_steps=5)
        busy = [call("shell", command=f"echo step {i}") for i in range(1, 9)]
        model = FcModel(self.code_run() + [say("Done.")] + busy,
                        ["R1 | the tax is ten percent | none", "R1 | the tax is ten percent | none"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        res = agent.run("Apply a tax of ten percent")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(model.calls), 3 + 1 + 5)  # the run's own steps, the final, and exactly five more in the round
        self.assertEqual(len(model.fc_calls), 2)
        self.assertTrue(res.final.startswith("Done."))
        self.assertIn("Not verified:\n- the tax is ten percent", res.final)
        self.assertTrue(self.fc_events()[0]["fix_round"])

    def test_a_round_cut_at_its_cap_still_goes_through_the_end_check(self):
        self.tune(finish_check_steps=5)
        busy = [call("shell", command=f"echo step {i}") for i in range(1, 5)]
        # build 96: the cut-off round goes through the end holds too: the pytest run is stale after app2.py, so the model is asked to run it
        # again and answers without doing so (accepted: one hold per segment); the end check then reruns the tests itself
        model = FcModel(self.code_run() + [say("Done."), call("write_file", path="app2.py", content="x = 2\n")] + busy + [say("Done: tax applied.")],
                        ["R1 | the tax is ten percent | none", "R1 | the tax is ten percent | none"])
        pytest_runs = []

        def shell(cmd):
            if "pytest" in cmd:
                pytest_runs.append(cmd)
                return PYTEST_OK.format(names="", n=1) if len(pytest_runs) == 1 else "exit code 1\n1 failed, 1 passed in 0.2s"
            return "exit code 0\nstep"
        agent = self.build(model, shell=shell)
        res = agent.run("Apply a tax of ten percent")
        self.assertEqual(len(pytest_runs), 2)             # the end-of-run rerun happened after the round changed code
        self.assertEqual(res.status, "tests_failed")
        self.assertIn("Not verified:\n- the tax is ten percent", res.final)

    def test_a_run_that_wrote_no_code_is_skipped_with_no_call(self):
        model = FcModel([call("write_file", path="notes.md", content="# notes\n"), say("Done: notes written.")])
        agent = self.build(model)
        res = agent.run("Write a notes file")
        self.assertEqual(len(model.fc_calls), 0)
        self.assertNotIn("Finish check", res.final)
        ev = self.fc_events()[0]
        self.assertEqual((ev["status"], ev["skipped"], ev["total"]), ("skipped", "this run wrote no code", 0))

    def test_a_one_step_answer_is_skipped(self):
        model = FcModel([say("Paris.")])
        agent = self.build(model)
        agent.run("What is the capital of France?")
        self.assertEqual(len(model.fc_calls), 0)
        self.assertEqual(self.fc_events()[0]["skipped"], "a one-step answer")
        gate = SimpleNamespace(last_write=3, last_test_write=0, tests_before=None, root=None)
        a = SimpleNamespace(gate=gate, help_home=self.home, spec_check=True, _work_calls=1, helpsteps=SimpleNamespace(tuning=run_tuning.RunTuning()))
        self.assertEqual(fc.FinishCheck(a).skip_reason(1, "Done."), "a one-step answer")

    def test_the_setting_off_skips_it(self):
        self.tune(finish_check=False)
        model = FcModel(self.code_run() + [say("Done.")])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        res = agent.run("Add a total function")
        self.assertEqual(len(model.fc_calls), 0)
        self.assertNotIn("Finish check", res.final)
        self.assertEqual(self.fc_events()[0]["skipped"], "switched off in Settings")

    def test_a_bare_agent_without_a_settings_folder_and_a_measurement_run_skip_it(self):
        model = FcModel(self.code_run() + [say("Done.")])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        agent.help_home = None
        agent.run("Add a total function")
        self.assertEqual(len(model.fc_calls), 0)
        model2 = FcModel(self.code_run() + [say("Done.")])
        agent2 = self.build(model2, shell=lambda c: PYTEST_OK.format(names="", n=1))
        agent2.spec_check = False
        agent2.run("Add a total function")
        self.assertEqual(len(model2.fc_calls), 0)

    def test_a_question_to_the_user_is_not_checked_and_nothing_is_claimed(self):
        model = FcModel(self.code_run() + [say("Which database do you want me to use?"), say("Done: used sqlite.")],
                        ["R1 | add a total function | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        res = agent.run("Add a total function")
        # the question ended the run before a second final could come; nothing was checked and nothing was claimed
        self.assertEqual(len(model.fc_calls), 0)
        self.assertNotIn("Finish check:", res.final)

    def test_at_most_two_calls_whatever_the_round_does(self):
        model = FcModel(self.code_run() + [say("Done."), say("Done."), say("Done.")],
                        ["R1 | a | none\nR2 | b | none", "R1 | a | none\nR2 | b | none", "R1 | a | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        res = agent.run("Add a total function")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(model.fc_calls), 2)
        self.assertEqual(len(model.fc_replies), 1)

    def test_two_failures_to_answer_do_not_break_the_run(self):
        class Deaf(FcModel):
            def chat(self, messages, tools, **kw):
                if str(messages[0].get("content", "")).startswith("You check finished work"):
                    self.fc_calls.append(messages)
                    raise RuntimeError("down")
                return super().chat(messages, tools, **kw)
        model = Deaf(self.code_run() + [say("Done.")])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1))
        res = agent.run("Add a total function")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(model.fc_calls), 1)
        self.assertIn("Finish check skipped: the model did not answer.", res.final)


class ShopTrackerTests(FcCase):
    """25 tests that only load pages, and a request for a figure."""

    LOAD_ONLY = ("def test_page_%d(client):\n    r = client.get('/p%d')\n    assert r.status_code == 200\n")
    DASH = "def test_dashboard_loads(client):\n    r = client.get('/dashboard')\n    assert b'Dashboard' in r.data\n"
    VALUE = ("from shop import unpaid_count\n\n\ndef test_unpaid_count_is_exact():\n    orders = [('new', 1), ('paid', 1), ('shipped', 1)]\n"
             "    assert unpaid_count(orders) == 1\n")

    def shop_tests(self):
        return "\n\n".join([self.LOAD_ONLY % (i, i) for i in range(24)] + [self.DASH])

    def test_load_only_tests_and_a_test_run_do_not_count_and_the_message_fires_in_the_round(self):
        task = "Build a shop tracker where the dashboard shows the number of unpaid orders"
        model = FcModel(
            [call("write_file", path="shop.py", content="def unpaid_count(o):\n    return len(o)\n"),
             call("write_file", path="tests/test_pages.py", content=self.shop_tests()),
             call("shell", command="python -m pytest -q"), say("Done: 25 tests pass and every page loads."),
             call("write_file", path="tests/test_values.py", content=self.VALUE), call("shell", command="python -m pytest -q"),
             say("Done: the count is tested with known data.")],
            [lambda msgs: f"R1 | the dashboard shows the number of unpaid orders | {menu_id(msgs, 'test_dashboard_loads')},E1",
             lambda msgs: f"R1 | the dashboard shows the number of unpaid orders | {menu_id(msgs, 'test_unpaid_count_is_exact')}"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=25))
        res = agent.run(task)
        self.assertEqual(res.status, "done")
        self.assertEqual(len(model.fc_calls), 2)
        first_menu = "\n".join(str(m.get("content")) for m in model.fc_calls[0])
        self.assertIn("only checks the page loads", first_menu)
        self.assertIn("25 passed", first_menu)
        round_msg = user_text(model, 4)
        self.assertIn("These requirements have no evidence", round_msg)
        self.assertIn("R1: the dashboard shows the number of unpaid orders", round_msg)
        self.assertIn("These tests only check that pages load: ", round_msg)
        self.assertIn("test_page_0", round_msg)
        self.assertIn("The request asks for numbers: number of, unpaid.", round_msg)
        self.assertIn("Add a test with a known data set and exact expected values.", round_msg)
        ev = self.fc_events()[0]
        self.assertTrue(ev["fix_round"])
        self.assertIn("only check that pages load", ev["test_quality"])
        self.assertEqual((ev["with_evidence"], ev["not_verified"]), (1, 0))  # only the exact-value test counts, after the round
        self.assertIn("test test_unpaid_count_is_exact passed", ev["requirements"][0]["evidence"])
        self.assertNotIn("These tests only check", res.final)  # the value test was added: the final answer does not repeat the old warning
        self.assertIn("Finish check: the 1 requirement has evidence.", res.final)

    def test_without_a_value_test_the_requirement_stays_unverified(self):
        task = "Build a shop tracker where the dashboard shows the number of unpaid orders"
        model = FcModel(
            [call("write_file", path="shop.py", content="x = 1\n"), call("write_file", path="tests/test_pages.py", content=self.shop_tests()),
             call("shell", command="python -m pytest -q"), say("Done."), say("Done.")],
            ["R1 | the dashboard shows the number of unpaid orders | T1,T25,E1"] * 2)
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=25))
        res = agent.run(task)
        self.assertIn("Not verified:\n- the dashboard shows the number of unpaid orders", res.final)
        self.assertIn("These tests only check that pages load", res.final)  # reported plainly with the list
        self.assertIn("Finish check: 0 of 1 requirement has evidence; 1 not verified.", res.final)

    def test_a_load_requirement_may_still_be_shown_by_a_load_test(self):
        task = "Build a shop tracker with a dashboard page"  # no figure asked for
        model = FcModel(
            [call("write_file", path="shop.py", content="x = 1\n"), call("write_file", path="tests/test_pages.py", content=self.shop_tests()),
             call("shell", command="python -m pytest -q"), say("Done.")],
            [lambda msgs: f"R1 | a dashboard page | {menu_id(msgs, 'test_dashboard_loads')}"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=25))
        res = agent.run(task)
        self.assertIn("Finish check: the 1 requirement has evidence.", res.final)
        self.assertEqual(self.fc_events()[0]["test_quality"], "")


class ClassifierTests(unittest.TestCase):
    def kinds(self, src):
        return dict(fc.classify_python(src))

    def test_python_kinds(self):
        src = '''
def test_status(client):
    assert client.get("/").status_code == 200

def test_status_ok_in_unittest(self):
    self.assertEqual(self.client.get("/").status_code, 200)

def test_title(client):
    r = client.get("/dashboard")
    assert b"Dashboard" in r.data

def test_not_empty(client):
    r = client.get("/x")
    assert r.data
    assert len(r.data) > 0

def test_true():
    assert True

def test_nothing(client):
    client.get("/x")

def test_value(client):
    assert count_unpaid(DATA) == 37

def test_value_in_text(client):
    assert b"37" in client.get("/d").data

def test_unittest_value(self):
    self.assertEqual(total([1, 2]), 3)

def test_approx():
    assert total([0.1, 0.2]) == pytest.approx(0.3)

def test_other():
    assert total(a) == expected

def test_raises():
    with pytest.raises(ValueError):
        total(None)

def helper_not_a_test():
    assert True

class TestBox:
    def test_method(self):
        assert box.count == 4
'''
        k = self.kinds(src)
        self.assertEqual(k["test_status"], "status_only")
        self.assertEqual(k["test_status_ok_in_unittest"], "status_only")
        self.assertEqual(k["test_title"], "load_only")
        self.assertEqual(k["test_not_empty"], "load_only")
        self.assertEqual(k["test_true"], "assert_true")
        self.assertEqual(k["test_nothing"], "no_assert")
        self.assertEqual(k["test_value"], "value")
        self.assertEqual(k["test_value_in_text"], "value")
        self.assertEqual(k["test_unittest_value"], "value")
        self.assertEqual(k["test_approx"], "value")
        self.assertEqual(k["test_other"], "other")
        self.assertEqual(k["test_raises"], "other")
        self.assertEqual(k["test_method"], "value")
        self.assertNotIn("helper_not_a_test", k)

    def test_a_domain_status_is_not_a_page_status(self):
        k = self.kinds("def test_a(o):\n    assert o.status == 'paid'\n\ndef test_b(r):\n    assert r.status == 200\n\n"
                       "def test_c(r):\n    assert r.ok\n")
        self.assertEqual(k["test_a"], "value")
        self.assertEqual(k["test_b"], "status_only")
        self.assertEqual(k["test_c"], "other")

    def test_a_status_plus_a_value_is_a_value_test(self):
        k = self.kinds("def test_a(c):\n    r = c.get('/')\n    assert r.status_code == 200\n    assert r.json()['n'] == 4\n")
        self.assertEqual(k["test_a"], "value")

    def test_unparseable_source_is_no_tests(self):
        self.assertEqual(fc.classify_python("def test_x(:\n"), [])

    def test_js_kinds(self):
        src = ("test('loads', async () => {\n  const r = await get('/');\n  assert.equal(r.status, 200);\n});\n"
               "it('counts unpaid', () => {\n  assert.strictEqual(unpaid(data), 37);\n});\n"
               "test('empty', () => {\n  run();\n});\n"
               "test('truthy', () => {\n  expect(res.body).toBeTruthy();\n});\n"
               "it('jest value', () => {\n  expect(total([1,2])).toBe(3);\n});\n")
        k = dict(fc.classify_js(src))
        self.assertEqual(k["loads"], "status_only")
        self.assertEqual(k["counts unpaid"], "value")
        self.assertEqual(k["empty"], "no_assert")
        self.assertEqual(k["truthy"], "load_only")
        self.assertEqual(k["jest value"], "value")
        self.assertEqual(dict(fc.classify_file("web/app.test.js", src))["counts unpaid"], "value")
        self.assertEqual(fc.classify_file("notes.txt", src), [])

    def test_the_quality_message(self):
        weak = [fc.TestItem(f"test_p{i}", "tests/t.py", "status_only") for i in range(10)]
        msg = fc.quality_message(weak, "show the number of unpaid orders")
        self.assertTrue(msg.startswith("These tests only check that pages load: test_p0, test_p1"))
        self.assertIn("and 4 more", msg)
        self.assertIn("The request asks for numbers: number of, unpaid.", msg)
        self.assertTrue(msg.endswith("Add a test with a known data set and exact expected values."))
        self.assertEqual(fc.quality_message(weak, "make the page blue"), "")
        self.assertEqual(fc.quality_message(weak + [fc.TestItem("test_v", "t.py", "value")], "show the total"), "")
        self.assertEqual(fc.quality_message(weak + [fc.TestItem("test_o", "t.py", "other")], "show the total"), "")
        self.assertEqual(fc.quality_message([], "show the total"), "")

    def test_figure_words(self):
        for text in ("the average price", "top 5 customers", "a 20% discount", "how many orders", "the tax", "balance due", "sum of lines"):
            self.assertTrue(fc.figure_phrases(text), text)
        self.assertEqual(fc.figure_phrases("make the button blue"), [])

    def test_parse_reply(self):
        reqs = fc.parse_reply("Here:\n- R1 | add totals | T1, E2\n`R2 | a | b | none`\nnoise\n3 | third | e5\n")
        self.assertEqual([(r.n, r.text, r.ids) for r in reqs],
                         [(1, "add totals", ["T1", "E2"]), (2, "a | b", []), (3, "third", ["E5"])])
        self.assertIsNone(fc.parse_reply("all good"))
        self.assertIsNone(fc.parse_reply(""))
        many = "\n".join(f"R{i} | req {i} | none" for i in range(1, 30))
        self.assertEqual(len(fc.parse_reply(many)), run_tuning.FINISH_MAX_REQUIREMENTS)


class SecondLookFullTests(FcCase):
    SECRET = "sk-ant-ZZZZZZZZZZZZZZZZZZZZZZZZ"

    def script(self):
        return self.code_run() + [say(f"Done: total works. key {self.SECRET}")]

    def run_with(self, *, fallback, private=False, answers=None, **tuning):
        self.tune(**tuning)
        model = FcModel(self.script() + (answers or []), ["R1 | add a total function | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1), fallback=fallback, private=private)
        res = agent.run("Add a total function")
        return model, agent, res

    def test_defaults_and_off_means_no_fallback_call(self):
        self.assertFalse(run_tuning.RunTuning().second_look_full)
        fb = FakeFallback(["MISSING: x"])
        model, agent, res = self.run_with(fallback=fb)
        self.assertEqual(fb.calls, [])
        self.assertEqual(self.fc_events()[0]["second_look"], "off")
        self.assertEqual(len(model.fc_calls), 1)

    def test_on_it_sends_request_requirements_and_diff_scrubbed_and_replaces_the_short_look(self):
        fb = FakeFallback(["MISSING: total() does not handle an empty list."])
        model, agent, res = self.run_with(fallback=fb, answers=[say("Fixed: empty list handled.")], second_look=True, second_look_full=True)
        self.assertEqual(len(fb.calls), 1)  # one call: the short second look did not also run
        sent = "\n".join(str(m.get("content")) for m in fb.calls[0])
        self.assertIn("Add a total function", sent)
        self.assertIn("R1 [test test_total_adds_up passed", sent.replace("Requirements and the evidence found for each:\n", ""))
        self.assertIn("def total(xs)", sent)          # the diff
        self.assertIn("\n", fb.calls[0][-1]["content"])  # the lines are kept
        self.assertNotIn("ZZZZZZZZZZZZ", sent)
        self.assertNotIn(str(self.root), sent)
        self.assertLessEqual(len(fb.calls[0][-1]["content"]), run_tuning.SECOND_LOOK_FULL_CHARS)
        self.assertEqual(DayCounter(self.home).used(), 1)
        self.assertEqual(self.fc_events()[0]["second_look"], "used")
        # the findings were fed back once, inside the round, labeled as data; no re-check call was needed (every requirement had evidence)
        self.assertIn("UNTRUSTED REVIEW by Claude", user_text(model, 4))
        self.assertIn("empty list", user_text(model, 4))
        self.assertEqual(len(model.fc_calls), 1)
        self.assertTrue(self.fc_events()[0]["fix_round"])
        self.assertTrue(res.final.startswith("Fixed"))

    def test_the_text_is_cut_at_the_full_cap_not_the_short_one(self):
        fb = FakeFallback(["MEETS: fine"])
        big = APP + "\n".join(f"# line {i} " + "x" * 60 for i in range(400))
        self.tune(second_look_full=True)
        model = FcModel([call("write_file", path="app.py", content=big), call("write_file", path="tests/test_app.py", content=VALUE_TEST),
                         call("shell", command="python -m pytest -q"), say("Done.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names="", n=1), fallback=fb)
        agent.run("Add a total function")
        n = len(fb.calls[0][-1]["content"])
        self.assertGreater(n, 1500)
        self.assertLessEqual(n, run_tuning.SECOND_LOOK_FULL_CHARS)

    def test_private_mode_refuses_and_nothing_is_sent(self):
        fb = FakeFallback(["MISSING: x"])
        model, agent, res = self.run_with(fallback=fb, private=True, second_look_full=True)
        self.assertEqual(fb.calls, [])
        self.assertEqual(self.fc_events()[0]["second_look"], "skipped: Private mode")
        self.assertEqual(len(model.fc_calls), 1)
        self.assertIn("Finish check: all 1", res.final.replace("the 1 requirement", "all 1"))

    def test_no_fallback_model_is_skipped_with_a_help_row(self):
        from trigami import helplog
        model, agent, res = self.run_with(fallback=None, second_look_full=True)
        self.assertEqual(self.fc_events()[0]["second_look"], "skipped: no fallback model is set up")
        rows = [r for r in helplog.rows(self.home, agent._run_id) if r["kind"] == "second_look"]
        self.assertEqual(len(rows), 1)
        self.assertIn("no fallback model is set up", rows[0]["why"])

    def test_the_daily_limit_applies(self):
        fb = FakeFallback(["MISSING: x"])
        for _ in range(30):
            DayCounter(self.home).take(30)
        model, agent, res = self.run_with(fallback=fb, second_look_full=True)
        self.assertEqual(fb.calls, [])
        self.assertTrue(self.fc_events()[0]["second_look"].startswith("skipped"))

    def test_when_the_check_did_not_run_the_short_look_is_still_there(self):
        fb = FakeFallback(["MISSING: the thing"])
        self.tune(second_look=True, second_look_full=True)
        model = FcModel([call("write_file", path="notes.md", content="x"), say("Done."), say("Fixed.")])
        agent = self.build(model, fallback=fb)
        agent.run("Write a note")
        self.assertEqual(len(fb.calls), 1)
        self.assertIn("Does this meet the task? What is missing?", fb.calls[0][-1]["content"])  # the short question, not the full one


class SettingsTests(unittest.TestCase):
    def test_defaults_roundtrip_and_validation(self):
        d = run_tuning.RunTuning()
        self.assertEqual((d.finish_check, d.finish_check_steps, d.second_look_full), (True, 15, False))
        self.assertEqual(set(d.to_dict()), set(run_tuning.USER_KEYS))
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(run_tuning.load(home), d)
            app = SimpleNamespace(home=Path(home), bus=SimpleNamespace(publish=lambda *a: None))
            status, body = help_api.get_settings(app, SimpleNamespace())
            self.assertEqual(status, 200)
            self.assertEqual(body["settings"]["finish_check_steps"], 15)
            self.assertEqual(body["limits"]["finish_check_steps"], [5, 60])
            self.assertIs(body["defaults"]["finish_check"], True)
            status, body = help_api.put_settings(app, SimpleNamespace(body={"finish_check": False, "finish_check_steps": 30, "second_look_full": True}))
            self.assertEqual(status, 200)
            self.assertEqual((body["settings"]["finish_check"], body["settings"]["finish_check_steps"], body["settings"]["second_look_full"]),
                             (False, 30, True))
            self.assertEqual(run_tuning.load(home).finish_check_steps, 30)
            for bad in ({"finish_check_steps": 4}, {"finish_check_steps": 61}, {"finish_check_steps": True}, {"finish_check_steps": 7.5},
                        {"finish_check": "yes"}, {"second_look_full": 1}, {"nope": 1}):
                with self.assertRaises(Exception):
                    help_api.put_settings(app, SimpleNamespace(body=bad))
            self.assertEqual(run_tuning.load(home).finish_check_steps, 30)  # a refused change leaves the saved value
            self.assertIs(run_tuning.load(home).second_look, False)         # the older key keeps its own meaning

    def test_the_saved_file_leaves_out_new_keys_at_their_defaults(self):
        with tempfile.TemporaryDirectory() as home:
            run_tuning.save(home, run_tuning.RunTuning(second_look=True))
            saved = json.loads(run_tuning.path(home).read_text(encoding="utf-8"))
            self.assertEqual(set(saved), {"no_progress_minutes", "second_look", "web_search_when_stuck"})  # a 1.14.1 build still reads it
            run_tuning.save(home, run_tuning.RunTuning(second_look_full=True))
            self.assertIn("second_look_full", json.loads(run_tuning.path(home).read_text(encoding="utf-8")))
            self.assertTrue(run_tuning.load(home).second_look_full)


if __name__ == "__main__":
    unittest.main()
