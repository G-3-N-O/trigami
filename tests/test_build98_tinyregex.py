"""Build 98: TinyRegex 1 (1.21.12, build 97) replayed through the real Agent loop, Tracker, Ladder and Gate.

The run stalled at step 274 ("no plan step finished in the last 39 steps and every recovery step was tried, twice"), plan 0 of 5, ending with
the question "What should I do about t1.py?" (docs/builds/BUILD97_QA_2026-11-24.md, "TinyRegex 1"; the investigation is in the build 98 QA note).

The fixture (tests/fixtures_build98_runs.json) holds the audit's recorded rows in order: shell commands, writes and edits (an edit is replayed as
a write of new content to the same path), reads, and the one fetch_url (replayed as a read of a stand-in page: both are new look-ups, which the
tracker counts as activity the same way). The audit has no command output, so the outputs are synthesized: every command exits 0 and prints
`ok`, except `.scratch/t1.py` (exit 1, a TypeError traceback), the launches through `.python\python.exe` (exit 1, not recognized) and the final
two `python -I` import checks (exit 1, ModuleNotFoundError). The clock follows the audit's times, so the 45-second rung wait is the real one.
The fallback model is a stand-in that answers every question; the harness search is a stand-in. Nothing touches the network or a model.

Set B98_DUMP to a file path to append what the replay observed as JSON (the old-versus-new comparison).
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from trigami import ladder, track
from trigami.fallback import FallbackEscalator

from .gate_helpers import call, plan_set, say
from .test_b85_stuck import FakeFallback, Model, Stuck

TR = json.loads(Path(__file__).with_name("fixtures_build98_runs.json").read_text(encoding="utf-8"))["tinyregex1"]
TASK = ("Write a regular expression engine in pure Python (package tinyregex, no re module), fixed interface, results equal to re, with 40+ unit "
        "tests, grade.py with 2,000+ random patterns, speed_test.py and REPORT.md.")
T1_FAIL = "exit code 1" + chr(10) + chr(10).join(["'a' 'aaa' (0, 1) ()", "'a*b' 'aaab' None", "'a+b' 'aaab' None", "'a?b' 'b' None", "'[abc]+' 'cbaz' None"])  # prints, then exits 1: no error line (the real question named t1.py alone)
NOT_FOUND = "exit code 1" + chr(10) + "The term '.python" + chr(92) + "python.exe' is not recognized as the name of a cmdlet, function, script file, or operable program."
NO_MODULE = "exit code 1\nModuleNotFoundError: No module named 'tinyregex'"
TAIL_ROWS = 90
ADVICE = "Check how the parser reads a repeat: compare the character to '*' and not to its code point, then run one pattern end to end."


def shell_output(cmd: str) -> str:
    low = cmd.lower().replace("\\", "/")
    if ".python/python.exe" in low:
        return NOT_FOUND
    if ".scratch/t1.py" in low:
        return T1_FAIL
    if low.startswith(("python -i -c", "$env:pythonpath")) and "import tinyregex" in low and "from tinyregex import compile" in low:
        return NO_MODULE
    return "exit code 0\nok"


class TinyRegexReplay(Stuck):
    """`self.obs` holds what the replay saw (see `observe`)."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(FallbackEscalator, "coach_on", return_value=True))  # own hardware, coached by the fallback model
        self.written: dict[str, int] = {}

    @staticmethod
    def body(path: str, version: int) -> str:
        """A file of 300 lines that differs from every other version of it, so a read of one line range differs from a read of another."""
        return "".join(f"# {path} v{version} line {n}\n" for n in range(1, 301))

    def turn_for(self, i: int, row: dict):
        k = row["k"]
        if k == "p":
            return call("no_such_tool_cut_by_length")  # an invalid call: it uses a step and changes nothing
        if k in ("s", "q"):
            return call("shell", command=row["cmd"])
        if k == "w":
            n = self.written[row["path"]] = self.written.get(row["path"], 0) + 1
            return call("write_file", path=row["path"], content=self.body(row["path"], n))
        path = row["path"] if k == "r" else ".scratch/fetched_page.txt"  # a look-up of a page: a stand-in file
        target = self.root / path
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self.body(path, 0), encoding="utf-8")
        args = {"path": path}
        if row.get("start"):
            args.update(start_line=row["start"], end_line=row["end"])
        return call("read_file", **args)

    def run_replay(self, *, extra_rows=(), max_steps=150, fallback_answers=None):
        rows = list(TR["rows"]) + list(extra_rows)
        # After the recorded rows the model goes on as in its last rows (the real run was ended by the harness while it was still working): two
        # edits of the package, then the `python -I` import check that fails, over and over, for up to TAIL_ROWS rows.
        last_t, check = rows[-1]["t"], next(r for r in reversed(rows) if r["k"] == "s")
        cycle = [{"k": "w", "t": last_t, "path": "tinyregex/_api.py"}, {"k": "w", "t": last_t, "path": "tinyregex/_vm.py"}, dict(check, t=last_t)]
        rows += [dict(cycle[j % 3], t=last_t + 3 * j) for j in range(TAIL_ROWS)]
        self.shell_result = None
        shell_calls = []

        def rule(messages, n):
            if n == 1:
                return plan_set(*TR["plan"])
            i = n - 2
            if i >= len(rows):
                return say("I stop here.")
            self.clock.t = 1000.0 + rows[i]["t"]
            if os.environ.get("B98_TRACE"):
                tr = self.agent._tracker
                print("call", n, "prog", tr._last_progress_step, "act", tr._last_activity_step, "slow", tr._last_slow_step, "used", self.agent.ladder.used, "last", self.agent.ladder._last_step, flush=True)
            return self.turn_for(i, rows[i])
        model = Model(rule)
        agent = self.build(model, fallback=FakeFallback(list(fallback_answers or [ADVICE] * 12)), stall_steps=6, max_steps=max_steps)
        agent.unmetered = True
        agent.grow_mode = "on"

        def build_shell(args):
            self.shell_calls += 1
            out = shell_output(str(args.get("command", "")))
            shell_calls.append((getattr(agent, "_cur_step", model.n), str(args.get("command", ""))))
            return out
        agent.executor.toolbox.specs["shell"] = dataclasses.replace(agent.executor.toolbox.specs["shell"], func=build_shell)
        self.model, self.agent, self.shell_log = model, agent, shell_calls
        res = self.run_agent(agent, TASK)
        self.res = res
        return self.observe(res)

    def observe(self, res) -> dict:
        """What happened, in numbers and words that do not depend on the model's wording. Steps are the tracker's step numbers."""
        calls = self.model.calls
        sync_text = "the plan still shows step"
        sync_calls = []  # the model calls whose newest messages carry a plan-sync line the call before did not have
        had = False
        for i, c in enumerate(calls, 1):
            has = any(sync_text in str(m.get("content")) for m in c[-3:])
            if has and not had:
                sync_calls.append(i)
            had = has
        helps = [(d.get("step"), d.get("rung"), d.get("status")) for k, d in self.events if k == "help_step"]
        answers = [s for s, r, st in helps if r == "escalate" and st == "fired"]
        gaps = []  # for each answer: (step of the next help step, shell commands run in between)
        for a in answers:
            nxt = next((s for s, r, st in helps if s > a and r not in ("research",) ), None)
            gaps.append((nxt, sum(1 for n, _cmd in self.shell_log if nxt is not None and a < n <= nxt)))
        tr = self.agent._tracker
        obs = {
            "status": res.status, "steps": res.steps, "plan_done": tr.plan.done_count, "plan_total": tr.plan.total,
            "plan_sync_calls": sync_calls, "answers": answers, "next_help_after_answer": gaps, "help_steps": helps,
            "raised": [(d.get("from"), d.get("to")) for k, d in self.events if k == "limit_raised"],
            "question": (re.search(r"What should I (?:do about|try next)[^?]*\?", res.final or "") or [None])[0],
            "final_head": (res.final or "")[:160],
        }
        path = os.environ.get("B98_DUMP")
        if path:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"test": self._testMethodName, **obs}) + "\n")
        return obs


class TinyRegexExpectations(TinyRegexReplay):
    """The new behavior (build 98), written first and observed failing on the build 97 code (HEAD b363de12; each fix commit removed the
    `expectedFailure` of the tests it fixes). With both fixes the replay gets the plan-sync line at call 50 and again later, no help rung
    after the first answer (the failing t1.py no longer holds the run, so every edit is progress), and goes on to the end of the recorded
    rows (344 steps) instead of ending `stall`. On the build 97 code the replay gives: plan 0 of 5 and no plan-sync line; answers at steps 34,
    245 and 254, the last two with no shell command between them and the next help step 3 steps later; the run ends `stall` at step 263 on
    "no plan step finished in the last 39 steps and every recovery step was tried, twice, with nothing changing", asking "What should I do
    about t1.py?"."""

    def test_the_plan_line_goes_out_while_step_1_is_still_open(self):
        obs = self.run_replay()
        self.assertEqual(obs["plan_done"], 0)
        self.assertTrue(obs["plan_sync_calls"], obs)

    def test_a_scratch_script_is_never_named_as_the_problem(self):
        obs = self.run_replay()
        self.assertNotIn("t1.py", self.res.final, self.res.final[-400:])
        self.assertFalse([h for k, h in self.events if k == "help_step" and "t1.py" in str(h.get("problem", "")) + str(h.get("line", ""))])
        self.assertNotEqual(obs["question"], "What should I do about t1.py?")
        self.assertFalse([d for k, d in self.events if k in ("warning", "loop") and "t1.py" in str(d)], "no warning or loop note names the probe")
        self.assertFalse(self.agent._tracker._holding(), "the failing t1.py runs never held the run")
        self.assertEqual(self.agent._tracker._open_streak().key, "t1.py", "but its failures were recorded")

    def test_a_failing_scratch_script_does_not_end_the_run_as_stall(self):
        obs = self.run_replay()
        self.assertNotEqual(obs["status"], "stall", obs)


_REAL_PROBE = track.Tracker._is_probe


def _probe_off_at_the_build_98_sites(st):
    """Fix 2 switched off: `_is_probe` is False where build 98 added it (the hold, the main streak, the stuck declaration); build 92's uses stay."""
    import sys
    if sys._getframe(1).f_code.co_name in ("<genexpr>", "_holding", "_main_streak", "_note_failure"):
        return False
    return _REAL_PROBE(st)


class AdviceWaitOnTheRealStall(TinyRegexReplay):
    """Fix 3 on the stall of the real run: with fix 2 off (t1.py holds the run as it did) the replay reaches the answers at steps 245 and 254/261.
    The replay runs with no step ceiling (`_no_ceiling()` True, as the real local chat run did), so the advice wait applies."""

    def run_variant(self, advice_wait):
        self.enterContext(mock.patch.object(track.Tracker, "_is_probe", staticmethod(_probe_off_at_the_build_98_sites)))
        self.enterContext(mock.patch.object(track, "SYNC_MAX", 0))  # fix 1 is not what is looked at here
        if advice_wait is not None:
            self.enterContext(mock.patch.object(ladder, "ADVICE_WAIT_STEPS", advice_wait))
        obs = self.run_replay()
        self.assertTrue(self.agent._no_ceiling())
        return obs

    def shells_between(self, a, b):
        return [n for n, _c in self.shell_log if a < n <= b]

    def test_without_the_wait_answer_3_follows_answer_2_with_no_command_between(self):
        obs = self.run_variant(0)  # the build 97 behavior: 3 calls
        self.assertEqual(obs["answers"][1:], [245, 254])
        self.assertEqual(self.shells_between(245, 254), [])
        self.assertEqual(obs["status"], "stall")

    def test_with_the_wait_the_rung_after_the_answer_waits_for_a_command(self):
        obs = self.run_variant(None)
        self.assertEqual(obs["answers"][1:], [245, 261])
        after = next(s for s, r, st in obs["help_steps"] if s > 245 and r != "research")
        self.assertEqual(after, 255, "the next rung came with the first shell command after the answer (step 255), not 3 calls later (248)")
        self.assertEqual(self.shells_between(245, 255), [255])
        self.assertTrue(self.shells_between(245, 261), "a command ran between answer 2 and answer 3")
        self.assertEqual(obs["status"], "stall")


if __name__ == "__main__":
    unittest.main()
