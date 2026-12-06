"""Build 96: every final that is about to be accepted passes through the same end holds, whatever path it came from.

The case behind it: PocketLedger 2 and LinkShort 1 ended after the finish check's fix round used all its steps. That ending skipped the
build 94 stale-check hold and the build 95 stale-report hold (they were only consulted on the normal final path), so the answer rested on a
test run that came before the round's last edits. Now the cap ending goes through `Agent._end_holds` too; a hold lets the model run the check
again; every final that reaches the stale part writes one `final_held` row or one `hold_skipped` row with the reason in plain words.

The replays use the recorded audit logs' write, edit and shell rows in their recorded order (tests/fixtures_build96_runs.json, made once from
the five audits, commands as typed in full); the outputs are synthesized and file contents are placeholders (only the path and the fact of a
change matter). The model, the shell and the finish check's reader are stand-ins; the Agent loop, the Gate and the EvidenceJudge are real.
Set B96_DUMP to a file path to append each replay's rows as JSON lines (used for the old-versus-new comparison)."""

from __future__ import annotations

import json
import os
import types
import unittest
from pathlib import Path
from unittest import mock

from trigami import goldfish, runcard
from trigami.gate import OWNER_LINE, owner_note
from trigami.agent import Agent
from trigami.growth import _is_noise, _test_command

try:
    from trigami.gate import is_test_command
except ImportError:  # the old-versus-new comparison runs the replays on build 95 code, which has no shared classifier
    is_test_command = _test_command
from trigami.providers import AssistantTurn

from .gate_helpers import call, say
from .test_build74_finish_check import FcCase, FcModel
from .test_build94_stale_check import FAIL_146, PASS_148, STOCK_CMD, StaleCase, sh, wf

FX = json.loads((Path(__file__).with_name("fixtures_build96_runs.json")).read_text(encoding="utf-8"))
PASS_LINE = "exit code 0\n148 of 148 passed"
OK_LINE = "exit code 0\nok"
TASK = "Build the project, write tests for it and run them."

PL_LAST = r"& .\gradlew.bat testDebugUnitTest --console=plain 2>&1 | Select-Object -Last 25"  # the latest check run (the judge line names it)
PL_STALE = r".\gradlew.bat testDebugUnitTest --console=plain 2>&1 | Select-Object -Last 60"  # run twice: the check run most often (the hold names it)
PL_FILE = "app/src/test/java/com/example/pocketledger/ProjectShapeTest.kt"
LS_STALE = "node --test dist/test/cli.test.js 2>&1 | Select-Object -Last 40"  # run once, the most recent of the stale ones (ties go to the latest)
LS_BUILD = ('npm run build 2>&1 | Select-Object -Last 5; node --test dist/test/cli.test.js 2>&1 | Select-String -Pattern "^# (tests|pass|fail)|^not ok" '
            '| Select-Object -First 25')
LS_LAST = 'npm.cmd test 2>&1 | Select-String -Pattern "tests |pass |fail |not ok" | Select-Object -First 20'


def _content(path: str, tag: str, i: int) -> str:
    p = path.lower()
    if p.endswith(".json"):
        return json.dumps({"tag": tag, "n": i})
    if p.endswith((".py", ".ps1", ".sh")):
        return f"# {tag} {i}\n"
    if p.endswith(".md"):
        return f"# {tag} {i}\n"
    return f"// {tag} {i}\n"


def turns(steps: list[dict], tag: str) -> list:
    """The recorded write, edit and shell rows as scripted model turns: an edit is a write of new content to the same path."""
    out = []
    for i, s in enumerate(steps):
        if s["k"] == "s":
            out.append(call("shell", command=s["cmd"]))
        else:
            out.append(call("write_file", path=s["path"], content=_content(s["path"], tag, i)))
    return out


def shell_out(hints=()):
    """A passing result for a test command (and for commands whose recorded output carried a score, named in `hints`); `ok` for the rest."""
    def run(cmd: str) -> str:
        return PASS_LINE if (is_test_command(cmd) or any(h in cmd for h in hints)) else OK_LINE
    return run


def _dump(name: str, held, skipped) -> None:
    path = os.environ.get("B96_DUMP")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"run": name, "final_held": held, "hold_skipped": skipped}) + "\n")


class RowsMixin:
    def shell_fn(self, hints=(), effects=()):
        """The shell stand-in. `effects` are (command text, file) pairs: a command that changes project files on disk (a formatter)."""
        base, count = shell_out(hints), [0]

        def run(cmd: str) -> str:
            for needle, rel in effects:
                if needle in cmd:
                    count[0] += 1
                    target = self.root / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(f"// changed by the command, time {count[0]}\n", encoding="utf-8")
            return base(cmd)
        return run

    def decisions(self, name):
        return [r for r in self.gate_rows() if (r.get("args") or {}).get("decision") == name]

    @staticmethod
    def why(row):
        return row.get("reason") or (row.get("args") or {}).get("reason")

    def held_rows(self):
        return [(self.why(r), (r.get("args") or {}).get("command")) for r in self.decisions("final_held")]

    def skip_rows(self):
        return [(self.why(r), (r.get("args") or {}).get("command")) for r in self.decisions("hold_skipped")]

    def stale_held(self):
        return [h for h in self.held_rows() if h[0] in ("stale_check", "stale_report", "stale_check_failed")]


class ReplayCase(RowsMixin, FcCase):
    """The finish-check runs: goldfish gaps, the model's reply, the review pass, the finish check's first look, the round, the cap."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch("trigami.agent.spec_rules", lambda task: ["a stated requirement"]))  # the reader's rules are not what is tested
        self.enterContext(mock.patch("trigami.agent.goldfish.review", return_value=(["a note the reader raised"], AssistantTurn(text=""))))

        def review(agent, task, tracker, messages):
            agent.gate.note("review_pass", cycle=1)
            return False
        self.enterContext(mock.patch.object(Agent, "_review_final", review))
        # 2.0.0 (T7): these recorded runs replay the old order (goldfish send-back, then the finish check), so the merge into one
        # evidence check is switched off here; tests/test_t7_speed.py covers the merged check.
        self.enterContext(mock.patch.object(Agent, "_merged_check_next", lambda agent, step, final_text: False))
        self.enterContext(mock.patch.object(Agent, "_evidence_extras", lambda agent, *a: ([], None, False)))

    def run_cap(self, key, tail, *, max_steps=None, hints=()):
        d = FX[key]
        cap = max(5, len(d["round"]))
        self.tune(finish_check_steps=cap)
        first_look = len(d["pre"]) + len(d["mid"]) + 2
        round_end = first_look + cap
        script = (turns(d["pre"], "pre") + [say("Done: the first answer.")] + turns(d["mid"], "mid") + [say("Done: the notes are answered.")]
                  + turns(d["round"], "round") + tail)
        self.model = FcModel(script, ["R1 | the stated requirement | none", "R1 | the stated requirement | none"])
        agent = self.build(self.model, shell=self.shell_fn(hints), max_steps=max_steps or 2000, stall_steps=5000)
        self.round_end = round_end
        res = agent.run(TASK)
        self.agent = agent
        _dump(f"{key}:{self._testMethodName}", self.held_rows(), self.skip_rows())
        return res

    def sent(self):
        return list(dict.fromkeys(str(m.get("content")) for call_ in self.model.calls for m in call_ if m.get("role") == "user"))


class CapPathTests(ReplayCase):
    def check_run(self, key, expected, tail=None, other_holds=()):
        res = self.run_cap(key, tail or [call("shell", command=expected), say("Done again: rerun and answered.")])
        self.assertEqual(res.status, "done", res.final[:400])
        self.assertEqual(self.stale_held(), [("stale_check", expected)], "exactly one stale hold, naming the check run most often")
        self.assertEqual([h for h in self.held_rows() if h not in self.stale_held()], list(other_holds), "the gate's own earlier holds, if any")
        self.assertEqual(self.skip_rows(), [("already held", expected)], "the accepted final after the hold writes one skip row")
        self.assertTrue(res.final.startswith("Done again: rerun and answered."), res.final[:200])
        self.assertNotIn("Changed after the last check run", res.final, "the check ran after the last change")
        held_msg = [t for t in self.sent() if t.startswith("Files changed after you last ran")]
        self.assertEqual(held_msg, [owner_note(f"Files changed after you last ran `{expected}`. Run it again now, and make your answer and any report match what it shows.")])  # build 97: the owner line
        self.assertTrue(self.fc_events()[0]["fix_round"])

    def test_pocketledger2_the_cap_ending_is_held_once_on_the_stale_gradle_run(self):
        self.check_run("pocketledger2", PL_STALE)

    def test_linkshort1_the_cap_ending_is_held_once_on_the_stale_node_run(self):
        # the model reruns the stale check and answers; the gate's own stale-build hold (source changed after the last `npm run build`) sends it
        # back once, and it builds and answers again
        self.check_run("linkshort1", LS_STALE, [call("shell", command=LS_STALE), say("Done again: rerun and answered."), call("shell", command=LS_BUILD),
                                                call("shell", command="node -e \"require('./dist/src/options.js')\""), say("Done again: rerun and answered.")], other_holds=[("stale_build", None)])

    def test_no_two_user_messages_follow_each_other(self):
        self.run_cap("pocketledger2", [call("shell", command=PL_STALE), say("Done again.")])
        for msgs in self.model.calls:
            roles = [m.get("role") for m in msgs]
            for a, b in zip(roles, roles[1:]):
                self.assertFalse(a == b == "user", roles)

    def test_pocketledger2_without_a_rerun_the_judge_line_names_the_changed_file(self):
        res = self.run_cap("pocketledger2", [say("Done anyway."), say("Done anyway, really.")])  # the first is sent back by the run-what-you-built nudge
        self.assertEqual(res.status, "done", res.final[:400])
        self.assertTrue(res.final.startswith("Done anyway, really."), res.final[:100])
        self.assertEqual(self.held_rows(), [("stale_check", PL_STALE)])
        self.assertEqual(self.skip_rows(), [("already held", PL_STALE)])
        self.assertIn(f"Changed after the last check run (`{PL_LAST}`): {PL_FILE}.", res.final)
        self.assertLess(res.final.index("Changed after the last check run"), res.final.index("Finish check"), "before the finish check's block")

    def never_answers(self, key, expected_hold, last):
        d = FX[key]
        round_end = len(d["pre"]) + len(d["mid"]) + 2 + max(5, len(d["round"]))
        busy = [call("shell", command=f"echo busy {i}") for i in range(12)]
        res = self.run_cap(key, busy, max_steps=round_end + 4)
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertTrue(res.final.startswith("Done: the notes are answered."), res.final[:200])
        self.assertEqual(self.held_rows(), [("stale_check", expected_hold)])
        self.assertEqual(self.skip_rows(), [("already held", expected_hold)], "the hold was used and no rerun came: that reason comes before the room")
        if last:
            self.assertIn(f"Changed after the last check run (`{last}`)", res.final)
        else:
            self.assertNotIn("Changed after the last check run", res.final, "a check ran after the last change (the stale one is another command)")
        self.assertEqual(res.steps, round_end + 4)

    def test_pocketledger2_a_model_that_never_answers_again_ends_done_with_the_pre_round_final(self):
        self.never_answers("pocketledger2", PL_STALE, PL_LAST)

    def test_linkshort1_a_model_that_never_answers_again_ends_done_with_the_pre_round_final(self):
        self.never_answers("linkshort1", LS_STALE, None)

    def test_when_the_finish_check_itself_raised_the_limit_the_cap_ending_is_still_held_with_three_more_steps(self):
        # max_steps is one above the first look: the round raised it to its own end. Build 97: an end hold that is due gets the room it needs:
        # the limit rises to step + 3 (once), so the hold fires and the model's next answer is accepted (build 96 wrote "too close to step limit")
        d = FX["pocketledger2"]
        first_look = len(d["pre"]) + len(d["mid"]) + 2
        res = self.run_cap("pocketledger2", [say("Done after the hold."), say("Done after the hold, really.")], max_steps=first_look + 1)  # the first is sent back by the run-what-you-built nudge
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertEqual(self.held_rows(), [("stale_check", PL_STALE)])
        self.assertEqual(self.skip_rows(), [("already held", PL_STALE)])
        self.assertEqual(self.agent.max_steps, self.round_end + 3)
        self.assertTrue(res.final.startswith("Done after the hold, really."), res.final[:200])
        self.assertIn("Changed after the last check run", res.final, "the judge's own line still says what is behind")


class GoodRunReplays(RowsMixin, FcCase):
    """The three runs that were held on the normal path in build 94 and 95: the same hold, the same command; the only addition is the
    skip row on the accepted final after the hold."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch("trigami.finishcheck.FinishCheck.skip_reason", return_value="off in these tests"))

    def replay(self, key, hints=(), effects=()):
        d = FX[key]
        script = turns(d["pre"], "pre") + [say("Done: first.")] + turns(d["post"], "post") + [say("Done: second.")]
        model = FcModel(script, [])
        agent = self.build(model, shell=self.shell_fn(hints, effects), max_steps=3000, stall_steps=5000)
        self.agent = agent
        res = agent.run(TASK)
        _dump(f"{key}:{self._testMethodName}", self.held_rows(), self.skip_rows())
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertEqual(self.held_rows(), [("stale_check", d["held_command"])])
        self.assertEqual(self.skip_rows(), [("already held", d["held_command"])])
        return res

    def test_minijson2(self):
        self.replay("minijson2", hints=("grade.py",))

    def test_librarydesk1(self):
        self.replay("librarydesk1")

    def test_logsift1(self):
        # the resumed run (row 375 of the audit starts a new one) ran the full check, then built the exe (a change on disk made by a shell
        # command that is not a check), then ran its smoke scripts, which came after that change; only the first check is stale
        self.replay("logsift1", effects=(("go build -o logsift.exe", "logsift.exe"),))


def script_of(turns_):
    return lambda messages, n: turns_[min(n, len(turns_)) - 1]


class SkipRowTests(RowsMixin, StaleCase):
    """Every final that reaches the stale part yields exactly one final_held row (stale_check, stale_report, stale_check_failed) or one
    hold_skipped row. A final stopped earlier (the gate, the goldfish, the review, the finish check, the end-tests hold) yields neither."""
    BASE = [wf("test_stockroom.py"), sh(STOCK_CMD), wf("test_stockroom.py", "x = 2\n"), say("Done.")]

    def test_no_check_run(self):
        res = self.run_it([wf("test_stockroom.py"), say("Done.")], [PASS_148])
        self.assertEqual(res.status, "done")
        self.assertEqual(self.held_rows(), [])
        self.assertEqual(self.skip_rows(), [("no check run", None)])

    def test_check_ran_after_the_last_change(self):
        res = self.run_it([wf("test_stockroom.py"), sh(STOCK_CMD), say("Done.")], [PASS_148])
        self.assertEqual(res.status, "done")
        self.assertEqual(self.held_rows(), [])
        self.assertEqual(self.skip_rows(), [("check ran after last change", None)])

    def test_already_held_after_the_hold_and_a_clean_rerun(self):
        res = self.run_it(self.BASE + [sh(STOCK_CMD), say("Done: 148 of 148.")], [PASS_148, PASS_148])
        self.assertEqual(res.status, "done")
        self.assertEqual(self.held_rows(), [("stale_check", STOCK_CMD)])
        self.assertEqual(self.skip_rows(), [("already held", STOCK_CMD)])

    def test_already_held_after_the_hold_without_a_rerun(self):
        res = self.run_it(self.BASE + [say("Done again.")], [PASS_148])
        self.assertEqual(self.held_rows(), [("stale_check", STOCK_CMD)])
        self.assertEqual(self.skip_rows(), [("already held", STOCK_CMD)])
        self.assertIn(f"Changed after the last check run (`{STOCK_CMD}`): test_stockroom.py.", res.final)

    def test_a_failing_rerun_is_one_more_hold_then_the_next_final_is_a_skip(self):
        res = self.run_it(self.BASE + [sh(STOCK_CMD), say("Done anyway."), say("Done anyway, really.")],
                          [PASS_148, "exit code 0\n146 of 148 passed"])
        self.assertEqual(res.status, "done")
        self.assertEqual([h[0] for h in self.held_rows()], ["stale_check", "stale_check_failed"])
        self.assertEqual(self.skip_rows(), [("already held", STOCK_CMD)])

    def test_stale_report_is_one_hold_then_a_skip(self):
        res = self.run_it([wf("test_stockroom.py"), wf("REPORT.md", "# 89 tests\n"), sh(STOCK_CMD), say("Done."), say("Done again.")], [PASS_148])
        self.assertEqual(res.status, "done")
        self.assertEqual([h[0] for h in self.held_rows()], ["stale_report"])
        self.assertEqual(self.skip_rows(), [("already held", None)])

    def test_a_question_to_the_owner(self):
        res = self.run_it(self.BASE[:3] + [say("Which database do you want me to use for the stock room?")], [PASS_148])
        self.assertEqual(self.held_rows(), [])
        self.assertEqual(self.skip_rows(), [("a question to the owner", None)])

    def test_a_hold_that_is_due_gets_three_more_steps(self):
        # build 97: the final lands at step 4 of 5; the limit rises to 7 (once) so the hold fires; the next final is accepted
        agent = self.make(lambda messages, n: [wf("test_stockroom.py"), sh(STOCK_CMD), wf("test_stockroom.py", "x = 2\n"), say("Done.")][min(n, 4) - 1],
                          [PASS_148], max_steps=5)
        agent.unmetered, agent.grow_mode = False, "off"
        res = self.run_agent(agent, "Write the stock room and test it.")
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(self.held_rows(), [("stale_check", STOCK_CMD)])
        self.assertEqual(self.skip_rows(), [("already held", STOCK_CMD)])
        self.assertEqual(agent.max_steps, 7)

    def test_too_close_to_the_step_limit_once_the_one_overrun_is_used(self):
        # the hold used the one overrun (limit 5 -> 7); the model reruns the check, it fails, and the answer at step 6 is due the failing-rerun
        # send-back, but only 1 step is left and the overrun is spent: no hold, and the skip row says why
        turns_ = [wf("test_stockroom.py"), sh(STOCK_CMD), wf("test_stockroom.py", "x = 2\n"), say("Done."), sh(STOCK_CMD), say("Done anyway.")]
        agent = self.make(lambda messages, n: turns_[min(n, len(turns_)) - 1], [PASS_148, FAIL_146], max_steps=5)
        agent.unmetered, agent.grow_mode = False, "off"
        res = self.run_agent(agent, "Write the stock room and test it.")
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertEqual(self.held_rows(), [("stale_check", STOCK_CMD)])
        self.assertEqual(self.skip_rows(), [("too close to step limit", STOCK_CMD)])
        self.assertEqual(agent.max_steps, 7)

    def during_review(self, stop):
        """The person presses Stop (or a hook stops the run) while the review pass is looking at the answer."""
        holder = {}

        def review(agent, task, tracker, messages):
            stop(agent)
            return False
        self.enterContext(mock.patch.object(Agent, "_review_final", review))
        # 2.0.0 (T7): these recorded runs replay the old order (goldfish send-back, then the finish check), so the merge into one
        # evidence check is switched off here; tests/test_t7_speed.py covers the merged check.
        self.enterContext(mock.patch.object(Agent, "_merged_check_next", lambda agent, step, final_text: False))
        self.enterContext(mock.patch.object(Agent, "_evidence_extras", lambda agent, *a: ([], None, False)))
        holder["agent"] = self.make(script_of(self.BASE), [PASS_148])
        return self.run_agent(holder["agent"], "Write the stock room and test it.")

    def test_canceled(self):
        self.during_review(lambda agent: agent._cancel.set())
        self.assertEqual(self.held_rows(), [])
        self.assertEqual(self.skip_rows(), [("stopped or canceled", None)])

    def test_stopped(self):
        self.during_review(lambda agent: setattr(agent, "_stop", ("stopped", "a hook stopped the run")))
        self.assertEqual(self.held_rows(), [])
        self.assertEqual(self.skip_rows(), [("stopped or canceled", None)])

    def test_a_final_the_gate_sent_back_yields_neither_row_and_the_next_one_yields_one(self):
        res = self.run_it([wf("test_stockroom.py"), sh(STOCK_CMD), say("Done."), sh(STOCK_CMD), say("Done: 148 of 148.")],
                          ["exit code 1\nFAILED test_stockroom.py::test_a\n1 failed, 147 passed in 0.5s", PASS_148])
        self.assertEqual(res.status, "done", res.final[:300])
        self.assertIn("failed_shell", [h[0] for h in self.held_rows()], "the gate held the first final")
        self.assertEqual(self.stale_held(), [])
        self.assertEqual(self.skip_rows(), [("check ran after last change", None)], "only the final that reached the stale part")

    def test_every_final_that_reaches_the_stale_part_yields_exactly_one_row(self):
        # three finals: held (stale_check), rerun failing (stale_check_failed), accepted (hold_skipped)
        self.run_it(self.BASE + [sh(STOCK_CMD), say("Done anyway."), say("Done anyway, really.")], [PASS_148, "exit code 0\n146 of 148 passed"])
        rows = [r for r in self.gate_rows() if (r.get("args") or {}).get("decision") in ("final_held", "hold_skipped")
                and self.why(r) not in ("failed_shell", "open_steps")]
        self.assertEqual(len(rows), 3)


class SharedClassifierTests(RowsMixin, StaleCase):
    GRADLE = r".\gradlew.bat testDebugUnitTest --console=plain 2>&1 | Select-Object -Last 30"
    NPM = r'npm.cmd test 2>&1 | Select-String -Pattern "tests |pass |fail " | Select-Object -First 5'
    MVN = "mvn test"

    def card(self, cmd, result="exit code 0\nBUILD SUCCESS"):
        res = self.run_it([wf("src/App.kt"), sh(cmd), say("Done.")], [result, result])
        self.assertEqual(res.status, "done", res.final[:300])
        return runcard.build_card(res.status, res.steps, 1.0, None, res.facts), res

    def test_gradle_npm_and_maven_test_runs_count_on_the_card(self):
        for cmd in (self.GRADLE, self.NPM, self.MVN):
            with self.subTest(cmd=cmd):
                card, res = self.card(cmd)
                self.assertTrue(res.facts.get("tests_seen"), res.facts)
                self.assertNotIn("The changes were not checked by running tests", card["not_verified"])

    def test_an_import_check_alone_is_not_a_test_run_on_the_card(self):
        card, res = self.card('python -c "import app; print(app.total([1, 2]))"', "exit code 0\n3")
        self.assertFalse(res.facts.get("tests_seen"))
        self.assertIn("The changes were not checked by running tests", card["not_verified"])

    def test_the_classifier_itself(self):
        for cmd in (self.GRADLE, self.NPM, self.MVN, "python -m pytest -q", "go test ./...", "node app.test.js", "gradlew.bat :app:testReleaseUnitTest"):
            self.assertTrue(is_test_command(cmd), cmd)
        for cmd in ("gradlew.bat assembleDebug -x testDebugUnitTest", 'python -c "import app"', "echo 5 passed in 0.1s", "mvn package"):
            self.assertFalse(is_test_command(cmd), cmd)
        self.assertTrue(_test_command('python -c "import app"'), "the judge still counts an import check as a check")
        self.assertTrue(_test_command(self.GRADLE))

    def test_the_test_runner_pattern_is_unchanged(self):
        from trigami.gate import _TEST_RUNNER
        self.assertFalse(_TEST_RUNNER.search("gradlew.bat testDebugUnitTest"), "the end rerun's own rule is left alone")


class StaleRuleTests(unittest.TestCase):
    """The expected commands of the two cap-path replays, worked out from the recorded order by the rule (the check command run most often
    since its last change, ties: the most recent)."""

    def worked_out(self, key):
        d = FX[key]
        steps = d["pre"] + d["mid"] + d["round"]
        runs: dict[str, dict] = {}
        chg = 0
        seq = 0
        for s in steps:
            if s["k"] == "w":
                if not _is_noise(s["path"]) and not s["path"].lower().endswith(".md"):
                    chg += 1
            else:
                cmd = " ".join(s["cmd"].split())
                if is_test_command(cmd):
                    seq += 1
                    r = runs.setdefault(cmd, {"n": 0})
                    r.update(n=r["n"] + 1, chg=chg, seq=seq, raw=s["cmd"].strip())
        stale = [r for r in runs.values() if r["chg"] < chg]
        return max(stale, key=lambda r: (r["n"], r["seq"]))["raw"] if stale else None

    def test_pocketledger2(self):
        self.assertEqual(self.worked_out("pocketledger2"), PL_STALE)

    def test_linkshort1(self):
        self.assertEqual(self.worked_out("linkshort1"), LS_STALE)


class SmallPieceTests(unittest.TestCase):
    def test_gap_message_no_longer_asks_for_the_answer_to_the_notes(self):
        msg = goldfish.gap_message(["a gap"])
        self.assertNotIn("say why in your answer", msg)
        self.assertIn("If a note is wrong, leave the code as it is.", msg)
        self.assertNotIn("Your final answer goes to the person, who never saw these notes", msg)
        self.assertEqual(msg.count(OWNER_LINE), 1, "build 97: the shared owner line replaces that sentence")

    def test_hold_message_joins_a_user_message_and_never_adds_a_second_one(self):
        fake = types.SimpleNamespace(_keep_reply=Agent._keep_reply)
        text_mode = [{"role": "system", "content": "s"}, {"role": "user", "content": "Tool result: ok"}]
        Agent._hold_message(fake, text_mode, None, "Run it again.")
        self.assertEqual([m["role"] for m in text_mode], ["system", "user"])
        self.assertEqual(text_mode[-1]["content"], "Tool result: ok\n\n" + owner_note("Run it again."))  # build 97: every held ending carries the owner line
        native = [{"role": "system", "content": "s"}, {"role": "tool", "content": "ok"}]
        Agent._hold_message(fake, native, None, "Run it again.")
        self.assertEqual([m["role"] for m in native], ["system", "tool", "user"], "no turn: no reply is kept")
        turn = AssistantTurn(text="Done.")
        normal = [{"role": "system", "content": "s"}, {"role": "user", "content": "goal"}]
        Agent._hold_message(fake, normal, turn, "Run it again.")
        self.assertEqual([m["role"] for m in normal], ["system", "user", "assistant", "user"])

    def test_the_activity_page_has_words_for_the_skip_row(self):
        js = (Path(__file__).resolve().parent.parent / "trigami" / "ui" / "static" / "activity.js").read_text(encoding="utf-8")
        self.assertIn('"hold_skipped": ["Checked the finished work"', js)


if __name__ == "__main__":
    unittest.main()
