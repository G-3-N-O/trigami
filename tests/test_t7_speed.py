"""2.0.0 speed track (T7): the thinking budget follows the last step, the optional tool groups are sent only when a run needs them, and
the goldfish reader and the review pass ride in the finish check's one call. Scripted fake models only: no engine, no network."""

import dataclasses
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import finishcheck as fc
from trigami import goldfish, reasoning, textmode, toolgroups
from trigami import review as review_mod
from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.executor import Executor
from trigami.gate import Gate
from trigami.policy import Policy
from trigami.providers import AssistantTurn
from trigami.tools import Toolbox, ToolSpec

from .gate_helpers import GateCase, call, plan_done, plan_set, say
from .test_build43_cache import CappingProvider


# ---- 1. thinking budget ---------------------------------------------------------------------------------------------------------
class StepCapRuleTests(GateCase):
    def test_the_rule(self):
        self.assertIsNone(reasoning.step_cap(1, False))
        self.assertIsNone(reasoning.step_cap(1, True))
        self.assertEqual(reasoning.step_cap(5, True), reasoning.FAILED_STEP_CAP)
        self.assertEqual(reasoning.step_cap(5, False), reasoning.TOOL_STEP_CAP)
        self.assertEqual(reasoning.step_cap(5, False, 512), 512)
        self.assertIsNone(reasoning.step_cap(5, False, None))  # the cap switched off
        self.assertIsNone(reasoning.step_cap(5, True, None))
        # Medium keeps its whole budget after a failure; High is held to the Medium budget
        self.assertEqual(reasoning.plan("budget_tokens", "medium", 4096, None, reasoning.FAILED_STEP_CAP).budget, 4096)
        self.assertEqual(reasoning.plan("budget_tokens", "high", 4096, None, reasoning.FAILED_STEP_CAP).budget, 4096)

    def test_a_failed_call_gives_the_next_step_the_full_budget_and_a_good_one_the_small_cap(self):
        prov = CappingProvider(call("read_file", path="a.txt"), call("read_file", path="missing.txt"),
                               call("read_file", path="a.txt"), say("done"))
        self.agent(prov).run("read a.txt")
        self.assertEqual(prov.caps, [None, reasoning.TOOL_STEP_CAP, reasoning.FAILED_STEP_CAP, reasoning.TOOL_STEP_CAP])

    def test_a_nonzero_exit_counts_as_a_failure(self):
        a = self.agent(CappingProvider())
        self.assertTrue(a._result_failed("ok", "exit code 1\nboom"))
        self.assertTrue(a._result_failed("ok", "error: no such file"))
        self.assertTrue(a._result_failed("denied", "no"))
        self.assertFalse(a._result_failed("ok", "exit code 0\nfine"))

    def test_a_malformed_reply_counts_as_a_failure(self):
        a = self.agent(CappingProvider())
        a._cur_step = 3
        a._attempt("malformed")
        self.assertTrue(a._step_failed)
        a.provider = SimpleNamespace(set_thinking_cap=lambda cap: setattr(a, "_cap", cap),
                                     reasoning_plan=lambda: reasoning.plan("budget_tokens", "medium", 4096, None))
        a._set_thinking_cap(4)
        self.assertEqual(a._cap, reasoning.FAILED_STEP_CAP)
        self.assertFalse(a._step_failed)  # read once and cleared
        a._set_thinking_cap(5)
        self.assertEqual(a._cap, reasoning.TOOL_STEP_CAP)


# ---- 2. per-run tool list -------------------------------------------------------------------------------------------------------
def _spec(name):
    return ToolSpec(name, f"the {name} tool", {"type": "object", "properties": {"x": {"type": "string", "description": "x"}}}, lambda a: "ok")


SPECS = {n: _spec(n) for n in ("read_file", "shell", "make_spreadsheet", "make_document", "make_slides", "view_document", "view_page",
                               "graph_files_list", "mail_search", "remote_run")}


class ToolGroupTests(GateCase):
    def test_groups(self):
        self.assertEqual(toolgroups.group_of("make_slides"), "office")
        self.assertEqual(toolgroups.group_of("view_page"), "pages")
        self.assertEqual(toolgroups.group_of("graph_file_upload"), "graph")
        self.assertEqual(toolgroups.group_of("calendar_create"), "graph")
        self.assertEqual(toolgroups.group_of("remote_job_start"), "remote")
        self.assertIsNone(toolgroups.group_of("shell"))
        self.assertIsNone(toolgroups.group_of("browse"))

    def test_a_plain_coding_task_leaves_every_optional_group_out(self):
        skip = toolgroups.decide(SPECS, "The unit tests in test_pager.py fail. Fix pager.py and report the exact result.")
        self.assertEqual(skip, {"make_spreadsheet", "make_document", "make_slides", "view_document", "view_page", "graph_files_list",
                                "mail_search", "remote_run"})

    def test_each_group_comes_in_when_the_task_points_at_it(self):
        self.assertNotIn("make_spreadsheet", toolgroups.decide(SPECS, "Make an Excel workbook of the sales"))
        self.assertNotIn("view_document", toolgroups.decide(SPECS, "Turn notes.md into report.pdf"))
        self.assertNotIn("view_page", toolgroups.decide(SPECS, "Build a tip calculator web page with index.html"))
        self.assertNotIn("mail_search", toolgroups.decide(SPECS, "Find the email from Dana about the invoice"))
        self.assertNotIn("graph_files_list", toolgroups.decide(SPECS, "List my OneDrive folder"))
        self.assertNotIn("remote_run", toolgroups.decide(SPECS, "Check the disk space on the server"))

    def test_a_machine_named_in_the_task_brings_the_remote_tools(self):
        spec = ToolSpec("remote_run", "run", {"type": "object", "properties": {
            "host": {"type": "string", "description": "the machine's name, one of: BUILDBOX (Windows), pi4 (Linux/Mac)"}}}, lambda a: "ok")
        self.assertNotIn("remote_run", toolgroups.decide({"remote_run": spec}, "run the tests on buildbox"))
        self.assertIn("remote_run", toolgroups.decide({"remote_run": spec}, "run the tests here"))

    def test_a_job_keeps_everything(self):
        self.assertEqual(toolgroups.decide(SPECS, "fix pager.py", all_groups=True), frozenset())

    def test_the_view_keeps_the_sorted_order_and_drops_only_the_skipped(self):
        tb = SimpleNamespace(specs=dict(SPECS), schemas=lambda: [SPECS[n].schema() for n in sorted(SPECS)])
        v = toolgroups.view(tb, frozenset({"view_page"}))
        names = [s["function"]["name"] if "function" in s else s.get("name") for s in v.schemas()]
        self.assertNotIn("view_page", json.dumps(v.schemas()))
        self.assertEqual(len(names), len(SPECS) - 1)
        self.assertNotIn("view_page", textmode.system_prompt(v))
        self.assertIs(toolgroups.view(tb, frozenset()), tb)

    def test_the_agent_sends_a_fixed_smaller_list_and_a_left_out_tool_still_runs(self):
        tb = Toolbox(self.root, trust_env=False)
        sent: list = []

        class P:
            def __init__(self):
                self.turns = [call("read_file", path="a.txt"), call("read_file", path="a.txt"), say("done")]

            def chat(self, messages, tools, **kw):
                sent.append((json.dumps(tools), messages[0]["content"]))
                return self.turns.pop(0)
        executor = Executor(Policy(self.root), tb, lambda *a: True, audit=AuditLog(self.audit_path))
        agent = Agent(P(), executor, tool_mode="native", on_event=lambda k, d: self.events.append((k, d)))
        agent.run("read a.txt and say what it holds")
        self.assertEqual(len({t for t, _ in sent}), 1)  # one list for the whole run: the prompt cache stays whole
        if "view_page" in tb.specs:
            self.assertNotIn('"view_page"', sent[0][0])
            self.assertNotIn("use view_page", sent[0][1])
            self.assertTrue(any(k == "tool_groups" for k, _ in self.events))

    def test_the_switch_off_sends_every_tool(self):
        tb = SimpleNamespace(specs=dict(SPECS))
        agent = Agent.__new__(Agent)
        agent.executor, agent.is_job, agent.tool_groups = SimpleNamespace(toolbox=tb), False, False
        agent._emit = lambda *a: None
        self.assertEqual(agent._decide_tools("fix pager.py"), frozenset())
        agent.tool_groups = True
        self.assertIn("view_page", agent._decide_tools("fix pager.py"))
        agent.is_job = True
        self.assertEqual(agent._decide_tools("fix pager.py"), frozenset())


# ---- 3. one evidence check ------------------------------------------------------------------------------------------------------
TASK = ("Write total.py with a function total(xs).\n"
        "- It must return 0 for an empty list.\n"
        "- It must skip None values.\n"
        "- It must round the result to 2 decimals.")
NL = chr(10)
APP = "def total(xs):\n    return round(sum(x for x in xs if x is not None), 2)\n"
TEST = "from total import total\n\n\ndef test_total():\n    assert total([1, None, 2.555]) == 3.56\n"


class Model:
    """Answers the finish check, the goldfish reader and the reviewer by their system text; every other call takes the next scripted turn."""

    def __init__(self, script, checks=()):
        self.script, self.checks = list(script), list(checks)
        self.kinds: list[str] = []
        self.check_msgs: list[list[dict]] = []

    def chat(self, messages, tools, **kw):
        head = str(messages[0].get("content", "")) if messages else ""
        if head.startswith(goldfish.SYSTEM[:60]):
            self.kinds.append("goldfish")
            return say("ALL MET")
        if head.startswith(review_mod.REVIEW_SYSTEM[:40]):
            self.kinds.append("review")
            return say("PASS")
        if head.startswith(fc.SYSTEM[:60]) or head.startswith(fc.RECHECK_SYSTEM[:60]):
            self.kinds.append("finish_check")
            self.check_msgs.append(list(messages))
            r = self.checks.pop(0)
            return say(r(messages) if callable(r) else r)
        self.kinds.append("main")
        self.last = list(messages)
        if not self.script:
            raise AssertionError("script ran out; kinds=%s; last user=%s" % (self.kinds, [m.get("content") for m in messages if m.get("role") == "user"][-1:]))
        return self.script.pop(0)

    def close(self):
        pass


class EvidenceCheckTests(GateCase):
    """The checks of a run that is not green. How a green run is checked is in test_greenrun.py."""

    def setUp(self):
        super().setUp()
        not_green = mock.patch("trigami.greenrun.GreenRun._why_not", return_value="not green")
        not_green.start()
        self.addCleanup(not_green.stop)
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        self.home = Path(self._home.name)

    def build(self, model, **kw):
        tb = Toolbox(self.root, trust_env=False)
        tb.specs["shell"] = dataclasses.replace(tb.specs["shell"], func=lambda a: "exit code 0\ntests/test_total.py::test_total PASSED\n1 passed in 0.4s")
        executor = Executor(Policy(self.root), tb, lambda *a: True, audit=AuditLog(self.audit_path))
        agent = Agent(model, executor, tool_mode="native", on_event=lambda k, d: self.events.append((k, d)), gate=Gate(self.root),
                      review=True, light_checks=False, **{"max_steps": 40, "stall_steps": 50, **kw})
        agent.help_home = self.home
        return agent

    def work(self):
        return [plan_set("write total.py", "test it"), call("write_file", path="total.py", content=APP), plan_done(1),
                call("write_file", path="tests/test_total.py", content=TEST), call("shell", command="python -m pytest -q"), plan_done(2)]

    def test_the_review_rides_in_the_check_and_the_reader_keeps_its_own_call(self):
        model = Model(self.work() + [say("Done: total.py works and is tested.")],
                      ["R1 | total of a list | T1\nR2 | 0 for an empty list | T1\nR3 | skip None | T1\nR4 | round to 2 decimals | T1"])
        res = self.build(model).run(TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual([k for k in model.kinds if k != "main"], ["goldfish", "finish_check"])  # before 2.0.0: goldfish, review, finish check
        sys_text = model.check_msgs[0][0]["content"]
        self.assertIn("STEP N:", sys_text)
        self.assertNotIn("GAP:", sys_text)  # MERGE_GOLDFISH is off: the fresh reader asks its own question
        user = model.check_msgs[0][1]["content"]
        self.assertIn('<file path="total.py">', user)
        self.assertIn("[x] 1. write total.py", user)
        self.assertIn("<evidence_menu>", user)

    def test_a_step_goes_back_in_the_one_round(self):
        first = NL.join(["R1 | total of a list | T1", "R2 | round to 2 decimals | T1", "STEP 2: the test does not cover an empty list"])
        again = NL.join(["R1 | total of a list | T1", "R2 | round to 2 decimals | T1"])
        model = Model(self.work() + [say("Done."), call("shell", command="python -m pytest -q"), plan_done(2), say("Done, checked the empty list.")],
                      [first, again])
        agent = self.build(model)
        res = agent.run(TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual([k for k in model.kinds if k != "main"], ["goldfish", "finish_check"])  # all had evidence after the round: no re-check
        sent = NL.join(str(m.get("content")) for m in model.last if m.get("role") == "user")
        self.assertIn("step 2: the test does not cover an empty list", sent)
        self.assertEqual(agent.review_cycles, 1)
        notes = [json.loads(ln) for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertTrue(any("review_fail" in json.dumps(r) for r in notes))

    def test_with_the_reader_merged_too_a_gap_goes_back_in_the_same_round(self):
        first = NL.join(["R1 | total of a list | T1", "R2 | round to 2 decimals | T1", "GAP: return 0 for an empty list | CHECK: total([]) gives 0"])
        again = NL.join(["R1 | total of a list | T1", "R2 | round to 2 decimals | T1"])
        model = Model(self.work() + [say("Done."), call("shell", command="python -m pytest -q"), say("Done, checked the empty list.")],
                      [first, again])
        with mock.patch("trigami.agent.MERGE_GOLDFISH", True):
            agent = self.build(model)
            res = agent.run(TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual([k for k in model.kinds if k != "main"], ["finish_check"])
        self.assertIn("GAP:", model.check_msgs[0][0]["content"])
        sent = NL.join(str(m.get("content")) for m in model.last if m.get("role") == "user")
        self.assertIn("return 0 for an empty list | CHECK: total([]) gives 0", sent)
        self.assertTrue(agent.goldfish_done)
        self.assertEqual(agent.extra_turns_used, 1)

    def test_report_wording_gaps_are_still_filtered(self):
        reply = ("R1 | total | T1\nGAP: the final report must mention the rounding | CHECK: read it\n"
                 "GAP: skip None | CHECK: total([None]) gives 0")
        self.assertEqual(list(goldfish.filter_gaps(goldfish.parse_gaps(reply))), ["skip None | CHECK: total([None]) gives 0"])
        self.assertEqual(fc.parse_reply(reply)[0].text, "total")  # GAP lines are not read as requirements
        self.assertEqual(fc.parse_steps("R1 | x | T1\nSTEP 2: not done\nSTEP 9: made up", 3), {2: "not done"})

    def test_without_the_finish_check_the_old_checks_still_run(self):
        from trigami import run_tuning
        run_tuning.save(self.home, run_tuning.RunTuning(finish_check=False))
        model = Model(self.work() + [say("Done.")], [])
        res = self.build(model).run(TASK)
        self.assertEqual(res.status, "done")
        self.assertEqual([k for k in model.kinds if k != "main"], ["goldfish", "review"])

    def test_the_merged_system_text_is_the_plain_one_when_nothing_rides_along(self):
        self.assertEqual(fc.merged_system(False, False), fc.SYSTEM)
        self.assertTrue(fc.merged_system(True, True).startswith(fc.SYSTEM))
