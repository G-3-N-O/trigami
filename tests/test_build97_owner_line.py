"""Build 97: every hold and every send-back of a final answer carries the same owner line (`gate.OWNER_LINE`, added by `gate.owner_note`), once.

Each test drives one kind of send-back through the real Agent loop (scripted model, no network) and checks that the exact constant appears exactly
once in the message the model was sent, and that two user messages never follow each other. Also: the helper, the stated test count parser,
the end note wording, the judge's report-before-test rule, and the card's "and N more not verified" line."""

from __future__ import annotations

import types
import unittest
from unittest import mock

from trigami import gate as gate_mod
from trigami import runcard
from trigami.agent import QUIET_END_NUDGE, VERIFY_NUDGE, Agent
from trigami.evidence import stated_test_count
from trigami.finishcheck import FinishCheck, Req
from trigami.gate import OWNER_LINE, Gate, owner_note
from trigami.growth import EvidenceJudge
from trigami.helpsteps import HelpSteps
from trigami.review import Verdict

from .gate_helpers import GateCase, ScriptProvider, call, plan_done, plan_set, say
from .test_build87_end import End as TargetEnd
from .test_build87_end import GRADE, grade, script as script87
from .test_build88_end import NARROW, PASS_19, FAIL_4, PLAIN_TASK, EndCase, code
from .test_build88_end import script as script88
from .test_build94_stale_check import FAIL_146, PASS_148, STOCK_CMD, StaleCase, sh, wf
from .test_build95_stale_report import NPM, PASS_91, TASK as REPORT_TASK, ReportCase
from .test_build97_end_room import PL3, PL3_ROUND_CAP, PL3_STALE_SCRIPT, Replay97, busy


def user_texts(calls) -> list[str]:
    """Every distinct user message the model was sent, in order of first appearance."""
    return list(dict.fromkeys(str(m.get("content")) for c in calls for m in c if m.get("role") == "user"))


def calls_of(model_or_provider) -> list[list[dict]]:
    got = getattr(model_or_provider, "calls", [])
    return [c[0] if isinstance(c, tuple) else c for c in got]


class OwnerLineMixin:
    def assert_once(self, texts: list[str], marker: str) -> None:
        found = [t for t in texts if marker in t]
        self.assertTrue(found, f"no message with {marker!r}: {[t[:60] for t in texts]}")
        for t in found:
            self.assertEqual(t.count(OWNER_LINE), 1, t[-400:])

    def assert_no_double_user(self, calls) -> None:
        for msgs in calls:
            roles = [m.get("role") for m in msgs]
            for a, b in zip(roles, roles[1:]):
                self.assertFalse(a == b == "user", roles)


class HelperTests(unittest.TestCase):
    def test_owner_note_appends_once(self):
        self.assertEqual(owner_note("Fix it."), "Fix it.\n\n" + OWNER_LINE)
        self.assertEqual(owner_note(owner_note("Fix it.")), "Fix it.\n\n" + OWNER_LINE)
        self.assertEqual(owner_note("Fix it.\n"), "Fix it.\n\n" + OWNER_LINE)

    def test_the_text(self):
        self.assertEqual(OWNER_LINE, "Your next answer goes straight to the person who asked, who does not see this note: start with the result of "
                                     "their request, not a reply to this note, and make every number in it and in any report match your last test run.")


class GateSendBacks(GateCase, OwnerLineMixin):
    def test_open_steps(self):
        p = ScriptProvider(plan_set("Create x.txt", "Report what is in a.txt"), call("write_file", path="x.txt", content="hi"), plan_done(1),
                           say("All finished."), call("read_file", path="a.txt"), plan_done(2), say("a.txt says hello from a."))
        res = self.agent(p, gate=Gate()).run("create x.txt and report a.txt")
        self.assertEqual(res.status, "done")
        self.assert_once(user_texts(calls_of(p)), "these plan steps are not done")
        self.assert_no_double_user(calls_of(p))

    def test_failed_shell(self):
        p = ScriptProvider(call("shell", command="exit 3"), say("All good."), call("shell", command="echo fixed"), say("It works now."))
        self.agent(p, gate=Gate()).run("run the script")
        self.assert_once(user_texts(calls_of(p)), "the last command you ran failed")

    def test_page_check_and_stale_build_are_held_by_the_same_site(self):
        # final_problem's other kinds (page_check, stale_build) are sent through the same call as open_steps and failed_shell; here each message
        # as the gate builds it gets the line exactly once from the helper the agent applies there
        g = Gate()
        g.page_checks["a.html"] = (False, "a script error")
        kind, msg = g.final_problem()
        self.assertEqual(kind, "page_check")
        self.assertEqual(owner_note(msg).count(OWNER_LINE), 1)
        self.assertEqual(owner_note(gate_mod.GATE_STALE_BUILD.format(build="build")).count(OWNER_LINE), 1)

    def test_verify_nudge(self):
        p = ScriptProvider(call("write_file", path="x.py", content="print(1)\n"), say("Done."), call("shell", command="python x.py"), say("Ran it."))
        self.agent(p).run("write x.py")
        texts = user_texts(calls_of(p))
        self.assert_once(texts, VERIFY_NUDGE)
        self.assert_no_double_user(calls_of(p))

    def test_quiet_end_nudge(self):
        p = ScriptProvider(say(""), say("Done: nothing to do."))
        self.agent(p).run("say hello")
        self.assert_once(user_texts(calls_of(p)), QUIET_END_NUDGE)

    def test_second_look(self):
        p = ScriptProvider(call("write_file", path="x.txt", content="hi"), say("Done."), say("Done again."))
        with mock.patch.object(HelpSteps, "second_look", side_effect=["The fallback model took a look: x.txt may be missing a heading.", ""]):
            self.agent(p, gate=Gate()).run("create x.txt")
        self.assert_once(user_texts(calls_of(p)), "may be missing a heading")

    def test_review_pass_send_back(self):
        p = ScriptProvider(plan_set("Create x.txt"), call("write_file", path="x.txt", content="hi"), plan_done(1), say("Done."),
                           call("write_file", path="x.txt", content="hello"), say("Fixed."), say("Fixed."), say("Fixed."), say("Fixed."))
        with mock.patch("trigami.agent.review_mod.collect_diff", return_value="+hi\n"), \
                mock.patch("trigami.agent.review_mod.run_review", side_effect=[(Verdict("fail", {1: "x.txt must say hello"}, "FAIL"), None),
                                                                              (Verdict("pass"), None)]):
            agent = self.agent(p, gate=Gate(), review=True)
            agent.light_checks = False
            agent.run("create x.txt that says hello")
        self.assert_once(user_texts(calls_of(p)), "A reviewer checked your work")


class StaleSendBacks(StaleCase, OwnerLineMixin):
    def test_stale_check_and_the_failed_rerun(self):
        self.run_it([wf("test_stockroom.py"), sh(STOCK_CMD), wf("test_stockroom.py", "x = 2\n"), say("Done."), sh(STOCK_CMD), say("Done anyway."),
                     say("Done anyway, really.")], [PASS_148, FAIL_146])
        texts = user_texts(self.model.calls)
        self.assert_once(texts, "Files changed after you last ran")
        self.assert_once(texts, "reports failures")
        self.assert_no_double_user(self.model.calls)


class StaleReportSendBack(ReportCase, OwnerLineMixin):
    def test_stale_report(self):
        self.run_it([wf("test/cli.test.ts"), wf("REPORT.md", "# 89\n"), sh(NPM), say("one"), wf("REPORT.md", "# 91\n"), say("two")], [PASS_91], task=REPORT_TASK)
        self.assert_once(user_texts(self.model.calls), "was written before your last run of")


class EndTestsSendBack(EndCase, OwnerLineMixin):
    def test_end_tests_hold(self):
        agent = self.make(script88(code(), call("shell", command=NARROW), code("x = 1\n\n"), say("Done."), code("x = 2\n"), call("shell", command=NARROW),
                                   say("Fixed it.")), [PASS_19, FAIL_4, PASS_19])
        res = self.run_agent(agent, PLAIN_TASK)
        self.assertEqual(res.status, "done", res.final[:300])
        self.assert_once(user_texts(self.model.calls), "The project's tests fail")
        self.assert_no_double_user(self.model.calls)


class TargetSendBacks(TargetEnd, OwnerLineMixin):
    def test_target_hold(self):
        agent = self.make(script87(grade(), say("All finished, it works."), grade(), say("Now it passes.")), scores=(97.0, 98.6))
        self.run_agent(agent, "Write grade.py and keep running grade.py until at least 98% pass.")
        self.assert_once(user_texts(self.model.calls), "Target not met")

    def test_size_unseen_line(self):
        agent = self.make(script87(call("write_file", path="s.py", content="x"), say("Done."), say("Done again.")))
        self.run_agent(agent, "Write a speed test with 100,000 rows.")
        self.assert_once(user_texts(self.model.calls), "no run at that size")


class ReplaySendBacks(Replay97, OwnerLineMixin):
    """PocketLedger 3 through the real loop: the goldfish gaps, the finish check's round message, the run-what-you-built nudge (if any) and the
    stale check hold each carry the line once."""

    def test_goldfish_finish_check_and_stale_check(self):
        first_look = len(PL3["pre"]) + len(PL3["mid"]) + 2
        self.replay("pocketledger3", PL3, busy(PL3_ROUND_CAP - len(PL3["round"]) + 12), cap=PL3_ROUND_CAP, max_steps=first_look + 10)
        texts = user_texts(self.model.calls)
        self.assert_once(texts, "A separate reader")
        self.assertIn("If a note is wrong, leave the code as it is.", [t for t in texts if "A separate reader" in t][0])
        self.assertNotIn("who never saw these notes", "\n".join(texts))
        self.assert_once(texts, "Finish check: a check of your work")
        self.assert_once(texts, "Files changed after you last ran")
        self.assert_no_double_user(self.model.calls)


class HoldRoomTests(unittest.TestCase):
    def fake(self, max_steps=10):
        fake = types.SimpleNamespace(max_steps=max_steps, _hold_cap=None, _tracker=types.SimpleNamespace(max_steps=max_steps), grow_mode="on",
                                     extend_budget=True, _judge=object())
        fake._in_hold_overrun = lambda: Agent._in_hold_overrun(fake)
        return fake

    def test_the_limit_rises_to_step_plus_three_once(self):
        f = self.fake()
        self.assertTrue(Agent._hold_room(f, 5), "room enough: nothing changes")
        self.assertEqual((f.max_steps, f._hold_cap), (10, None))
        self.assertTrue(Agent._hold_room(f, 9))
        self.assertEqual((f.max_steps, f._tracker.max_steps, f._hold_cap), (12, 12, 12))
        self.assertTrue(f._in_hold_overrun())
        self.assertFalse(Agent._hold_room(f, 11), "the one overrun is used")
        self.assertEqual(f.max_steps, 12)

    def test_nothing_raises_the_limit_while_it_sits_in_the_overrun(self):
        f = self.fake()
        Agent._hold_room(f, 10)
        self.assertEqual(f.max_steps, 13)
        self.assertFalse(Agent._maybe_extend(f, object(), 11))
        self.assertIsNone(Agent._help_extension(f, object(), 14))
        self.assertEqual(f.max_steps, 13)
        f.max_steps = 20  # something else raised it past the overrun (the goldfish room, say): the guard ends
        self.assertFalse(f._in_hold_overrun())


class StatedCountTests(unittest.TestCase):
    def test_gradle_states_none(self):
        self.assertEqual(stated_test_count("exit code 0\n> Task :app:testDebugUnitTest\n\nBUILD SUCCESSFUL in 41s\n42 actionable tasks: 6 executed"), (None, None))

    def test_tap(self):
        self.assertEqual(stated_test_count("exit code 0\n# tests 91\n# pass 91\n# fail 0"), (91, 91))
        self.assertEqual(stated_test_count("# tests 91\n# pass 89\n# fail 2"), (89, 91))

    def test_node_spec_reporter(self):
        self.assertEqual(stated_test_count("ℹ tests 91\nℹ suites 0\nℹ pass 91\nℹ fail 0"), (91, 91))

    def test_pytest(self):
        self.assertEqual(stated_test_count("exit code 0\n5 passed in 0.12s"), (5, None))
        self.assertEqual(stated_test_count("exit code 1\n2 failed, 5 passed in 0.5s"), (5, None))
        self.assertEqual(stated_test_count("exit code 1\n3 failed in 0.5s"), (None, None), "no passed count is stated")

    def test_unittest(self):
        self.assertEqual(stated_test_count("exit code 0\nRan 24 tests in 0.312s\n\nOK"), (24, 24))
        self.assertEqual(stated_test_count("Ran 24 tests in 0.3s\n\nFAILED (failures=2)"), (22, 24))

    def test_a_number_on_a_last_line_is_never_a_count(self):
        self.assertEqual(stated_test_count("exit code 0\ndone: 148 checks"), (None, None))
        self.assertEqual(stated_test_count("exit code 0\n148 of 148 passed"), (None, None))
        self.assertEqual(stated_test_count(""), (None, None))


class EndNoteTests(unittest.TestCase):
    def test_wording(self):
        f = Agent.report_note
        self.assertEqual(f("REPORT.md", r".\gradlew.bat test", None, None),
                         r"`REPORT.md` was last written before the last test run (`.\gradlew.bat test`); its numbers may not match that run.")
        self.assertEqual(f("REPORT.md", "node --test", 91, 91),
                         "`REPORT.md` was last written before the last test run (`node --test`), which showed 91 tests, 91 passed; its numbers may not match that run.")
        self.assertEqual(f("REPORT.md", "pytest", 5, None),
                         "`REPORT.md` was last written before the last test run (`pytest`), which showed 5 passed; its numbers may not match that run.")
        self.assertIn("(`a b`)", f("REPORT.md", "a\n  b", None, None), "one line")

    def judge(self):
        j = EvidenceJudge(None)
        return j

    def test_report_before_last_test_uses_the_strict_test_classifier(self):
        j = self.judge()
        j._seq = 2
        j._seen = {"pytest -q": {"n": 1, "chg": 0, "seq": 1, "raw": "pytest -q", "failed": False, "detail": "", "passed": 5, "total": None},
                   "python grade.py": {"n": 1, "chg": 0, "seq": 3, "raw": "python grade.py", "failed": False, "detail": "", "passed": None, "total": None}}
        j._wrote_seq = {"REPORT.md": 0}
        rel, rec = j.report_before_last_test()
        self.assertEqual((rel, rec["raw"], rec["passed"]), ("REPORT.md", "pytest -q", 5), "the later grade.py run is a check, not a test run")
        j._wrote_seq = {"REPORT.md": 2}
        self.assertIsNone(j.report_before_last_test(), "the report is newer than the last test run")
        j._wrote_seq = {"NOTES.md": 0}
        self.assertIsNone(j.report_before_last_test(), "not a report file")
        j._wrote_seq = {"NOTES.md": 0}
        self.assertIsNotNone(j.report_before_last_test({"notes.md"}), "a .md file the task names")
        j._seen = {}
        self.assertIsNone(j.report_before_last_test())

    def test_note_check_stores_the_stated_count(self):
        j = self.judge()
        j._note_check("node --test", "node --test", "exit code 0\n# tests 91\n# pass 91\n# fail 0", "", None)
        self.assertEqual((j._seen["node --test"]["passed"], j._seen["node --test"]["total"]), (91, 91))
        j._note_check("node --test", "node --test", "exit code 0\nBUILD SUCCESSFUL", "", None)
        self.assertEqual((j._seen["node --test"]["passed"], j._seen["node --test"]["total"]), (None, None), "the newest run's own output decides")


class NotVerifiedTests(unittest.TestCase):
    def test_the_card_takes_the_finish_checks_missing_requirements(self):
        card = runcard.build_card("done", 5, 1.0, None, {"tests": "passed", "finish_check_missing": ["R1 text", "R2 text"]})
        self.assertEqual(card["not_verified"], ["R1 text", "R2 text"])

    def test_the_cut_list_says_how_many_more(self):
        missing = [f"requirement {i}" for i in range(1, 13)]
        card = runcard.build_card("done", 5, 1.0, None, {"tests": "passed", "finish_check_missing": missing})
        self.assertEqual(len(card["not_verified"]), runcard.MAX_LINES)
        self.assertEqual(card["not_verified"][:-1], missing[:runcard.MAX_LINES - 1])
        self.assertEqual(card["not_verified"][-1], f"and {12 - (runcard.MAX_LINES - 1)} more not verified")

    def test_exactly_the_cap_is_not_cut(self):
        missing = [f"requirement {i}" for i in range(runcard.MAX_LINES)]
        card = runcard.build_card("done", 5, 1.0, None, {"tests": "passed", "finish_check_missing": missing})
        self.assertEqual(card["not_verified"], missing)

    def test_final_block_and_card_facts_share_one_list(self):
        fc = FinishCheck.__new__(FinishCheck)
        fc.skipped, fc.unreadable, fc.no_answer = "", False, False
        fc.quality_now = fc.cap_note = ""
        fc.recheck_unreadable = fc.recheck_failed = False
        fc.reqs = [Req(n=1, text="first", verified=True), Req(n=2, text="second"), Req(n=3, text="third")]
        self.assertEqual(fc.missing_texts(), ["second", "third"])
        block = fc.final_block()
        self.assertIn("Not verified:\n- second\n- third", block)
        self.assertTrue(block.endswith("Finish check: 1 of 3 requirements have evidence; 2 not verified."))
        fc.skipped = "off"
        self.assertEqual(fc.missing_texts(), [])


if __name__ == "__main__":
    unittest.main()
