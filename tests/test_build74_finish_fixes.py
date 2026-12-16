"""Build 74 (W5): review fixes for the finish check. Scripted fake models, a fake shell and a fake fallback only; nothing here touches the
network, an engine or the real config home.

Fail soft, a report on every ending, cancel, speed, stale evidence, the cap note, the figure words, the full second look's own locked card
and the diff that second look sends.
"""

import re
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami import finishcheck as fc
from trigami import review as review_mod
from trigami.fallback import FALLBACK_FULL_RULE, FALLBACK_STEP_RULE
from trigami.policy import CONFIRM, Decision
from trigami.providers.stream import StreamCancel
from trigami.ui.broker import NEVER_AUTO_RULES, ConfirmBroker

from .gate_helpers import call, say
from .test_build74_finish_check import (APP, PYTEST_OK, VALUE_TEST, FakeFallback, FcCase, FcModel, menu_id, user_text)

NAMES_OK = "tests/test_app.py::test_total_adds_up PASSED"


class FailSoftTests(FcCase):
    def script(self):
        return self.code_run() + [say("Done: total works.")]

    def test_a_provider_that_raises_ends_done_with_the_final_text(self):
        class Boom(FcModel):
            def chat(self, messages, tools, **kw):
                if str(messages[0].get("content", "")).startswith("You check finished work"):
                    raise RuntimeError("the engine fell over")
                return super().chat(messages, tools, **kw)
        model = Boom(self.script())
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        res = agent.run("Add a total function")
        self.assertEqual(res.status, "done")
        self.assertTrue(res.final.startswith("Done: total works."))

    def test_a_classifier_that_raises_ends_done_with_the_final_text(self):
        model = FcModel(self.script())
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        with mock.patch.object(fc, "classify_file", side_effect=RecursionError("too deep")):
            res = agent.run("Add a total function")
        self.assertEqual(res.status, "done")
        self.assertTrue(res.final.startswith("Done: total works."))
        ev = self.fc_events()[0]
        self.assertEqual((ev["status"], ev["skipped"]), ("skipped", "the check failed"))
        self.assertEqual(agent._fc.state, "done")
        self.assertNotIn("Finish check", res.final)

    def test_the_call_sites_in_the_agent_are_guarded_too(self):
        model = FcModel(self.script())
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        with mock.patch.object(fc.FinishCheck, "first", side_effect=ValueError("broken")):
            res = agent.run("Add a total function")
        self.assertEqual(res.status, "done")
        self.assertTrue(res.final.startswith("Done: total works."))

    def test_a_broken_recheck_keeps_the_first_looks_result_and_the_run_ends_done(self):
        model = FcModel(self.code_run() + [say("Done."), say("Done again.")],
                        ["R1 | the tax is ten percent | none"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        real = fc.build_menu
        calls = []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) > 1:
                raise MemoryError("no room")
            return real(*a, **k)
        with mock.patch.object(fc, "build_menu", flaky):
            res = agent.run("Apply a tax of ten percent")
        self.assertEqual(res.status, "done")
        self.assertIn("Not verified:\n- the tax is ten percent", res.final)
        self.assertIn("re-check could not be done", res.final)

    def test_deep_or_huge_sources_classify_to_nothing(self):
        with mock.patch.object(fc.ast, "parse", side_effect=RecursionError("deep")):
            self.assertEqual(fc.classify_python("def test_a():\n    assert 1 == 1\n"), [])
        with mock.patch.object(fc.ast, "parse", side_effect=MemoryError()):
            self.assertEqual(fc.classify_python("x"), [])
        with mock.patch.object(fc, "_classify_js", side_effect=RecursionError()):
            self.assertEqual(fc.classify_js("test('a', () => {})"), [])


class EveryEndingReportsTests(FcCase):
    def test_a_cancel_inside_the_round_still_reports_what_is_not_verified(self):
        agent_box = []

        class CancelInRound(FcModel):
            def chat(self, messages, tools, **kw):
                if not str(messages[0].get("content", "")).startswith("You check finished work") and any(
                        "Finish check:" in str(m.get("content")) for m in messages):
                    agent_box[0].cancel()
                return super().chat(messages, tools, **kw)
        model = CancelInRound(self.code_run() + [say("Done."), call("shell", command="echo more")],
                              ["R1 | the tax is ten percent | none"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        agent_box.append(agent)
        res = agent.run("Apply a tax of ten percent")
        self.assertEqual(res.status, "canceled")
        self.assertIn("Not verified:\n- the tax is ten percent", res.final)
        self.assertEqual(len(self.fc_events()), 1)
        self.assertEqual(len(model.fc_calls), 1)  # no re-check: the run was over

    def test_a_run_that_ends_by_a_hook_stop_reports_once(self):
        agent = None
        model = FcModel(self.code_run() + [say("Done."), call("shell", command="echo more")], ["R1 | the tax is ten percent | none"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        real = agent._fc.first

        def first_then_stop(*a, **k):
            msg = real(*a, **k)
            agent._stop = ("budget_stop", "stopped by a rule")
            return msg
        agent._fc.first = first_then_stop
        res = agent.run("Apply a tax of ten percent")
        self.assertEqual(res.status, "budget_stop")
        self.assertIn("Not verified:", res.final)
        self.assertEqual(len(self.fc_events()), 1)

    def test_a_normal_ending_is_not_reported_twice(self):
        model = FcModel(self.code_run() + [say("Done: total works.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        res = agent.run("Add a total function")
        self.assertEqual(res.final.count("Finish check:"), 1)
        self.assertEqual(len(self.fc_events()), 1)


class CancelTokenTests(FcCase):
    def test_the_call_gets_a_cancel_token_the_stop_button_reaches(self):
        seen = {}

        class Streaming(FcModel):
            supports_stream = True

            def chat(self, messages, tools, **kw):
                if str(messages[0].get("content", "")).startswith("You check finished work"):
                    seen["cancel"] = kw.get("cancel")
                    seen["published"] = agent._call_cancel
                return super().chat(messages, tools, **kw)
        model = Streaming(self.code_run() + [say("Done.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        agent.run("Add a total function")
        self.assertIsInstance(seen["cancel"], StreamCancel)
        self.assertIs(seen["published"], seen["cancel"])  # Agent.cancel() sets this very flag
        self.assertFalse(seen["cancel"].is_set())

    def test_a_cancel_during_the_call_skips_the_answer(self):
        class CancelMid(FcModel):
            supports_stream = True

            def chat(self, messages, tools, **kw):
                if str(messages[0].get("content", "")).startswith("You check finished work"):
                    agent.cancel()
                return super().chat(messages, tools, **kw)
        model = CancelMid(self.code_run() + [say("Done.")], ["R1 | the tax is ten percent | none"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        agent.run("Apply a tax of ten percent")
        ev = self.fc_events()[0]
        self.assertEqual(ev["skipped"], "the run was canceled")
        self.assertFalse(ev["fix_round"])


class SpeedTests(unittest.TestCase):
    def test_a_name_that_is_not_in_the_output_compiles_nothing(self):
        rec = {"call": 5, "failed": False, "text": "collected 3 items\nsome other line\n3 passed", "summary": "", "command": "pytest"}
        with mock.patch.object(fc.re, "compile", side_effect=AssertionError("compiled")):
            self.assertFalse(fc._runs_name(rec, "test_nothing_like_this", "tests/test_x.py", 1, rec["text"].splitlines()))

    def test_many_tests_and_many_shells_stay_fast_and_right(self):
        shells = [{"call": 10 + i, "failed": False, "tool": "shell", "command": "pytest -q", "code": 0, "summary": "",
                   "text": "\n".join(f"tests/test_x.py::test_case_{j} PASSED" for j in range(150)) if i == 29 else "x\n" * 400}
                  for i in range(30)]
        gate = mock.Mock(shells=shells, last_test_write=1, written=())
        with mock.patch.object(fc.testguard, "is_test_path", lambda p: True):
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                (Path(d) / "tests").mkdir()
                (Path(d) / "tests" / "test_x.py").write_text("\n".join(f"def test_case_{j}():\n    assert f({j}) == {j}\n" for j in range(200)),
                                                           encoding="utf-8")
                t0 = time.monotonic()
                menu = fc.build_menu(gate, Path(d), ["tests/test_x.py"])
                took = time.monotonic() - t0
        self.assertLess(took, 3.0)
        passed = [i for i in menu.items.values() if i.id.startswith("T") and i.ok]
        self.assertEqual(len(passed), min(150, fc.T.FINISH_MENU_ITEMS))


class MenuEvidenceTests(unittest.TestCase):
    @staticmethod
    def passing(cmd="python -m pytest -q", **extra):
        return dict(command=cmd, tool="shell", code=0, failed=False, call=2, summary="1 passed", text="1 passed", **extra)

    def test_old_command_cannot_certify_a_rewritten_test_even_by_command_id(self):
        for current, earlier, last_test in [([self.passing()], [], 3),
                                             ([], [self.passing(prior=True, pre_write=True)], 0),
                                             ([], [self.passing(prior=True)], 1)]:
            with self.subTest(current=current, earlier=earlier):
                gate = mock.Mock(written=(), shells=current, prior_shells=earlier, last_test_write=last_test)
                menu = fc.build_menu(gate, None, [])
                reqs = fc.parse_reply("R1 | run the new tests | E1")
                fc.verify(reqs, menu, "")
                self.assertFalse(reqs[0].verified)
                self.assertIn("before test change", menu.lines[0])

    def test_later_test_pass_and_unrelated_commands_remain_usable(self):
        gate = mock.Mock(written=(), shells=[self.passing(), self.passing("python app.py")], prior_shells=[], last_test_write=1)
        gate.shells[1].update(summary="", call=1)
        menu = fc.build_menu(gate, None, [])
        self.assertTrue(menu.items["E1"].ok)
        self.assertTrue(menu.items["E2"].ok)

    def test_a_filtered_pass_is_not_a_whole_file_pass(self):
        for target in ("tests/test_app.py::test_one", "tests/other_test_app.py", "other/test_app.py",
                       "tests/test_app.py -k=one", "tests/test_app.py --deselect=tests/test_app.py::test_two"):
            with self.subTest(target=target):
                row = self.passing("pytest " + target)
                self.assertFalse(fc._runs_name(row, "test_two", "tests/test_app.py", 0))
        self.assertTrue(fc._runs_name(self.passing("pytest ./tests/test_app.py"), "test_two", "tests/test_app.py", 0))
        row = self.passing("pytest tests/test_app.py::test_one")
        row["text"] = "tests/test_app.py::test_one PASSED"
        self.assertTrue(fc._runs_name(row, "test_one", "tests/test_app.py", 0))


class StaleEvidenceTests(FcCase):
    def test_fix_round_respects_project_limits_and_keeps_missing_evidence_visible(self):
        model = FcModel(self.code_run() + [say("Done."), say("The tax remains unverified.")],
                        ["R1 | apply ten percent tax | none", "R1 | apply ten percent tax | none"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        result = agent.run("Add a total function and apply a tax of ten percent")
        follow = next(m["content"] for m in result.messages if "Finish check: a check" in (m.get("content") or ""))
        self.assertIn("Keep the original file and command limits", follow)
        self.assertIn("Keep diagnostics and self-tests out of the deliverable", follow)
        self.assertIn("Fix actual defects and retest", follow)
        self.assertIn("remains unverified", follow)
        self.assertIn("List coverage gaps in not_verified", follow)
        self.assertIn("never optional extra tests", follow)
        self.assertIn("If a required check is blocked, say so", follow)
        self.assertIn("Do not ask the user to work around a refusal", follow)
        self.assertFalse(self.fc_events()[0]["requirements"][0]["verified"])
        self.assertEqual(len(model.fc_calls), 2)

    def run_round(self, rerun):
        # R1 has a passing test; R2 has none, so a round opens; in the round the test file is rewritten and maybe not run again.
        steps = [call("write_file", path="tests/test_app.py", content=VALUE_TEST.replace("== 6", "== 7"))]
        if rerun:
            steps.append(call("shell", command="python -m pytest -q"))
        model = FcModel(self.code_run() + [say("Done.")] + steps + [say("Done again.")] * 3,  # the gate may hold the first one back ("the test was written, not run")
                        ["R1 | add a total function | T1\nR2 | the tax is ten percent | none",
                         "R1 | add a total function | none\nR2 | the tax is ten percent | none"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1))
        agent.run("Add a total function and apply a tax of ten percent")
        return {r["n"]: r["verified"] for r in self.fc_events()[0]["requirements"]}, model

    def test_a_test_rewritten_in_the_round_and_not_run_again_loses_its_requirement(self):
        verified, model = self.run_round(rerun=False)
        self.assertEqual(verified, {1: False, 2: False})
        self.assertEqual(len(model.fc_calls), 2)

    def test_a_test_run_again_keeps_its_requirement(self):
        verified, model = self.run_round(rerun=True)
        self.assertEqual(verified, {1: True, 2: False})


class CapNoteTests(FcCase):
    def run_cap(self, last_cmd_fails):
        self.tune(finish_check_steps=5)
        busy = [call("shell", command=f"echo step {i}") for i in range(1, 9)]
        model = FcModel(self.code_run() + [say("Done.")] + busy,
                        ["R1 | the tax is ten percent | none", "R1 | the tax is ten percent | none"])
        state = {"n": 0}

        def shell(cmd):
            if "pytest" in cmd:
                return PYTEST_OK.format(names=NAMES_OK, n=1)
            state["n"] += 1
            return "exit code 1\nboom: it broke" if (last_cmd_fails and state["n"] == 5) else "exit code 0\nstep"
        agent = self.build(model, shell=shell)
        return agent.run("Apply a tax of ten percent")

    def test_a_failed_last_command_is_named_in_the_final_text(self):
        res = self.run_cap(True)
        self.assertEqual(res.status, "done")
        self.assertIn("The last command in the finish-check round failed: echo step", res.final)

    def test_no_note_when_the_last_command_worked(self):
        res = self.run_cap(False)
        self.assertNotIn("The last command in the finish-check round failed", res.final)


class FigureWordTests(unittest.TestCase):
    def test_ordinary_words_do_not_fire(self):
        for text in ("make the button mean something", "rate limit the API", "sum the rows with a loop", "what does this mean",
                     "write a function to rate movies", "a mean-looking error page", "sums up the discussion"):
            self.assertEqual(fc.figure_phrases(text), [], text)

    def test_real_figure_requests_still_fire(self):
        for text in ("the dashboard shows the number of unpaid orders", "unpaid orders count", "how many users signed up", "the total price",
                     "the average rating", "percent of paid orders", "tax", "account balance", "top 5 products", "the sum of all orders",
                     "the error rate"):
            self.assertTrue(fc.figure_phrases(text), text)


class FullLookCardTests(FcCase):
    """The full second look: its own locked rule, always a card, honest words, skipped (not blocking) when nobody answers."""

    def run_full(self, *, approve, fallback=None):
        self.tune(second_look_full=True)
        fb = fallback or FakeFallback(["MEETS: fine"])
        model = FcModel(self.code_run() + [say("Done: total works.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1), fallback=fb, approve=approve)
        res = agent.run("Add a total function")
        return fb, agent, res

    def test_the_rule_is_on_the_never_auto_list_and_is_not_the_step_rule(self):
        self.assertIn(FALLBACK_FULL_RULE, NEVER_AUTO_RULES)
        self.assertNotEqual(FALLBACK_FULL_RULE, FALLBACK_STEP_RULE)

    def test_the_card_has_honest_words_and_marks_itself_full(self):
        fb, agent, res = self.run_full(approve=True)
        self.assertEqual(len(fb.calls), 1)
        tool, args, reason = self.cards[0]
        self.assertEqual(tool, "model_fallback")
        self.assertTrue(args["full"])
        self.assertEqual(reason, "Send your request, the requirement list and the changed files (up to 8,000 characters, secrets removed) "
                                 "to Claude for a second look?")
        self.assertNotIn("Nothing else from the chat goes", reason)

    def test_declined_sends_nothing_and_the_run_ends_normally(self):
        fb, agent, res = self.run_full(approve=False)
        self.assertEqual(fb.calls, [])
        self.assertEqual(res.status, "done")
        self.assertTrue(res.final.startswith("Done: total works."))
        self.assertEqual(self.fc_events()[0]["second_look"], "skipped: not approved")

    def test_nobody_to_ask_sends_nothing(self):
        fb, agent, res = self.run_full(approve=None)
        self.assertEqual(fb.calls, [])
        self.assertEqual(res.status, "done")
        self.assertEqual(self.fc_events()[0]["second_look"], "skipped: nobody to approve it")

    def test_auto_mode_still_asks(self):
        # the helper builds the fallback with mode="auto": the short look would not ask there, the full one must
        fb, agent, res = self.run_full(approve=True)
        self.assertEqual(agent.provider.cfg.mode, "auto")
        self.assertEqual(len(self.cards), 1)

    def test_a_card_that_times_out_is_a_decline_and_does_not_block_the_run(self):
        def timeout_confirm(tool, args, reason):
            args["_resolved_by"] = "timeout"
            return False
        self.tune(second_look_full=True)
        fb = FakeFallback(["MEETS: fine"])
        model = FcModel(self.code_run() + [say("Done: total works.")], ["R1 | add a total function | T1"])
        agent = self.build(model, shell=lambda c: PYTEST_OK.format(names=NAMES_OK, n=1), fallback=fb)
        agent.provider.confirm = timeout_confirm
        res = agent.run("Add a total function")
        self.assertEqual(fb.calls, [])
        self.assertEqual(res.status, "done")
        self.assertEqual(self.fc_events()[0]["second_look"], "skipped: not approved")


class FullLookBrokerTests(unittest.TestCase):
    """Through the real broker: Braveheart, allow-all and a remembered answer never press the card."""

    def setUp(self):
        self.published = []
        self.broker = ConfirmBroker(lambda k, p: self.published.append((k, p)), timeout_s=0.6)
        self.addCleanup(self.broker.shutdown)

    def card(self):
        out = []
        ex = type("E", (), {"last_decision": Decision(CONFIRM, "x", locked=True, rule=FALLBACK_FULL_RULE)})()
        cb = self.broker.make_callback("r1", ex)
        t = threading.Thread(target=lambda: out.append(cb("model_fallback", {"from": "a", "to": "b", "sent": "t", "full": True,
                                                                              "question": True}, "why")), daemon=True)
        t.start()
        return t, out

    def shown(self):
        return [p for k, p in self.published if k == "confirm" and p["rule"] == FALLBACK_FULL_RULE]

    def test_braveheart_and_allow_all_and_a_remembered_rule_still_show_the_card(self):
        from trigami.bhlines import BHLines, upgrade_defaults
        self.broker.set_lines(BHLines(upgrade_defaults(False), unanswered="refuse"))  # build 84: the line is on and nobody answering means no
        self.broker.set_braveheart(True)
        self.broker.auto_all = True
        self.broker.auto_rules.add(FALLBACK_FULL_RULE)
        t, out = self.card()
        time.sleep(0.25)
        self.assertEqual(out, [], "nobody pressed it automatically")
        self.assertEqual(len(self.shown()), 1)
        self.assertTrue(self.shown()[0]["locked"])
        t.join(3)

    def test_an_unanswered_card_times_out_as_declined(self):
        t, out = self.card()
        t.join(3)
        self.assertEqual(out, [False])


class CollectDiffTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.top = Path(self._tmp.name)

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=str(cwd or self.top), check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)

    def test_a_project_inside_a_bigger_repo_sends_only_itself(self):
        proj = self.top / "proj"
        proj.mkdir()
        (self.top / "other.txt").write_text("one\n", encoding="utf-8")
        (proj / "a.txt").write_text("one\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        base = review_mod.capture_base(proj)
        base["snap"] = None  # take the plain `git diff <sha>` branch
        (self.top / "other.txt").write_text("TWO-OUTSIDE\n", encoding="utf-8")
        (proj / "a.txt").write_text("TWO-INSIDE\n", encoding="utf-8")
        diff = review_mod.collect_diff(proj, base)
        self.assertIn("TWO-INSIDE", diff)
        self.assertNotIn("TWO-OUTSIDE", diff)

    def test_strict_leaves_out_secret_files_in_the_diff_and_in_new_files(self):
        proj = self.top
        (proj / "a.txt").write_text("one\n", encoding="utf-8")
        (proj / ".env").write_text("KEY=old\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        base = review_mod.capture_base(proj)
        (proj / "a.txt").write_text("CHANGED-A\n", encoding="utf-8")
        (proj / ".env").write_text("KEY=SECRET-ENV\n", encoding="utf-8")
        (proj / "server.pem").write_text("SECRET-PEM\n", encoding="utf-8")
        (proj / "id_ed25519").write_text("SECRET-SSH\n", encoding="utf-8")
        (proj / "id_custom").write_text("SECRET-ID\n", encoding="utf-8")
        (proj / "x.key").write_text("SECRET-KEY\n", encoding="utf-8")
        (proj / "c.pfx").write_text("SECRET-PFX\n", encoding="utf-8")
        (proj / "d.p12").write_text("SECRET-P12\n", encoding="utf-8")
        (proj / "new.txt").write_text("NEW-FILE\n", encoding="utf-8")
        for snap_none in (False, True):
            b = dict(base, snap=None) if snap_none else base
            strict = review_mod.collect_diff(proj, b, strict=True)
            self.assertIn("CHANGED-A", strict)
            self.assertIn("NEW-FILE", strict)
            for secret in ("SECRET-ENV", "SECRET-PEM", "SECRET-SSH", "SECRET-ID", "SECRET-KEY", "SECRET-PFX", "SECRET-P12"):
                self.assertNotIn(secret, strict, secret)
        loose = review_mod.collect_diff(proj, base)  # the review pass keeps its behavior
        self.assertIn("SECRET-PEM", loose)

    def test_strict_skips_links(self):
        proj = self.top / "p"
        proj.mkdir()
        outside = self.top / "outside.txt"
        outside.write_text("OUTSIDE-TEXT\n", encoding="utf-8")
        (proj / "a.txt").write_text("one\n", encoding="utf-8")
        base = review_mod.capture_base(proj)
        (proj / "new.txt").write_text("PLAIN-NEW\n", encoding="utf-8")
        try:
            (proj / "link.txt").symlink_to(outside)
            diff = review_mod.collect_diff(proj, base, strict=True)
        except (OSError, NotImplementedError):  # this account may not create real links: a file the lstat check calls a link stands in
            (proj / "link.txt").write_text("OUTSIDE-TEXT", encoding="utf-8")
            orig = review_mod._plain_inside
            with mock.patch.object(review_mod, "_plain_inside", lambda root, rel: False if rel == "link.txt" else orig(root, rel)):
                diff = review_mod.collect_diff(proj, base, strict=True)
        self.assertIn("PLAIN-NEW", diff)
        self.assertNotIn("OUTSIDE-TEXT", diff)
        self.assertNotIn("link.txt", diff)

    def test_secret_file_names(self):
        for name in (".env", ".env.local", "a/b/.env.production", "x.PEM", "k.key", "c.pfx", "d.p12", "id_rsa", "id_rsa.pub", "id_ed25519",
                     "dir\\id_ecdsa"):
            self.assertTrue(review_mod.secret_file(name), name)
        for name in ("environment.py", "keyboard.py", "pem.txt", "app.py", "identity.py", "README.md"):
            self.assertFalse(review_mod.secret_file(name), name)


if __name__ == "__main__":
    unittest.main()
