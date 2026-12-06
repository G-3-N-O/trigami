"""Build 97: replays first. The end holds get room at the step limit, and the answer says when REPORT.md came before the last test run.

The case behind it is PocketLedger 3 (Android, run on 1.21.11, docs/builds/BUILD96_QA_2026-11-24.md, "PocketLedger 3"): the step limit had been
raised 150 to 200, the finish check looked at step 190 and its 15-step fix round (191 to 205) was let run past the limit (`finishcheck._open_round`
raises `max_steps` to the round's end). The model never answered again. At the cap ending `Agent._end_holds` wrote `hold_skipped` "too close to
step limit" (room guard: fewer than 3 steps left), so the stale-report hold did not fire: REPORT.md (written at 11:53:46) said 110 tests, the last
full test run (11:59:21) came after it and the measured count was 116.

What these tests expect (new behavior, so several fail on the build 96 code, on purpose; none is marked expectedFailure):
  1. When an end hold is due and fewer than 3 steps remain, the limit rises to step + 3, once per run segment, so the hold fires. Nothing else
     (`_maybe_extend`, the help steps) adds more: the run ends at the round's end + 3 when the model keeps working.
  2. When the answer is accepted (or the cap ending closes the run) and REPORT.md was last written before the last test run, the final text
     carries one end note line about it. The note quotes a test count only when the judge parsed that count from the run's recorded output.
     The exact wording is not decided yet: it lives in END_NOTE_LINE and COUNT_PHRASE below, in one place.

Outputs are synthesized and count-free for Gradle (the real Gradle output of the PocketLedger runs names no test count in the lines the model kept);
node and npm test commands give the TAP lines a `Select-String "tests |pass |fail |not ok"` filter leaves (`# tests 91`: 91 is the count measured by
the real LinkShort check; the line is synthesized to match it). `evidence.find_test_summary` reads only unittest ("Ran N tests in Xs OK") and pytest
("N passed in Xs") summaries: it returns '' for the Gradle output and for the TAP lines, so a count in an end note for those runs comes from a
different parser (the one the implementer adds), not from `find_test_summary`.
Set B97_DUMP to a file path to append each replay's name, final_held rows, hold_skipped rows, steps and the last 600 characters of the final text
as JSON lines (the old-versus-new comparison)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from unittest import mock

from trigami.agent import Agent
from trigami.growth import _is_noise, _test_command

from .gate_helpers import call, say
from .test_build74_finish_check import FcCase, FcModel
from .test_build96_end_holds import (FX, LS_BUILD, LS_STALE, PASS_LINE, PL_LAST, PL_STALE, TASK, ReplayCase, RowsMixin, is_test_command, turns)

FX97 = json.loads((Path(__file__).with_name("fixtures_build97_runs.json")).read_text(encoding="utf-8"))

# ---- the expected wording of the end note, in ONE place (the implementer adjusts these two when the wording is final) --------------------------
END_NOTE_LINE = re.compile(r"^[^\n]*REPORT\.md[^\n]*$", re.M)  # the one line of the final text that is about REPORT.md
COUNT_PHRASE = re.compile(r"\d+\s*(?:of\s*\d+\s*)?(?:tests?|passed)\b", re.I)  # a test count as a person would write it ("116 tests", "91 passed")


def end_note(final: str) -> str | None:
    """The end note's line (with the command names in backticks) or None when the final text has none."""
    m = END_NOTE_LINE.search(final or "")
    return m.group(0) if m else None


def without_code(line: str) -> str:
    return re.sub(r"`[^`]*`", "", line)


# ---- synthesized outputs ----------------------------------------------------------------------------------------------------------------------
GRADLE_OK = "exit code 0\n> Task :app:testDebugUnitTest\n\nBUILD SUCCESSFUL in 41s\n42 actionable tasks: 6 executed, 36 up-to-date"
TAP_OK = "exit code 0\n# tests 91\n# pass 91\n# fail 0"  # synthesized to match the measured count of the real LinkShort check (91)
UNITTEST_OK = "exit code 0\nRan 24 tests in 0.312s\n\nOK"
PYTEST_OK = "exit code 0\n5 passed in 0.12s"
GO_OK = "exit code 0\nok  \tlogsift\t0.412s"
SCRIPT_OK = "exit code 0\nall checks passed"
OK_LINE = "exit code 0\nok"


def realistic(cmd: str, hints=()) -> str:
    """What a passing test command printed, in the shape its tool prints it; `ok` for any command that is not a check."""
    if any(h in cmd for h in hints):
        return PASS_LINE  # a command whose recorded output carried a score (MiniJSON 2's grade.py): the build 96 line, so the rows stay the same
    if not is_test_command(cmd):
        return OK_LINE
    low = cmd.lower()
    if "gradle" in low or ".ps1" in low:
        return GRADLE_OK
    if "node " in low or "npm" in low:
        return TAP_OK
    if "pytest" in low:
        return PYTEST_OK
    if "unittest" in low:
        return UNITTEST_OK
    if "go test" in low:
        return GO_OK
    return SCRIPT_OK


def worked_out(steps: list[dict]) -> dict:
    """The commands the end holds name, worked out from a recorded step list by the judge's rules: `last` (the newest check run, as typed),
    `stale` (the check run most often whose project files changed after its last run, ties: the most recent: the stale-check hold's command)
    and `report_cmd` (the check run most often since the newest REPORT.md write, ties: the most recent: the stale-report hold's command)."""
    runs: dict[str, dict] = {}
    seq = chg = 0
    report_at = None
    for s in steps:
        if s["k"] == "w":
            if s["path"].lower().rsplit("/", 1)[-1] == "report.md":
                report_at = seq
            elif not _is_noise(s["path"]) and not s["path"].lower().endswith(".md"):
                chg += 1
        elif _test_command(s["cmd"]):
            seq += 1
            r = runs.setdefault(" ".join(s["cmd"].split()), {"n": 0})
            r.update(n=r["n"] + 1, seq=seq, chg=chg, raw=s["cmd"].strip())
    stale = [r for r in runs.values() if r["chg"] < chg]
    after = [r for r in runs.values() if report_at is not None and r["seq"] > report_at]
    pick = lambda rs: max(rs, key=lambda r: (r["n"], r["seq"]))["raw"] if rs else None  # noqa: E731
    return {"last": max(runs.values(), key=lambda r: r["seq"])["raw"] if runs else None, "stale": pick(stale), "report_cmd": pick(after)}


def _dump97(name: str, held, skipped, steps, final) -> None:
    path = os.environ.get("B97_DUMP")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"run": name, "final_held": held, "hold_skipped": skipped, "steps": steps, "final_tail": (final or "")[-600:]}) + "\n")


class Replay97(ReplayCase):
    """ReplayCase with the realistic outputs, a round cap of the test's choosing and the B97 dump."""

    def shell_fn(self, hints=(), effects=()):
        count = [0]

        def run(cmd: str) -> str:
            for needle, rel in effects:
                if needle in cmd:
                    count[0] += 1
                    target = self.root / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(f"// changed by the command, time {count[0]}\n", encoding="utf-8")
            return realistic(cmd, hints)
        return run

    def replay(self, name, d, tail, *, cap=None, max_steps=None, hints=()):
        """The recorded steps: `pre`, the first answer, `mid`, the answer to the notes, the finish check's first look, `round`, then `tail` (the
        model's turns after the round's recorded steps). `cap` is the round's step cap (default: the round's length, at least 5)."""
        cap = cap or max(5, len(d["round"]))
        self.tune(finish_check_steps=cap)
        self.first_look = len(d["pre"]) + len(d["mid"]) + 2
        self.round_end = self.first_look + cap
        script = (turns(d["pre"], "pre") + [say("Done: the first answer.")] + turns(d["mid"], "mid") + [say("Done: the notes are answered.")]
                  + turns(d["round"], "round") + tail)
        self.model = FcModel(script, ["R1 | the stated requirement | none", "R1 | the stated requirement | none"])
        agent = self.build(self.model, shell=self.shell_fn(hints), max_steps=max_steps or 2000, stall_steps=5000)
        res = agent.run(TASK)
        self.agent = agent
        _dump97(f"{name}:{self._testMethodName}", self.held_rows(), self.skip_rows(), res.steps, res.final)
        return res


def busy(n: int, start: int = 0) -> list:
    return [call("shell", command=f"echo busy {start + i}") for i in range(n)]


# ---- PocketLedger 3 ---------------------------------------------------------------------------------------------------------------------------
PL3 = FX97["pocketledger3"]
PL3_ALL = PL3["pre"] + PL3["mid"] + PL3["round"]
PL3_LAST_TEST = r".\gradlew.bat assembleDebug testDebugUnitTest"  # the last full test run (11:59:21), after the last project file change
# The check run most often among those whose project files changed after their last run: the test script, run three times (twice by its full path,
# once as `.\.scratch\run_tests.ps1`), the last time at step 131 of the recording, before CategoriesTest.kt was written in the round.
PL3_STALE_SCRIPT = r'powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Users\you\Trigami\PocketLedger 3\.scratch\run_tests.ps1"'
PL3_ROUND_CAP = 15  # finish_check_steps as the run had it


def only_late_checks(d: dict) -> dict:
    """The same run without the test commands that ran before the round (the round's own commands stay): every check left ran after the last
    project file change (CategoriesTest.kt), so no check is stale and the stale-report hold is the one that applies."""
    keep = lambda steps: [s for s in steps if not (s["k"] == "s" and _test_command(s["cmd"]))]  # noqa: E731
    return {"pre": keep(d["pre"]), "mid": keep(d["mid"]), "round": d["round"]}


class PL3Base(Replay97):
    D = PL3

    def pl3(self, tail):
        # the limit sits 10 steps above the finish check's first look (190 of 200 in the real run); the round (cap 15) raises it to its own end
        first_look = len(self.D["pre"]) + len(self.D["mid"]) + 2
        return self.replay("pocketledger3", self.D, tail, cap=PL3_ROUND_CAP, max_steps=first_look + 10)

    def fill(self):
        """Busy steps that bring the recorded round steps up to the cap (the real round used 15 steps)."""
        return PL3_ROUND_CAP - len(self.D["round"])

    def all_steps(self):
        return self.D["pre"] + self.D["mid"] + self.D["round"]


class PocketLedger3Tests(PL3Base):
    """The faithful replay. Old code (build 96): one `hold_skipped` "too close to step limit", no `final_held` from the stale part, 129 steps."""

    def test_the_fixture_has_the_shape_of_the_real_run(self):
        self.assertEqual((len(PL3["pre"]), len(PL3["mid"]), len(PL3["round"])), (98, 14, 11))
        last = max(i for i, s in enumerate(PL3_ALL) if s["k"] == "w" and not s["path"].startswith(".scratch/") and not s["path"].endswith(".md"))
        self.assertIn("CategoriesTest.kt", PL3_ALL[last]["path"], "the last project file change is the test file the round wrote")
        self.assertTrue(any(s["k"] == "w" and s["path"].endswith("CategoriesTest.kt") for s in PL3["round"]), "written in the round")
        reports = [i for i, s in enumerate(PL3_ALL) if s["k"] == "w" and s["path"] == "REPORT.md"]
        tests = [i for i, s in enumerate(PL3_ALL) if s["k"] == "s" and is_test_command(s["cmd"])]
        self.assertEqual(len(reports), 1)
        self.assertLess(reports[0], len(PL3["pre"]), "REPORT.md was written before the goldfish review")
        self.assertGreater(tests[-1], last, "the last test run came after the last project file change")
        self.assertGreater(tests[-1], reports[0], "and after REPORT.md")
        self.assertEqual(PL3_ALL[tests[-1]]["cmd"], PL3_LAST_TEST)
        w = worked_out(PL3_ALL)
        self.assertEqual(w["last"], PL3_LAST_TEST)
        # Not what the audit's reading suggested: an earlier check command (the test script) also ran before CategoriesTest.kt, so by the
        # stale-check rule (any check run whose files changed after its last run) the stale check applies, and it comes before the stale report.
        self.assertEqual(w["stale"], PL3_STALE_SCRIPT)
        self.assertEqual(w["report_cmd"], PL3_LAST_TEST)
        self.assertNotIn("quant", json.dumps(PL3).lower(), "no account name in the recorded paths")

    def test_the_realistic_outputs_name_no_count_the_old_parser_could_read(self):
        from trigami.evidence import find_test_summary
        for out in (GRADLE_OK, TAP_OK):
            self.assertEqual(find_test_summary(out), "", out)
        self.assertEqual(find_test_summary(UNITTEST_OK), "Ran 24 tests: OK")
        self.assertEqual(find_test_summary(PYTEST_OK), "5 passed")

    def test_the_end_hold_fires_at_the_cap_and_the_run_ends_three_steps_later_with_a_report_note(self):
        res = self.pl3(busy(self.fill() + 12))  # the model never answers again
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertTrue(res.final.startswith("Done: the notes are answered."), "the answer from before the round")
        self.assertEqual(self.held_rows(), [("stale_check", PL3_STALE_SCRIPT)], "one hold, on the stale test script (the stale check comes first)")
        self.assertEqual(self.skip_rows(), [("already held", PL3_STALE_SCRIPT)], "the hold was used; the cap ending after it writes the one skip row")
        self.assertEqual(self.round_end, len(PL3["pre"]) + len(PL3["mid"]) + 2 + PL3_ROUND_CAP)
        self.assertEqual(res.steps, self.round_end + 3, "the limit rose to the cap + 3 once and nothing added more")
        self.assertEqual(self.agent.max_steps, self.round_end + 3)
        note = end_note(res.final)
        self.assertIsNotNone(note, res.final[-600:])
        self.assertIn(f"`{PL3_LAST_TEST}`", note, "names the last test run")
        self.assertIsNone(COUNT_PHRASE.search(without_code(note)), f"a count read from Gradle output that names none: {note}")
        self.assertEqual(len(END_NOTE_LINE.findall(res.final)), 1, "one line, once")

    def test_a_model_that_reruns_the_script_writes_the_report_and_answers_is_accepted_with_no_note(self):
        res = self.pl3(busy(self.fill()) + [call("shell", command=PL3_STALE_SCRIPT), call("write_file", path="REPORT.md", content="# fixed\n"),
                                            say("Done: the report matches the run.")])
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertTrue(res.final.startswith("Done: the report matches the run."), res.final[:200])
        self.assertEqual(self.held_rows(), [("stale_check", PL3_STALE_SCRIPT)])
        self.assertEqual(self.skip_rows(), [("already held", PL3_STALE_SCRIPT)], "the accepted answer after the hold")
        self.assertLessEqual(res.steps, self.round_end + 3)
        self.assertIsNone(end_note(res.final), "REPORT.md is newer than the last test run: nothing to say")


class PocketLedger3ReportOnlyTests(PL3Base):
    """PocketLedger 3 without the checks that ran before the round, so that no check is stale and the stale-report hold is the one that applies
    (the case the audit's reading named: REPORT.md written, then a full test run, no project file changed after it)."""
    D = only_late_checks(PL3)

    def test_the_variant_has_no_stale_check(self):
        w = worked_out(self.all_steps())
        self.assertIsNone(w["stale"])
        self.assertEqual(w["last"], PL3_LAST_TEST)
        self.assertIsNotNone(w["report_cmd"])

    def test_a_stale_report_is_held_at_the_cap_and_the_run_ends_three_steps_later_with_a_report_note(self):
        res = self.pl3(busy(self.fill() + 12))
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertTrue(res.final.startswith("Done: the notes are answered."), res.final[:200])
        self.assertEqual(self.held_rows(), [("stale_report", worked_out(self.all_steps())["report_cmd"])])
        held = [r for r in self.decisions("final_held") if self.why(r) == "stale_report"]
        self.assertEqual((held[0]["args"] or {}).get("file"), "REPORT.md")
        self.assertEqual(self.skip_rows(), [("already held", None)])
        self.assertEqual(res.steps, self.round_end + 3)
        note = end_note(res.final)
        self.assertIsNotNone(note, res.final[-600:])
        self.assertIn(f"`{PL3_LAST_TEST}`", note)
        self.assertIsNone(COUNT_PHRASE.search(without_code(note)), note)

    def test_a_model_that_writes_the_report_and_answers_after_the_hold_is_accepted_with_no_note(self):
        res = self.pl3(busy(self.fill()) + [call("write_file", path="REPORT.md", content="# fixed\n"), say("Done: the report matches the run.")])
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertTrue(res.final.startswith("Done: the report matches the run."), res.final[:200])
        self.assertEqual(self.held_rows(), [("stale_report", worked_out(self.all_steps())["report_cmd"])])
        self.assertEqual(self.skip_rows(), [("already held", None)], "the accepted answer after the hold")
        self.assertLessEqual(res.steps, self.round_end + 3)
        self.assertIsNone(end_note(res.final), "REPORT.md is newer than the last test run: nothing to say")
        self.assertNotIn("REPORT.md", res.final)


# ---- a made-up run: a raised limit, a round that runs to it, a test file changed after the last test run ---------------------------------------
class MadeUpCapTests(Replay97):
    D = {"pre": [{"k": "w", "path": "app.py"}, {"k": "w", "path": "tests/test_app.py"}, {"k": "s", "cmd": "python -m pytest -q"}],
         "mid": [],
         "round": [{"k": "w", "path": "tests/test_app.py"}]}  # the round edits a test file after the last test run
    CMD = "python -m pytest -q"

    def run_it(self, tail):
        # The limit is set directly (the run's own raise needs an open plan and a passing check near the old limit; not worth building here):
        # configured 11 stands for a raised cap, the first look is at step 5, the round (cap 15) runs to step 20 and raises the limit to it.
        return self.replay("madeup", self.D, tail, cap=15, max_steps=11)

    def test_a_round_that_runs_to_the_cap_gets_exactly_three_more_steps_for_the_stale_check(self):
        res = self.run_it(busy(40))
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertEqual(self.round_end, 20)
        self.assertEqual(self.held_rows(), [("stale_check", self.CMD)])
        self.assertEqual(self.skip_rows(), [("already held", self.CMD)])
        self.assertEqual(res.steps, self.round_end + 3, "exactly 3 more steps, never more")
        self.assertEqual(self.agent.max_steps, self.round_end + 3)
        self.assertTrue(res.final.startswith("Done: the notes are answered."), res.final[:200])
        self.assertIsNone(end_note(res.final), "no REPORT.md in this run")

    def test_the_model_reruns_the_check_in_those_steps_and_answers(self):
        res = self.run_it(busy(14) + [call("shell", command=self.CMD), say("Done again: rerun and answered.")])
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertEqual(self.held_rows(), [("stale_check", self.CMD)])
        self.assertEqual(self.skip_rows(), [("already held", self.CMD)])
        self.assertTrue(res.final.startswith("Done again: rerun and answered."), res.final[:200])
        self.assertEqual(res.steps, self.round_end + 2)


# ---- PocketLedger 2 and LinkShort 1 (cap replays of build 96, with the realistic outputs) -------------------------------------------------------
class CapReplays(Replay97):
    def stale_hold_run(self, key, expected, tail=None, other_holds=()):
        res = self.replay(key, FX[key], tail or [call("shell", command=expected), say("Done again: rerun and answered.")])
        self.assertEqual(res.status, "done", res.final[:400])
        self.assertEqual(self.stale_held(), [("stale_check", expected)])
        self.assertEqual([h for h in self.held_rows() if h not in self.stale_held()], list(other_holds))
        self.assertEqual(self.skip_rows(), [("already held", expected)])
        self.assertTrue(res.final.startswith("Done again: rerun and answered."), res.final[:200])
        self.assertNotIn("Changed after the last check run", res.final)
        # The rerun came after REPORT.md was written and the model did not touch the report: the note applies (build 97 rule: the report was last
        # written before the last test run), naming the rerun. (The manager's first version of this assertion expected no note.)
        self.assertIsNotNone(end_note(res.final), res.final[-600:])
        return res

    def test_pocketledger2_the_cap_ending_is_held_once_on_the_stale_gradle_run(self):
        self.stale_hold_run("pocketledger2", PL_STALE)

    def test_linkshort1_the_cap_ending_is_held_once_on_the_stale_node_run(self):
        self.stale_hold_run("linkshort1", LS_STALE, [call("shell", command=LS_STALE), say("Done again: rerun and answered."), call("shell", command=LS_BUILD),
                                                    call("shell", command="node -e \"require('./dist/src/options.js')\""), say("Done again: rerun and answered.")],
                            other_holds=[("stale_build", None)])

    def never_answers(self, key, expected_hold, last):
        d = FX[key]
        round_end = len(d["pre"]) + len(d["mid"]) + 2 + max(5, len(d["round"]))
        res = self.replay(key, d, busy(12), max_steps=round_end + 4)
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertTrue(res.final.startswith("Done: the notes are answered."), res.final[:200])
        self.assertEqual(self.held_rows(), [("stale_check", expected_hold)])
        self.assertEqual(self.skip_rows(), [("already held", expected_hold)])
        if last:
            self.assertIn(f"Changed after the last check run (`{last}`)", res.final)
        self.assertEqual(res.steps, round_end + 4)
        return res

    def test_pocketledger2_never_answers_the_final_text_names_the_report_and_no_count(self):
        res = self.never_answers("pocketledger2", PL_STALE, PL_LAST)
        note = end_note(res.final)
        self.assertIsNotNone(note, res.final[-600:])
        self.assertIn(f"`{worked_out(FX['pocketledger2']['pre'] + FX['pocketledger2']['mid'] + FX['pocketledger2']['round'])['last']}`", note)
        self.assertIsNone(COUNT_PHRASE.search(without_code(note)), note)

    def test_linkshort1_never_answers_the_final_text_names_the_report_and_the_count_91(self):
        res = self.never_answers("linkshort1", LS_STALE, None)
        note = end_note(res.final)
        self.assertIsNotNone(note, res.final[-600:])
        self.assertIn("91", without_code(note), "the TAP lines of the recorded run say `# tests 91`")
        # which command the note names is the implementer's rule; the note must quote one in backticks
        self.assertRegex(note, r"`[^`]+`")


# ---- no note: the report came after the last test run, or there is none -------------------------------------------------------------------------
class NoReportNoteReplays(RowsMixin, FcCase):
    """MiniJSON 2 (REPORT.md written after the last test run), LibraryDesk 1 and LogSift 1 (no report): the same hold and skip rows as build 96
    and no note in the final text."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch("trigami.finishcheck.FinishCheck.skip_reason", return_value="off in these tests"))

    def replay(self, key, hints=(), effects=()):
        d = FX[key]
        script = turns(d["pre"], "pre") + [say("Done: first.")] + turns(d["post"], "post") + [say("Done: second.")]
        model = FcModel(script, [])
        count = [0]

        def run(cmd: str) -> str:
            for needle, rel in effects:
                if needle in cmd:
                    count[0] += 1
                    target = self.root / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(f"// changed by the command, time {count[0]}\n", encoding="utf-8")
            return realistic(cmd, hints)
        agent = self.build(model, shell=run, max_steps=3000, stall_steps=5000)
        self.agent = agent
        res = agent.run(TASK)
        _dump97(f"{key}:{self._testMethodName}", self.held_rows(), self.skip_rows(), res.steps, res.final)
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertEqual(self.held_rows(), [("stale_check", d["held_command"])])
        self.assertEqual(self.skip_rows(), [("already held", d["held_command"])])
        self.assertIsNone(end_note(res.final), res.final[-600:])
        return res

    def test_minijson2_report_written_after_the_last_test_run(self):
        steps = FX["minijson2"]["pre"] + FX["minijson2"]["post"]
        last_report = max(i for i, s in enumerate(steps) if s["k"] == "w" and s["path"].lower().endswith("report.md"))
        last_test = max(i for i, s in enumerate(steps) if s["k"] == "s" and is_test_command(s["cmd"]))  # the strict classifier: the later grade.py runs are checks only by the judge's wider rule
        self.assertGreater(last_report, last_test)
        self.replay("minijson2", hints=("grade.py",))

    def test_librarydesk1_no_report(self):
        self.assertFalse([s for s in FX["librarydesk1"]["pre"] + FX["librarydesk1"]["post"] if s["k"] == "w" and s["path"].lower().endswith("report.md")])
        self.replay("librarydesk1")

    def test_logsift1_no_report(self):
        self.assertFalse([s for s in FX["logsift1"]["pre"] + FX["logsift1"]["post"] if s["k"] == "w" and s["path"].lower().endswith("report.md")])
        self.replay("logsift1", effects=(("go build -o logsift.exe", "logsift.exe"),))


# ---- a run WITH a ceiling: the end hold's 3 steps are the whole allowance (review gap, build 97) -------------------------------------------------
class HoldOverrunAllowanceTests(Replay97):
    """The first final arrives at step == max_steps, so neither the goldfish nor the finish check's first look had room. The stale check holds
    it (limit step + 3). The model's next final inside those 3 steps has step < max_steps, which must NOT start the finish check (round +15) or
    the goldfish send-back (up to +8): the run ends at the original limit + 3 at most."""
    CMD = "python -m pytest -q"
    LIMIT = 5

    def script(self):
        return [call("write_file", path="app.py", content="x = 1\n"), call("write_file", path="tests/test_app.py", content="def test_a():\n    assert True\n"),
                call("shell", command=self.CMD), call("write_file", path="app.py", content="x = 2\n"),  # step 4: a project file changed after the check
                say("Done: the first answer."),  # step 5 == the limit
                call("shell", command=self.CMD),  # step 6, inside the overrun
                say("Done again: rerun and answered.")]  # step 7

    def run_it(self):
        self.tune(finish_check_steps=15)
        self.model = FcModel(self.script(), ["R1 | the stated requirement | none"])
        agent = self.build(self.model, shell=self.shell_fn(), max_steps=self.LIMIT, stall_steps=5000)
        self.assertFalse(agent._no_ceiling(), "a run with a ceiling")
        res = agent.run(TASK)
        self.agent = agent
        return res

    def test_the_answer_inside_the_overrun_is_accepted_with_no_finish_check_and_no_goldfish(self):
        res = self.run_it()
        self.assertEqual(res.status, "done", (res.status, res.final[:300]))
        self.assertTrue(res.final.startswith("Done again: rerun and answered."), res.final[:200])
        self.assertEqual(self.held_rows(), [("stale_check", self.CMD)])
        self.assertEqual(self.skip_rows(), [("already held", self.CMD)])
        self.assertEqual(self.agent.max_steps, self.LIMIT + 3, "the hold set the limit to step + 3 and nothing raised it")
        self.assertLessEqual(res.steps, self.LIMIT + 3)
        self.assertEqual(self.model.fc_calls, [], "no finish check round")
        self.assertEqual([e for e in self.fc_events() if e["status"] != "skipped"], [], "no finish check event but the end summary")
        self.assertFalse(self.agent.goldfish_done, "no goldfish send-back")
        self.assertEqual(self.agent.extra_turns_used, 0)

    def test_without_the_guard_the_gap_is_real(self):
        with mock.patch.object(Agent, "_in_hold_overrun", return_value=False):
            try:
                res = self.run_it()
            except AssertionError:
                return  # the finish check or the goldfish took the model's script off its course: the gap shows
        self.assertTrue(self.model.fc_calls or self.agent.goldfish_done or res.steps > self.LIMIT + 3, "the first look or the goldfish ran")
