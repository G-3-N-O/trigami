"""Build 90: on a run whose main model is on own hardware, the fallback model only COACHES.

  * every stuck, stalled or unsure help from the fallback model is a question; its answer goes to the local model as advice and is never a
    turn of the run (no tool call, no final answer, no step); the ladder's hand-off rung is skipped;
  * the brief carries the failing command, the end of its output, the code and the failing check's own script (even under .scratch);
  * while that help is available the run does not end as "stuck": after the advice a check that still fails is set aside, named in the final
    text, and the run goes on; with the gate off (no fallback, daily limit, declined, Private mode, a cloud model) nothing changes.

Real Agent loop, Tracker, Ladder, FallbackProvider and FallbackEscalator; the local model (a script), the shell result, the web search and the
fallback model are stand-ins. Nothing here touches the network, an engine, the real config home or the real credential store.
The replay uses tests/data/b90_coach_run7.jsonl: the tool calls (command or path only) of the 1.21.4 run on a local model that got stuck on
`python .scratch\\t_btree.py` ("MISMATCH after 3000 deletes"), up to its first question to the fallback model.
"""

from __future__ import annotations

import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from trigami import handfile, track
from trigami.fallback import (COACH_CLOSING, RUN_MAX_HINTS, STALL_SYSTEM, DayCounter, FallbackConfig, FallbackEscalator, FallbackProvider,
                              build_stuck_brief)
from trigami.gate import Gate
from trigami.helpsteps import HelpSteps
from trigami.ladder import COACH_LABEL, ESCALATION_LABEL as CLOUD_LABEL, EscalationRequest, Ladder, LadderConfig
from trigami.providers import AssistantTurn
from trigami.tools import Toolbox

from .gate_helpers import call, plan_set, say
from .test_b85_stuck import CHECK, FAIL, FakeFallback, Model, Stuck, check, edit, loop_rule

DATA = Path(__file__).with_name("data") / "b90_coach_run7.jsonl"
REPLAY_OUT = os.environ.get("TRIGAMI_B90_REPLAY_OUT", r"C:\tmp\trigami-scratch\b90\replay_coach.txt")
MISMATCH = "exit code 1\nMISMATCH after 3000 deletes"
ADVICE = "In btree.py, function delete: merge the leaf with its sibling before you drop the separator key. Change VERSION old -> new."
ASIDE_WORDS = "still fails after the advice. This piece is not solved. Set it aside"
ESCALATION_LABEL = "[ADVICE from Claude for the failing check. Act on it: make the change yourself."  # what the local model is given on a local run


class SpyFallback:
    """A stand-in fallback model that records every call (messages and tools) and answers from a list."""

    def __init__(self, answers=(ADVICE,)):
        self.answers, self.calls, self.tools = list(answers), [], []
        self.tool_calls_returned = 0  # tool calls the stand-in ever returned (it never touches a file either)

    def chat(self, messages, tools, **kw):
        self.calls.append(list(messages))
        self.tools.append(tools)
        turn = AssistantTurn(text=self.answers.pop(0) if self.answers else "Try the simplest version.")
        self.tool_calls_returned += len(turn.tool_calls or [])
        return turn

    def close(self):
        pass


def provider(model, fb, home, *, local=True, **cfg):
    cfg = {"model": "claude", "on_stuck": True, "mode": "auto", "daily_cap": 30, **cfg}
    p = FallbackProvider(model, "local", lambda: fb, "Claude", FallbackConfig(**cfg), DayCounter(home), None)
    p.main_local = local
    return p


class Unit(unittest.TestCase):
    def setUp(self):
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        self.home = Path(self._home.name)

    # ---- advice only -------------------------------------------------------------------------------------------------------------
    def test_a_local_run_never_gets_a_turn_from_the_fallback_on_the_stuck_path(self):
        fb = SpyFallback(["Use the sibling.", "Try again."])
        model = Model(lambda m, n: AssistantTurn(text=f"local reply {n}"))
        p = provider(model, fb, self.home)
        for _ in range(2):  # the second stuck round used to be a step by the fallback model
            p._bad, p._stuck_asked = 3, False
            turn = p.chat([{"role": "user", "content": "go"}], [], temperature=0)
            self.assertTrue(turn.text.startswith("local reply"), turn.text)
            self.assertEqual(turn.model, "local")
            self.assertFalse(turn.tool_calls)
        self.assertEqual(len(fb.calls), 2)
        self.assertEqual(fb.tools, [None, None], "both were questions: no tools")
        self.assertEqual(fb.calls[0][0]["content"], STALL_SYSTEM)

    def test_a_cloud_main_model_keeps_the_step_by_the_fallback(self):
        fb = SpyFallback(["Use the sibling.", "FALLBACK STEP TEXT"])
        model = Model(lambda m, n: AssistantTurn(text=f"main reply {n}"))
        p = provider(model, fb, self.home, local=False)
        p._bad = 3
        p.chat([{"role": "user", "content": "go"}], [])
        p._bad, p._stuck_asked = 3, False
        turn = p.chat([{"role": "user", "content": "go"}], [])
        self.assertEqual(turn.text, "FALLBACK STEP TEXT")
        self.assertEqual(turn.model, "Claude")

    def test_an_armed_hand_off_is_dropped_on_a_local_run(self):
        fb = SpyFallback()
        p = provider(Model(lambda m, n: AssistantTurn(text="local")), fb, self.home)
        p._force_handoff = "the run stalled"
        turn = p.chat([{"role": "user", "content": "go"}], [])
        self.assertEqual((turn.text, fb.calls, p._force_handoff), ("local", [], ""))

    def test_ask_for_help_on_a_local_run_is_always_a_question_never_a_step(self):
        fb = SpyFallback(["First answer.", "Second answer."])
        p = provider(Model(lambda m, n: AssistantTurn(text="x")), fb, self.home)
        p._last_messages = [{"role": "user", "content": "task"}]
        first = p.ask_for_help({"question": "which way?"})
        self.assertIn("First answer.", first)
        p._help_used = False
        second = p.ask_for_help({"question": "and now?"})
        self.assertIn("Second answer.", second)
        p._help_used = False
        third = p.ask_for_help({"question": "again?"})  # the question allowance is used up: no step instead
        self.assertTrue(third.startswith("error:"), third)
        self.assertEqual(fb.tools, [None, None])
        self.assertEqual(RUN_MAX_HINTS, 2)

    def test_next_stuck_help_is_a_question_then_spent_never_a_step(self):
        p = provider(Model(lambda m, n: AssistantTurn(text="x")), SpyFallback(), self.home)
        self.assertEqual(p.next_stuck_help(), "question")
        p._question_sent, p._run_hints = True, 1
        self.assertEqual(p.next_stuck_help(), "question")
        p._run_hints = 2
        self.assertEqual(p.next_stuck_help(), "spent")
        p.main_local = False
        self.assertEqual(p.next_stuck_help(), "step" if p._run_steps < 1 else "spent")

    def test_the_hand_off_rung_is_skipped_on_a_local_run_and_armed_on_a_cloud_one(self):
        for local, armed in ((True, False), (False, True)):
            p = provider(Model(lambda m, n: AssistantTurn(text="x")), SpyFallback(), self.home, local=local)
            esc = FallbackEscalator(p)
            lad = Ladder(LadderConfig(escalation=True, handoff=True), escalator=esc)
            out = lad._handoff(1, 0, "goal", "step")
            self.assertEqual(bool(p._force_handoff), armed)
            self.assertEqual(out is not None, armed)
            if not armed:
                self.assertIn("advice only", lad.skips["handoff"])
                self.assertIn("advice only", lad._line)
                self.assertFalse(esc.handoff(EscalationRequest("g", "s", "r", 1)))

    # ---- the gate ----------------------------------------------------------------------------------------------------------------
    def test_the_gate(self):
        def gate(local=True, **cfg):
            p = provider(Model(lambda m, n: AssistantTurn(text="x")), SpyFallback(), self.home, local=local, **cfg)
            return p, FallbackEscalator(p)
        p, esc = gate()
        self.assertTrue(esc.coach_on())
        self.assertFalse(gate(local=False)[1].coach_on(), "a cloud main model")
        self.assertFalse(gate(on_stuck=False)[1].coach_on(), "stuck help switched off")
        p, esc = gate()
        p.private = object()
        self.assertFalse(esc.coach_on(), "Private mode")
        for outcome in ("declined", "timeout", "capped", "failed"):
            p, esc = gate()
            p.last_outcome = outcome
            self.assertFalse(esc.coach_on(), outcome)
        p, esc = gate(daily_cap=2)
        self.assertTrue(esc.coach_on())
        p.counter.take(2)
        p.counter.take(2)
        self.assertFalse(esc.coach_on(), "the daily limit is reached")
        p, esc = gate()
        p._card_timeouts = 2
        self.assertFalse(esc.coach_on(), "two cards nobody answered")

    # ---- the brief and the files -------------------------------------------------------------------------------------------------
    def make_project(self):
        root = Path(self.home) / "proj"
        (root / ".scratch").mkdir(parents=True)
        (root / "minisql").mkdir()
        (root / "minisql" / "btree.py").write_text("def delete(tree, key):\n    return tree.pop(key)\n", encoding="utf-8")
        (root / ".scratch" / "t_btree.py").write_text("from minisql.btree import delete\nprint('MISMATCH after 3000 deletes')\n", encoding="utf-8")
        (root / ".scratch" / "other.py").write_text("print('other')\n", encoding="utf-8")
        (root / ".env").write_text("KEY=1\n", encoding="utf-8")
        return root, Toolbox(root, trust_env=False).guard

    def test_the_allowance_lets_exactly_the_checks_script_through(self):
        root, guard = self.make_project()
        script = ".scratch" + chr(92) + "t_btree.py"
        self.assertIsNone(handfile.project_file(root, script, guard), "refused without the allowance")
        self.assertIsNotNone(handfile.project_file(root, script, guard, allow=script))
        self.assertIsNotNone(handfile.project_file(root, ".scratch/t_btree.py", guard, allow=script), "either slash")
        self.assertIsNone(handfile.project_file(root, ".scratch/other.py", guard, allow=script), "no other .scratch file")
        self.assertIsNone(handfile.project_file(root, "../outside.py", guard, allow="../outside.py"), "no ..")
        (Path(self.home) / "outside.py").write_text("x = 1\n", encoding="utf-8")
        self.assertIsNone(handfile.project_file(root, "../outside.py", guard, allow="../outside.py"), "no .. even when the file exists")
        absolute = str(root / ".scratch" / "t_btree.py")
        self.assertIsNotNone(handfile.project_file(root, absolute, guard, allow=absolute), "an absolute script path under the project, as commands often type it")
        self.assertIsNone(handfile.project_file(root, ".env", guard, allow=".env"), "a secret name stays refused")
        outside = Path(self.home) / "outside.py"
        outside.write_text("x = 1\n", encoding="utf-8")
        self.assertIsNone(handfile.project_file(root, str(outside), guard, allow=str(outside)), "outside the project")
        self.assertIsNone(handfile.project_file(root, ".scratch/t_btree.py", None, allow=script), "no guard, nothing")
        (root / ".git").mkdir()
        (root / ".git" / "x.py").write_text("x\n", encoding="utf-8")
        self.assertIsNone(handfile.project_file(root, ".git/x.py", guard, allow=".git/x.py"), "only .scratch is lifted")
        link = root / ".scratch" / "lnk.py"
        try:
            os.link(root / "minisql" / "btree.py", link)
        except OSError:
            link = None
        if link is not None:
            self.assertIsNone(handfile.project_file(root, ".scratch/lnk.py", guard, allow=".scratch/lnk.py"), "a hard link")
        self.assertEqual(handfile.command_script("cd x; python .scratch" + chr(92) + "t_btree.py 2>&1 | Select -Last 5"), ".scratch" + chr(92) + "t_btree.py")
        text, names = handfile.file_block(root, [script], 3000, max_files=1, guard=guard, allow=script)
        self.assertEqual(names, [".scratch/t_btree.py"])
        self.assertIn("MISMATCH", text)

    def test_the_brief_carries_the_command_the_output_the_code_and_the_script_only_when_coaching(self):
        root, guard = self.make_project()
        fail = {"cmd": "python .scratch" + chr(92) + "t_btree.py", "err": "", "raw": "MISMATCH after 3000 deletes", "tail": "", "n": 6}
        text, labels, sizes = build_stuck_brief("Q?", fail, root, ["minisql/btree.py", ".scratch/other.py"], guard, coach=True)
        self.assertIn("python .scratch", text)
        self.assertIn("MISMATCH after 3000 deletes", text)
        self.assertIn("def delete(tree, key)", text)
        self.assertIn("from minisql.btree import delete", text, "the check's own script")
        self.assertNotIn("print('other')", text)
        self.assertTrue(text.rstrip().endswith(COACH_CLOSING))
        self.assertIn("script", sizes)
        plain, _l, plain_sizes = build_stuck_brief("Q?", fail, root, ["minisql/btree.py"], guard)
        self.assertNotIn("from minisql.btree import delete", plain)
        self.assertNotIn("script", plain_sizes)

    def test_a_failure_with_no_frame_gets_the_function_the_script_calls_and_its_helpers_in_call_order(self):
        root = Path(self.home) / "proj2"
        (root / ".scratch").mkdir(parents=True)
        (root / "pkg").mkdir()
        (root / "pkg" / "tree.py").write_text(
            "def encode_key(k):\n    return str(k).encode()\n\n\n"
            "class Tree:\n    def insert(self, k):\n        self.keys.append(encode_key(k))\n\n"
            "    def delete(self, k):\n        self._drop_separator(k)\n        self.keys.remove(k)\n        self._fix_up()\n\n"
            "    def _fix_up(self):\n        self.count -= 1\n\n"
            "    def _drop_separator(self, k):\n        self.seps.discard(k)\n\n"
            "    def _unrelated(self):\n        return 0\n", encoding="utf-8")
        (root / ".scratch" / "t_tree.py").write_text(
            "from pkg.tree import Tree\nt = Tree()\nfor k in range(10):\n    t.insert(k)\nfor k in range(10):\n    t.delete(k)\n"
            "print('MISMATCH after 10 deletes')\n", encoding="utf-8")
        guard = Toolbox(root, trust_env=False).guard
        fail = {"cmd": "python .scratch" + chr(92) + "t_tree.py", "err": "", "raw": "MISMATCH after 10 deletes", "tail": "", "n": 6}
        text, labels, sizes = build_stuck_brief("Q?", fail, root, ["pkg/tree.py"], guard, coach=True)
        code = text.split("The relevant code", 1)[1].split("The failing check's own script", 1)[0]
        self.assertIn("def delete(self, k)", code)
        self.assertLess(code.index("def delete"), code.index("def _drop_separator"), "the function first, then its helpers in call order")
        self.assertLess(code.index("def _drop_separator"), code.index("def _fix_up"))
        self.assertNotIn("def encode_key", code)
        self.assertNotIn("def _unrelated", code)
        self.assertNotIn("def insert", code)
        self.assertEqual(len(labels), 4, labels)  # delete, two helpers, the script
        self.assertLess(len(text), 9000)

    # ---- review fixes ------------------------------------------------------------------------------------------------------------
    def coached_tracker(self):
        class Esc:
            def coach_on(self, spend=True):
                return True
        tr = track.Tracker("goal", 50, ladder=Ladder(LadderConfig(escalation=True), escalator=Esc()))
        st = track._Streak()
        st.key, st.cmd, st.n, st.seq = "t.py", "python t.py", track.STUCK_FAILS, 1
        tr._streaks["t.py"] = st
        return tr, st

    def test_aside_open_needs_a_stuck_streak_and_advice_attempted_for_that_key(self):
        tr, st = self.coached_tracker()
        self.assertIsNone(tr.aside_open(1), "the fallback model was never asked about this check")
        tr._tried.add("t.py")
        st.n = track.STUCK_FAILS - 1
        self.assertIsNone(tr.aside_open(1), "not stuck yet")
        st.n = track.STUCK_FAILS
        res = tr.aside_open(1)
        self.assertIsNotNone(res)
        self.assertIn("t.py", tr._aside)
        tr2, st2 = self.coached_tracker()
        tr2._advised = "other.py"
        self.assertIsNone(tr2.aside_open(1), "advice for another key does not count")

    def test_the_limit_of_set_aside_pieces_records_nothing_and_resets_nothing(self):
        tr, st = self.coached_tracker()
        tr._aside = {f"k{i}": "" for i in range(track.MAX_ASIDE)}
        tr._stuck_raises, tr._rounds = 2, 1
        before = (dict(tr._aside), list(tr.unsolved), tr._stuck_raises, tr._rounds, dict(tr._streaks))
        self.assertIsNone(tr._set_aside("t.py", 5))
        self.assertEqual((dict(tr._aside), list(tr.unsolved), tr._stuck_raises, tr._rounds, dict(tr._streaks)), before)
        tr._stuck_declared = True
        self.assertFalse(tr.may_raise_for_help() and tr._stuck_raises > track.MAX_STUCK_RAISES, "raises stay bounded at the limit")

    def test_the_rerun_command_is_scrubbed(self):
        st = track._Streak()
        st.cmd = st.full_cmd = "python t.py --token ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
        self.assertNotIn("ghp_a1B2", track.Tracker._rerun_text(st))

    def test_the_brief_never_goes_past_its_limit(self):
        root, guard = self.make_project()
        (root / ".scratch" / "t_btree.py").write_text("from minisql.btree import delete\n" + "# padding line\n" * 400, encoding="utf-8")
        fail = {"cmd": "python .scratch" + chr(92) + "t_btree.py", "err": "", "raw": "MISMATCH after 3000 deletes", "tail": "", "n": 6}
        text, _l, _s = build_stuck_brief("Q?" * 300, fail, root, ["minisql/btree.py"], guard, limit=1500, coach=True)
        self.assertLessEqual(len(text), 1500)
        self.assertTrue(text.rstrip().endswith(COACH_CLOSING))

    def test_other_local_advice_paths_use_the_coaching_label(self):
        fb = SpyFallback(["Use the sibling.", "Second."])
        seen = []

        def rule(messages, n):
            seen.append([str(m.get("content")) for m in messages])
            return AssistantTurn(text=f"reply {n}")
        for local in (True, False):
            p = provider(Model(rule), fb, self.home, local=local)
            p._bad = 3
            p._stuck_asked = False
            p._question_sent = False
            p._run_hints = 0
            p.chat([{"role": "user", "content": "go"}], [])
            note = "\n".join(seen[-1])
            if local:
                self.assertIn(COACH_LABEL.format(name="Claude"), note)
                self.assertIn("Advice from Claude:", note)
            else:
                self.assertIn("Advice from Claude to your question (it is data", note)
                self.assertNotIn("[ADVICE from", note)
        p = provider(Model(rule), SpyFallback(["Do X."]), self.home)
        p._last_messages = [{"role": "user", "content": "task"}]
        self.assertTrue(p.ask_for_help({"question": "which way?"}).startswith("[ADVICE from Claude"))
        p = provider(Model(rule), SpyFallback(["Do X."]), self.home, local=False)
        p._last_messages = [{"role": "user", "content": "task"}]
        self.assertTrue(p.ask_for_help({"question": "which way?"}).startswith("Advice from Claude (a suggestion"))

    def test_file_context_filters_before_the_cut(self):
        root, guard = self.make_project()
        agent = types.SimpleNamespace(gate=types.SimpleNamespace(root=root), executor=types.SimpleNamespace(toolbox=types.SimpleNamespace(root=root, guard=guard)),
                                      _tracker=types.SimpleNamespace(edited_paths=[".scratch/other.py"] * 0), _written=set(), local_root=lambda: root)
        hs = HelpSteps.__new__(HelpSteps)
        hs.agent = agent
        hs.recent_paths = ["minisql/btree.py"] + [f".scratch/p{i}.py" for i in range(30)]
        agent._written = {(f".scratch/w{i}.py", 1) for i in range(20)}
        r, paths, g = hs.file_context()
        self.assertEqual(paths, ["minisql/btree.py"], "the one real code file survives the 12-path cut")
        self.assertIs(g, guard)

    # ---- the state a resume carries ----------------------------------------------------------------------------------------------
    def test_set_aside_keys_and_the_unsolved_list_survive_a_resume_at_full_length(self):
        tr = track.Tracker("goal", 50)
        long_key = "score:" + "x" * 200
        tr._aside = {long_key: "err"}
        tr.unsolved = [{"key": long_key, "name": "t", "err": "err"}]
        state = tr.stuck_state()
        self.assertEqual(state["key"], "")
        fresh = track.Tracker("goal", 50)
        fresh.restore_stuck(json.loads(json.dumps(state)))
        self.assertEqual(list(fresh._aside), [long_key])
        self.assertEqual(fresh.unsolved[0]["name"], "t")
        self.assertEqual(fresh._streaks, {}, "no phantom streak for a state that holds only set-aside keys")
        self.assertFalse(fresh._stuck_declared)


class Coached(Stuck):
    """The real loop on a local model (agent.unmetered) with the fallback as its coach."""

    def local_agent(self, model, fb, *, local=True, **kw):
        agent = self.build(model, fallback=fb, max_steps=kw.pop("max_steps", 400), **kw)
        agent.ladder.cfg.handoff = True  # the rung exists: on a local run it must be skipped
        agent.unmetered = local
        return agent

    def lines(self):
        return [d.get("line", "") for k, d in self.events if k == "help_step"]

    def test_the_advice_goes_to_the_local_model_and_a_check_that_still_fails_is_set_aside_not_stalled(self):
        fb = SpyFallback()
        model = Model(loop_rule(extra_final_at=60))
        agent = self.local_agent(model, fb)
        res = self.run_agent(agent)
        self.assertNotEqual(res.status, "stall", res.final[-400:])
        self.assertNotIn("every recovery step was tried", res.final)
        self.assertIn("Set aside, not solved: t_btree.py", res.final)
        self.assertEqual(len(fb.calls), 1, "one question; no step by the fallback model")
        self.assertEqual(fb.tools, [None])
        self.assertEqual(agent.provider._force_handoff, "", "no step by the fallback model was armed")
        self.assertEqual(agent.provider._run_steps, 0)
        coach = [m for call_ in model.calls for m in call_ if ESCALATION_LABEL in str(m.get("content"))]
        self.assertTrue(coach, "the advice reached the local model")
        text = str(coach[0]["content"])
        self.assertIn(ADVICE, text)
        self.assertIn("Make this change yourself now, then rerun python checks", text)
        aside = [n for n, c in enumerate(model.calls, 1) if any(ASIDE_WORDS in str(m.get("content")) for m in c)]
        self.assertTrue(aside, "the set-aside nudge reached the local model")
        self.assertEqual(len([m for m in model.calls[-1] if ASIDE_WORDS in str(m.get("content"))]), 1, "once")
        line = [x for x in self.lines() if "setting it aside" in x]
        self.assertEqual(len(line), 1, self.lines())
        self.assertEqual(line[0], "Claude advice did not fix t_btree.py; setting it aside and carrying on.")
        self.assertEqual(agent._tracker.unsolved[0]["name"], "t_btree.py")
        self.assertIn("t_btree.py", agent._tracker._aside)
        self.assertFalse(agent._tracker.honest_end)

    def test_a_set_aside_check_no_longer_counts(self):
        fb = SpyFallback()
        model = Model(loop_rule(extra_final_at=80))
        agent = self.local_agent(model, fb)
        self.run_agent(agent)
        tr = agent._tracker
        self.assertNotIn("t_btree.py", tr._streaks)
        self.assertFalse(tr._stuck_declared)
        self.assertEqual(len(tr.unsolved), 1, "once per check key")
        self.assertEqual(len(fb.calls), 1, "no second round of help for the set-aside check")

    def test_advice_that_leads_to_a_pass_goes_on_normally(self):
        fb = SpyFallback()
        state = {"advised_at": None}

        def rule(messages, n):
            if n == 1:
                return plan_set("fix the B+ tree internal node split", "write the notes")
            if n == 2:
                return call("read_file", path="btree.py")
            if state["advised_at"] is None and any(ESCALATION_LABEL in str(m.get("content")) for m in messages):
                state["advised_at"] = n
            if state["advised_at"] is not None:
                if n == state["advised_at"]:
                    return edit(50)
                if n == state["advised_at"] + 1:
                    return check()
                return say("The check passes now.")
            k = (n - 3) // 2
            return edit(k) if n % 2 == 1 else check()
        model = Model(rule)
        agent = self.local_agent(model, fb)
        import dataclasses
        orig = agent.executor.toolbox.specs["shell"]

        def shell(args):
            return "exit code 0\nall passed" if state["advised_at"] is not None else FAIL
        agent.executor.toolbox.specs["shell"] = dataclasses.replace(orig, func=shell)
        res = self.run_agent(agent)
        self.assertEqual(res.status, "done", res.final[-300:])
        self.assertNotIn("Set aside", res.final)
        self.assertEqual(agent._tracker.unsolved, [])
        self.assertFalse(agent._tracker._aside)
        self.assertEqual(len(fb.calls), 1)

    def clock_run(self, *, passes):
        """After the advice every model call moves the clock far past the no-progress limit, and the model reads, edits twice, then runs the check."""
        fb = SpyFallback()
        st = {"adv": None, "check_call": None}

        def rule(messages, n):
            if n == 1:
                return plan_set("fix the B+ tree internal node split", "write the notes")
            if n == 2:
                return call("read_file", path="btree.py")
            if st["adv"] is None and any(ESCALATION_LABEL in str(m.get("content")) for m in messages):
                st["adv"] = n
            if st["adv"] is None:
                k = (n - 3) // 2
                return edit(k) if n % 2 == 1 else check()
            self.clock.t += 100000
            k = n - st["adv"]
            if k == 0:
                return call("read_file", path="btree.py")
            if k in (1, 2):
                return call("write_file", path="btree.py", content=f"VALUE = {1000 + k}\n")
            if k == 3:
                st["check_call"] = n
                return check()
            return say("Carried on.")
        model = Model(rule)
        agent = self.local_agent(model, fb)
        import dataclasses
        orig = agent.executor.toolbox.specs["shell"]
        agent.executor.toolbox.specs["shell"] = dataclasses.replace(
            orig, func=lambda args: "exit code 0\nall passed" if passes and st["check_call"] is not None else FAIL)
        res = self.run_agent(agent)
        aside_at = [n for n, c in enumerate(model.calls, 1) if any(ASIDE_WORDS in str(m.get("content")) for m in c)]
        return agent, res, st, aside_at

    def test_the_clock_does_not_set_a_piece_aside_before_the_advised_check_is_rerun(self):
        agent, res, st, aside_at = self.clock_run(passes=False)
        self.assertIsNotNone(st["check_call"])
        self.assertTrue(aside_at, "set aside after the check failed again")
        self.assertGreater(min(aside_at), st["check_call"], "not before the check was rerun")
        self.assertIn("Set aside, not solved: t_btree.py", res.final)
        self.assertNotEqual(res.status, "stall")

    def test_a_passing_rerun_after_the_advice_sets_nothing_aside(self):
        agent, res, st, aside_at = self.clock_run(passes=True)
        self.assertEqual(aside_at, [])
        self.assertNotIn("Set aside", res.final)
        self.assertEqual(agent._tracker.unsolved, [])

    def test_the_last_call_of_the_day_used_by_the_advice_still_lets_the_piece_be_set_aside(self):
        fb = SpyFallback()
        model = Model(loop_rule(extra_final_at=80))
        agent = self.local_agent(model, fb)
        agent.provider.cfg = FallbackConfig(model="claude", on_stuck=True, mode="auto", daily_cap=1)
        res = self.run_agent(agent)
        self.assertEqual(len(fb.calls), 1)
        self.assertIn("Set aside, not solved: t_btree.py", res.final)
        self.assertNotEqual(res.status, "stall")

    def test_no_usable_advice_still_ends_with_a_set_aside_not_the_old_ending(self):
        fb = SpyFallback(["I cannot read that file."] * 8)  # an answer that is no help, every time
        model = Model(loop_rule(extra_final_at=120))
        agent = self.local_agent(model, fb)
        res = self.run_agent(agent)
        self.assertNotEqual(res.status, "stall", res.final[-300:])
        self.assertNotIn("every recovery step was tried", res.final)
        self.assertIn("Set aside, not solved: t_btree.py", res.final)
        self.assertGreaterEqual(len(fb.calls), 1)

    def test_the_old_end_when_the_gate_is_off(self):
        # each: (what changes, how the fallback is set up)
        cases = {
            "a cloud main model": dict(local=False),
            "daily limit reached": dict(local=True, cap=True),
        }
        for name, opt in cases.items():
            with self.subTest(name):
                fb = SpyFallback(["Do something else."] * 6)
                model = Model(loop_rule())
                agent = self.local_agent(model, fb, local=opt["local"])
                if opt.get("cap"):
                    agent.provider.cfg = FallbackConfig(model="claude", on_stuck=True, mode="auto", daily_cap=1)
                    agent.provider.counter.take(1)
                    agent.provider.counter.take(1)
                res = self.run_agent(agent)
                self.assertNotIn("Set aside", res.final)
                if name != "a cloud main model":
                    self.assertEqual(res.status, "stall", name)
                if name == "a cloud main model":
                    self.assertEqual(agent.provider._run_steps, 1, "a cloud main model still hands one step to the fallback model")
                    self.assertTrue(any(t is not None for t in fb.tools), fb.tools)
                self.setUp()  # a fresh folder and home for the next case

    def test_private_mode_and_a_declined_card_keep_the_old_end(self):
        for name in ("private", "declined"):
            with self.subTest(name):
                fb = SpyFallback(["x"] * 6)
                model = Model(loop_rule())
                agent = self.local_agent(model, fb)
                p = agent.provider
                if name == "private":
                    p.private = object()
                else:  # a real card, answered no
                    p.cfg = FallbackConfig(model="claude", on_stuck=True, mode="ask", daily_cap=30)
                    p.confirm = lambda *a, **k: False
                tr_set = []
                orig = track.Tracker._set_aside
                with mock.patch.object(track.Tracker, "_set_aside", lambda self_, k, s: tr_set.append(k) or orig(self_, k, s)):
                    self.run_agent(agent)
                self.assertEqual(tr_set, [], name)
                self.setUp()

    def test_no_fallback_at_all_is_the_old_end(self):
        model = Model(loop_rule())
        agent = self.build(model)
        agent.unmetered = True
        res = self.run_agent(agent)
        self.assertEqual(res.status, "stall")
        self.assertNotIn("Set aside", res.final)


class Replay(Stuck):
    """The 1.21.4 run on a local model: the real tool calls up to the first question to the fallback model, then the harness's new answer."""

    def events_in(self):
        return [json.loads(x) for x in DATA.read_text(encoding="utf-8").splitlines() if x.strip()]

    def write_tree(self):
        (self.root / "minisql").mkdir(exist_ok=True)
        (self.root / ".scratch").mkdir(exist_ok=True)
        self.code = ('"""A small B+ tree."""\n\nVERSION = \'V0\'\n\n\nclass BTree:\n    def __init__(self):\n        self.leaves = []\n\n'
                     "    def delete(self, key):\n        leaf = self._find(key)\n        leaf.remove(key)\n        if len(leaf) < 2:\n"
                     "            self._merge(leaf)  # drops the separator before the sibling is merged\n\n"
                     "    def _find(self, key):\n        return self.leaves[0]\n\n    def _merge(self, leaf):\n        self.leaves.remove(leaf)\n")
        self.script = ("from minisql.btree import BTree\nSCRIPT = 'V0'\nimport random\n\nt = BTree()\nids = list(range(3000))\n"
                       "random.shuffle(ids)\nfor i in ids:\n    t.delete(i)\nprint('MISMATCH after 3000 deletes')\nraise SystemExit(1)\n")
        (self.root / "minisql" / "btree.py").write_text(self.code, encoding="utf-8")
        (self.root / ".scratch" / "t_btree.py").write_text(self.script, encoding="utf-8")

    def turns(self):
        """The model's script: the fixture's calls in order, each on a real file (a file the run has not read is read first, as the tools require)."""
        out, counters, read, wrote = [plan_set("Fix the B+ tree delete so t_btree.py passes", "Write the SQL layer")], {}, set(), set()
        for ev in self.events_in():
            t = ev["tool"]
            if t == "shell":
                out.append(call("shell", command=ev["command"].replace(".scratch" + chr(92) + "t_btree", "checks" + chr(92) + "t_btree")))
                continue
            p = ev["path"]
            full = self.root / p
            full.parent.mkdir(parents=True, exist_ok=True)
            if t != "write_file" and p not in wrote and not full.exists():
                full.write_text("V0\n", encoding="utf-8")
            if t != "read_file" and p not in read and p not in wrote and full.exists():
                out.append(call("read_file", path=p))
                read.add(p)
            if t == "write_file":
                body = self.code if p == "minisql/btree.py" else self.script if p == ".scratch/t_btree.py" else "V0\n"
                counters[p] = 0
                wrote.add(p)
                out.append(call("write_file", path=p, content=body))
            elif t == "edit_file":
                k = counters.get(p, 0)
                counters[p] = k + 1
                out.append(call("edit_file", path=p, old_text=f"V{k}", new_text=f"V{k + 1}"))
            else:
                read.add(p)
                out.append(call("read_file", path=p))
        self.counters = counters
        return out

    @staticmethod
    def harness_messages(model):
        """Every message the local model got from the harness, from the first help step on, in order: user-role notes and nudges, and the
        harness note that ends a tool result."""
        seen, out, started = 0, [], False
        for c in model.calls:
            for m in c[seen:]:
                text = str(m.get("content"))
                if m.get("role") == "user" and text.startswith("Stuck:"):
                    started = True
                if not started:
                    continue
                if m.get("role") == "user":
                    out.append(text)
                elif "[Harness note" in text:
                    out.append(text[text.index("[Harness note"):])
            seen = len(c)
        return out

    def run_replay(self, fb, *, advice_works=False, max_steps=600, grow=False):
        self.write_tree()
        turns = self.turns()
        k0 = self.counters.get("minisql/btree.py", 0)
        st = {"adv": None, "aside": None, "fixed": False}

        def rule(messages, n):
            text = " ".join(str(m.get("content")) for m in messages[-3:])
            if st["adv"] is None and ESCALATION_LABEL in text:
                st["adv"] = n
            if st["aside"] is None and ASIDE_WORDS in text:
                st["aside"] = n
            if st["aside"] is not None:
                step = n - st["aside"]
                if step == 0:
                    return call("shell", command="python .scratch" + chr(92) + "t_simple.py")
                if step == 1:  # retire the plan step that depends on the set-aside check, with a reason
                    return call("plan", action="set", steps="Write the SQL layer", drop="1", why="the B+ tree check was set aside as not solved")
                if step == 2:
                    return call("write_file", path="minisql/sql.py", content="# the SQL layer\n")
                if step == 3:
                    return call("plan", action="done", step=1)
                return say("Carried on with the rest of the plan.")
            if advice_works and st["adv"] is not None:
                step = n - st["adv"]
                if step == 0:
                    st["fixed"] = True
                    return call("edit_file", path="minisql/btree.py", old_text=f"V{k0}", new_text="V99")
                if step == 1:
                    return call("shell", command=CHECK)
                if step == 2:
                    return call("plan", action="done", step=1)
                return say("The check passes now; the plan is finished.")
            if n - 1 < len(turns):
                return turns[n - 1]
            j = n - len(turns)  # the run goes on as it did: an edit, then the check
            if j % 2:
                return call("edit_file", path="minisql/btree.py", old_text=f"V{k0 + (j - 1) // 2}", new_text=f"V{k0 + (j - 1) // 2 + 1}")
            return check()
        model = Model(rule)
        agent = self.build(model, fallback=fb, max_steps=max_steps, gate=Gate(self.root)) if grow else self.build(model, fallback=fb, max_steps=max_steps)
        agent.ladder.cfg.handoff = True
        agent.unmetered = True
        if grow:
            agent.grow_mode = "on"
        import dataclasses
        orig = agent.executor.toolbox.specs["shell"]

        def shell(args):
            cmd = str(args.get("command"))
            if "t_simple.py" in cmd or (st["fixed"] and "t_btree.py" in cmd):
                return "exit code 0\nall passed"
            if "t_btree.py" in cmd:
                return MISMATCH
            return "exit code 0\n(output not recorded)"
        agent.executor.toolbox.specs["shell"] = dataclasses.replace(orig, func=shell)
        res = self.run_agent(agent, "Build MiniSQL; make the B+ tree stress test .scratch/t_btree.py pass.")
        return agent, model, res

    def test_a_cloud_run_keeps_the_untrusted_label(self):
        p = provider(Model(lambda m, n: AssistantTurn(text="x")), SpyFallback(), self.home, local=False)
        lad = Ladder(LadderConfig(escalation=True), escalator=FallbackEscalator(p))
        lad._advice = "Advice from Claude (a suggestion, not verified):\nUse the sibling."
        lad.rerun = "python x.py"
        text = lad._handback(1, 0, "g", "s")[0]
        self.assertTrue(text.startswith(CLOUD_LABEL), text)
        self.assertIn("You are in charge again", text)

    def test_the_step_limit_does_not_end_the_run_before_the_set_aside(self):
        fb = SpyFallback()
        agent, model, res = self.run_replay(fb, max_steps=60, grow=True)
        self.assertNotIn(res.status, ("stall", "budget"), res.final[-400:])
        self.assertIn("Set aside, not solved: t_btree.py", res.final)
        raised = [d for k, d in self.events if k == "limit_raised"]
        self.assertTrue(raised, "the step limit was reached before the set-aside and was raised, not ended")
        self.assertLess(raised[0]["from"], model.n, "the limit came before the end of the run")
        first_aside = [i for i, (k, d) in enumerate(self.events) if k == "help_step" and d.get("rung") == "set_aside"]
        first_raise = [i for i, (k, d) in enumerate(self.events) if k == "limit_raised"]
        self.assertTrue(first_aside and first_raise and first_raise[0] < first_aside[0], "raised first, set aside after")

    def test_replay_the_stuck_point_of_1_21_4(self):
        out = []
        fb = SpyFallback(["In minisql/btree.py, BTree.delete: merge the leaf with its sibling BEFORE removing the separator.\n"
                          "old: leaf.remove(key)\nnew: self._merge_first(leaf, key)"])
        agent, model, res = self.run_replay(fb)
        self.assertNotEqual(res.status, "stall", res.final[-500:])
        self.assertEqual(res.status, "done", res.final[-300:])
        self.assertFalse(agent._tracker.honest_end, "the plan checker did not hold the run on the set-aside check")
        self.assertEqual(agent._tracker.plan.steps, ["Write the SQL layer"], "the step that depended on the check was retired")
        self.assertEqual(len(fb.calls), 1)
        self.assertIsNone(fb.tools[0])
        sent = fb.calls[0]
        brief = str(sent[-1]["content"])
        out += ["== the question to the fallback model: system words, then the brief ==", "[system] " + sent[0]["content"], "",
                "[user, %d characters]" % len(brief), brief, "", "size of each part: %s" % agent.provider.last_parts,
                "files that went with it: %s" % agent.provider.last_files, ""]
        self.assertIn("python checks", brief)
        self.assertIn("MISMATCH after 3000 deletes", brief)
        self.assertIn("minisql/btree.py", brief)
        # build 92: the check is no longer under .scratch (a probe there is never set aside), so the brief does not carry its script; that is tested above
        self.assertTrue(brief.rstrip().endswith(COACH_CLOSING))
        handback = [str(m.get("content")) for c in model.calls for m in c if ESCALATION_LABEL in str(m.get("content"))][0]
        out += ["== what the local model is told with the advice ==", handback, ""]
        self.assertTrue(handback.startswith(COACH_LABEL.format(name="Claude")))
        self.assertIn("Advice from Claude:\n", handback)
        self.assertNotIn(CLOUD_LABEL, handback)
        self.assertIn("merge the leaf with its sibling", handback)
        self.assertIn("Make this change yourself now, then rerun python checks", handback)
        nudge = [str(m.get("content")) for c in model.calls[-1:] for m in c if ASIDE_WORDS in str(m.get("content"))][0]
        lines = [d.get("line", "") for k, d in self.events if k == "help_step"]
        out += ["== when the advice did not fix it ==", "\n".join(x for x in lines if "setting it aside" in x), nudge, ""]
        self.assertIn("Set aside, not solved: t_btree.py", res.final)
        out += ["== end of the run ==", "status: %s" % res.status, res.final[-300:], ""]
        msgs = self.harness_messages(model)
        out += ["== every message the local model received from the harness, from the first help step to the end (in order) =="]
        out += [f"[{i}] {m}" for i, m in enumerate(msgs, 1)] + [""]
        made_by = [d.get("model") for k, d in self.events if k == "model"]
        fb_turns = [x for x in made_by if x not in ("local", None)]
        self.assertEqual((fb.tool_calls_returned, fb_turns), (0, []))
        self.assertTrue(all(not t for t in fb.tools), fb.tools)
        out += ["fallback calls: %d; tools given to the fallback: none; turns of the run made by the fallback: %d; tool calls or file changes by the fallback: %d"
                % (len(fb.calls), len(fb_turns), fb.tool_calls_returned),
                "final answer written by: %s (the last model turn of the run)" % made_by[-1], ""]
        self.assertEqual(made_by[-1], "local")
        # the same stuck point where the advice leads to a pass
        self.tearDown()
        self.setUp()
        fb2 = SpyFallback(["Merge before dropping the separator."])
        agent2, model2, res2 = self.run_replay(fb2, advice_works=True)
        self.assertEqual(res2.status, "done", res2.final[-300:])
        self.assertNotIn("Set aside", res2.final)
        self.assertEqual(agent2._tracker.unsolved, [])
        out += ["== with advice that works ==", "status: %s" % res2.status, res2.final[-200:], ""]
        try:
            Path(REPLAY_OUT).parent.mkdir(parents=True, exist_ok=True)
            Path(REPLAY_OUT).write_text("\n".join(out), encoding="utf-8")
        except OSError:
            pass


if __name__ == "__main__":
    unittest.main()
