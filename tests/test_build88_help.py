"""Build 88: help is about the failing check (never a stale plan step), and the plan catches up with the work.

help_query is a pure function (table test). The rest runs through the real Agent, Tracker and Ladder with a scripted model, a fake shell and a
fake web search (the pattern of test_build87_search.py): nothing here touches the network, a real model or the real home folder.
"""

from __future__ import annotations

import os
import time
import unittest
from unittest import mock

from trigami import planfocus, track
from trigami.helpsteps import help_query

from .gate_helpers import call, plan_set, say
from .test_b85_stuck import Model, Stuck, check, seen


class HelpQueryTable(unittest.TestCase):
    """The failures of the 1.21.2 MiniSQL run, as the facts the tracker keeps (the output text is reconstructed)."""

    def test_a_collection_error_reads_the_real_exception_not_the_summary_line(self):
        q = help_query(dict(cmd="python -m pytest tests -q", err="ERROR tests/test_btree.py", files=["minisql/btree.py"],
                            raw="ERROR collecting tests/test_btree.py\nE   ModuleNotFoundError: No module named 'minisql.btree'\n"))
        self.assertEqual(q, "python ModuleNotFoundError No module named minisql.btree")

    def test_a_failing_test_names_the_test_and_the_function_the_error_came_from(self):
        raw = ('Traceback (most recent call last):\n  File "x.py", line 3, in test_persistence\n  File "minisql/btree.py", line 90, in _find_leaf\n'
               "minisql.errors.StorageError: page 7 not found after reopen\n"
               "FAILED tests/test_btree.py::BTreeTest::test_persistence - StorageError: page 7 not found after reopen\n")
        q = help_query(dict(cmd="pytest tests/test_btree.py::BTreeTest::test_persistence", err="Traceback (most recent call last):", raw=raw,
                            files=["minisql/btree.py"]))
        self.assertEqual(q, "python StorageError page not found after reopen test_persistence _find_leaf")

    def test_a_scored_check_names_the_script_the_target_and_the_failing_kinds(self):
        q = help_query(dict(cmd="python grade.py --queries 300 --seed 7", err="grade.py stays at 91.2% (target 98%); failing: select, agg", scored=True,
                            classes="{'select': 17, 'agg': 10}", label="grade.py", files=["minisql/executor.py", "grade.py"]))
        self.assertEqual(q, "python >=98% failing select, agg")

    def test_a_bare_assertion_error_reads_the_script_and_the_newest_file(self):
        raw = 'Traceback (most recent call last):\n  File "edge2.py", line 9, in <module>\n    assert rows == [1]\nAssertionError: [3, 6, 9] != [1]\n'
        q = help_query(dict(cmd="python .scratch/edge2.py", err="AssertionError", raw=raw, files=["minisql/executor.py"]))
        self.assertEqual(q, "python AssertionError")

    def test_a_bare_traceback_line_reads_the_exception_from_the_output(self):
        raw = ('Traceback (most recent call last):\n  File "grade.py", line 5, in run\n  File "minisql/executor.py", line 400, in eval_expr\n'
               "AttributeError: 'ExistsExpr' object has no attribute '_outer'\n")
        q = help_query(dict(cmd="python grade.py", err="Traceback", raw=raw, files=["minisql/executor.py"]))
        self.assertEqual(q, "python AttributeError ExistsExpr _outer eval_expr")

    def test_a_pytest_E_line_is_read_as_the_error(self):
        q = help_query(dict(cmd="pytest", err="E   AssertionError: node missing after split", files=["btree.py"]))
        self.assertEqual(q, "python AssertionError node missing after split")

    def test_a_short_phrase_with_no_data_dump_and_no_symbols(self):
        q = help_query(dict(cmd="node app.js", err="TypeError: Cannot read properties of undefined (reading 'map') at {\"a\": [1, 2, 3, 4, 5, 6, 7, 8, 9]}",
                            files=["src/app.js", "src/other.js"]))
        self.assertTrue(q.startswith("javascript TypeError Cannot read properties"), q)
        for bad in "{}[]\"'`;":
            self.assertNotIn(bad, q)
        self.assertLessEqual(len(q.split()), 12)
        self.assertLessEqual(len(q), 120)

    def test_the_plan_step_is_added_only_when_it_agrees_with_the_failure(self):
        facts = dict(cmd="python grade.py", err="Traceback", files=["minisql/executor.py"],
                     raw='Traceback (most recent call last):\n  File "minisql/executor.py", line 4, in eval_expr\nKeyError: subquery\n')
        stale = help_query(dict(facts, step="Implement B-tree insert and rebalance"))
        self.assertNotIn("tree", stale.lower())
        self.assertNotIn("rebalance", stale)
        agrees = help_query(dict(facts, step="Implement the relational executor with subquery support and joins"))
        self.assertIn("joins", agrees, "the executor step agrees with executor.py: its new words are added")
        self.assertEqual(help_query(dict(facts)), stale)

    def test_pytest_summary_lines_use_the_type_and_message_after_the_dash_and_no_counts(self):
        cases = [
            (dict(cmd="python -m pytest tests -q", err="1 failed, 38 passed in 2.1s", files=["minisql/storage.py"],
                  raw="FAILED tests/test_s.py::SC::test_commit - pkg.StorageError: page 7 not found after reopen" + "\n" + "1 failed, 38 passed in 2.1s"),
             "python StorageError page not found after reopen test_commit"),
            (dict(cmd="python -m pytest tests -q", err="FAILED tests/test_s.py::SC::test_commit - pkg.StorageError: page 7 not found after reopen",
                  files=["minisql/storage.py"]),
             "python StorageError page not found after reopen"),
            (dict(cmd="python -m pytest -q", err="FAILED tests/test_a.py::test_slow - AssertionError: took 0.8s expected under 0.5s", files=["a.py"]),
             "python AssertionError took expected under"),
            (dict(cmd="python -m pytest tests -q", err="4 failed, 15 passed in 0.8s", raw="4 failed, 15 passed in 0.8s", files=["minisql/storage.py"]), ""),
        ]
        for facts, want in cases:
            q = help_query(facts)
            self.assertEqual(q, want)
            for bad in (" failed", " passed", " in 1s", " 8s", " 1s"):
                self.assertNotIn(bad, " " + q + " ")

    def test_a_compound_command_names_the_script_that_failed_not_the_patch_script(self):
        tb = "Traceback (most recent call last):" + "\n" + '  File "grade.py", line 5, in run' + "\n" + "AssertionError: bad total"
        for cmd in ("python .scratch/p24.py; python grade.py", "python grade.py; python .scratch/p24.py", "python .scratch/p24.py && python grade.py"):
            q = help_query(dict(cmd=cmd, err="AssertionError", raw=tb, files=["minisql/executor.py"]))
            self.assertNotIn("grade.py", q.split(), cmd)  # build 91: no file names in a query
            self.assertIn("AssertionError", q.split(), cmd)
            self.assertNotIn("p24.py", q.split(), cmd)
        # no traceback names a script: the last one that is not a patch script
        q = help_query(dict(cmd="python .scratch/p24.py; python check.py; python .scratch/p25.py", err="ValueError: bad total", files=["a.py"]))
        self.assertNotIn("check.py", q.split())
        self.assertNotIn("p25.py", q.split())

    def test_nothing_that_says_what_failed_is_no_search(self):
        self.assertEqual(help_query({}), "")
        self.assertEqual(help_query(dict(files=["a.py"], step="Implement the parser")), "")
        self.assertEqual(help_query(dict(cmd="python x.py", err="", raw="", files=["a.py"], step="Implement the parser")), "")


class WorkingStep(unittest.TestCase):
    STEPS = ["Lay down package skeleton: errors, values, storage", "Implement B-tree and write tests, run them",
             "Implement catalog, transactions, database engine", "Implement SQL parser and relational executor",
             "Write CLI shell + speed test", "Write grade.py random query generator; iterate until >=98% pass", "Write REPORT.md"]

    def idx(self, files, done=(), prev=-1):
        return planfocus.working_index(self.STEPS, [i in done for i in range(len(self.STEPS))], files, prev)

    def test_files_point_at_the_step(self):
        self.assertEqual(self.idx(["minisql/btree.py"]), 1)
        self.assertEqual(self.idx(["minisql/database.py"]), 2)
        self.assertEqual(self.idx(["minisql/executor.py"]), 3)
        self.assertEqual(self.idx(["minisql/parser.py", "minisql/tokens.py"]), 3)
        self.assertEqual(self.idx(["grade.py"]), 5)
        self.assertEqual(self.idx(["minisql/speedtest.py"]), 4)
        self.assertEqual(self.idx(["minisql/__main__.py"]), 4, "the CLI step is __main__.py")

    def test_generic_words_do_not_match_a_test_file_to_the_speed_test_step(self):
        self.assertEqual(self.idx(["tests/test_btree.py"]), 1)
        self.assertEqual(planfocus.match_score("Write CLI shell + speed test", "tests/test_btree.py"), 0)

    def test_a_ticked_step_is_never_chosen_and_no_match_keeps_the_last_one(self):
        self.assertEqual(self.idx(["minisql/btree.py"], done={1}), 0, "btree.py names only a ticked step: the first open one")
        self.assertEqual(self.idx(["notes.py"], prev=3), 3, "nothing matches: the last working step is kept")
        self.assertEqual(self.idx([], done=range(7)), -1)

    def test_a_scan_sees_files_changed_by_a_script_and_skips_scratch_and_caches(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "pkg").mkdir()
            (root / ".scratch").mkdir()
            (root / "__pycache__").mkdir()
            (root / "venv").mkdir()
            (root / "venv" / "pyvenv.cfg").write_text("x")
            for rel, age in (("pkg/executor.py", 5), ("pkg/old.py", 400), (".scratch/p22.py", 1), ("__pycache__/x.py", 1), ("venv/lib.py", 1), ("pkg/notes.md", 1)):
                f = root / rel
                f.write_text("x")
                os.utime(f, (time.time() - age, time.time() - age))
            got = planfocus.recent_sources(root, time.time() - 60)
            self.assertEqual(got, ["pkg/executor.py"])


def ctx(step, name, args, text, status="ok"):
    return track.ToolCallCtx(step, name, args, status, text)


class TrackerFocus(unittest.TestCase):
    def tracker(self, *steps):
        events = []
        tr = track.Tracker("goal", 100, emit=lambda k, d: events.append((k, d)))
        tr.plan.call({"action": "set", "steps": "\n".join(steps)})
        return tr, events

    def write(self, tr, i, path):
        tr.after_tool_call(ctx(i, "write_file", {"path": path, "content": "x"}, "wrote " + path))

    def test_the_plan_event_carries_active_and_a_focus_event_fires_only_when_it_moves(self):
        tr, events = self.tracker("Write the skeleton", "Implement the B-tree", "Implement the SQL parser")
        self.assertEqual([d.get("active") for k, d in events if k == "plan"], [-1])
        self.write(tr, 1, "minisql/parser.py")
        self.write(tr, 2, "minisql/parser.py")
        self.assertEqual([d for k, d in events if k == "plan_focus"], [{"active": 2}])
        self.assertEqual(tr.working_step(), 3)
        self.assertEqual(tr.working_text(), "Implement the SQL parser")
        self.assertEqual(tr._next_step_text(), "Write the skeleton", "the first open step is still the plan's own")
        tr.plan.call({"action": "done", "step": 1})
        self.assertEqual([d.get("active") for k, d in events if k == "plan"][-1], 2, "ticking keeps the focus; the boxes are the model's")
        self.assertEqual([i for i, s in enumerate(tr.plan.done) if s], [0])

    def test_when_the_earlier_steps_are_ticked_the_plan_is_current_again(self):
        tr, events = self.tracker("Write the skeleton", "Implement the B-tree", "Implement the SQL parser")
        self.write(tr, 1, "minisql/parser.py")
        tr.plan.call({"action": "done", "steps": "1,2"})
        self.assertEqual([d.get("active") for k, d in events if k == "plan"][-1], -1, "the first open step is the one being worked on")
        self.assertEqual(tr.working_step(), 3)

    def test_the_stuck_line_names_the_step_the_work_is_on(self):
        tr, events = self.tracker("Write the skeleton", "Implement the B-tree", "Implement the SQL parser")
        self.write(tr, 1, "minisql/parser.py")
        self.assertEqual(tr.working_step(), 3)
        self.assertEqual(tr._problem_words(), "Implement the SQL parser")


class HelpFailureChoice(unittest.TestCase):
    FAIL = "exit code 1\nTraceback (most recent call last):\n  File \"{f}\", line 9, in run\nAssertionError: bad {f}"

    def fail(self, tr, i, script):
        tr.after_tool_call(ctx(2 * i, "edit_file", {"path": "a.py"}, "edited a.py"))
        tr.after_tool_call(ctx(2 * i + 1, "shell", {"command": "python " + script}, self.FAIL.format(f=script)))

    def test_the_check_that_triggered_the_help_is_what_help_is_about_until_it_goes_stale(self):
        tr = track.Tracker("goal", 100)
        for i in range(6):
            self.fail(tr, i, "t_btree.py")  # the sixth counted failure triggers the climb
        self.fail(tr, 6, "grade.py")  # another check failed since: the newest failing check
        self.assertEqual(tr.recent_failure()["label"], "grade.py")
        self.assertEqual(tr.help_failure()["label"], "t_btree.py", "the check that triggered the help is what it is about")
        self.assertIn("files", tr.help_failure())
        tr._cur_step += track.HELP_STALE_STEPS + 1  # t_btree.py has not run for a long time
        self.assertEqual(tr.help_failure()["label"], "grade.py")

    def test_nothing_failing_is_an_empty_failure_with_the_files(self):
        tr = track.Tracker("goal", 100)
        out = tr.help_failure()
        self.assertEqual(out.get("cmd", ""), "")
        self.assertEqual(out["files"], [])


class AgentHelp(Stuck):
    """Through the real Agent: the first search is about the failing check, not the plan, and the plan catches up with the work."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(track, "EARLY_SEARCH", True))
        (self.root / "executor.py").write_text("VALUE = 0\n")
        self.shell_result = lambda k: ("exit code 1\nTraceback (most recent call last):\n  File \"executor.py\", line 40, in eval_expr\n"
                                       "AttributeError: 'ExistsExpr' object has no attribute '_outer'")

    def test_a_plan_stuck_on_btree_does_not_steer_the_search_of_a_failing_grade_check(self):
        def rule(messages, n):
            if n == 1:
                return plan_set("Implement B-tree (insert/search/delete) and write tests", "Write grade.py and reach 98%")
            if n == 2:
                return call("read_file", path="executor.py")
            if n >= 14:
                return say("stopping")
            k = (n - 3) // 2
            if n % 2 == 1:
                return call("edit_file", path="executor.py", old_text=f"VALUE = {k}", new_text=f"VALUE = {k + 1}")
            return call("shell", command="python grade.py --seed 7")
        agent = self.build(Model(rule))
        self.run_agent(agent)
        self.assertTrue(self.searches, "the second failure of the check made one search")
        q = self.searches[0]
        self.assertIn("AttributeError", q)
        for word in ("grade.py", "executor.py"):
            self.assertNotIn(word, q)  # build 91: no file names in a query
        self.assertNotIn("tree", q.lower())
        self.assertNotIn("B-tree", q)
        lines = [d["line"] for k, d in self.events if k == "help_step" and d["line"].startswith("Searched the web for '")]
        self.assertTrue(lines and q in lines[0] and "found B-tree split fix" in lines[0], lines)

    def test_the_plan_catches_up_when_the_work_is_far_past_the_first_open_step(self):
        steps = ("Lay down the package skeleton", "Implement the B-tree", "Write the catalog", "Implement the SQL parser", "Write the CLI shell")

        def rule(messages, n):
            if n == 1:
                return plan_set(*steps)
            if seen(messages, "Which of the steps") and n > 4:
                return call("plan", action="done", steps="1,2,3")
            if n >= 45:
                return say("stopping")
            return call("write_file", path="parser.py", content=f"VALUE = {n}\n")
        model = Model(rule)
        agent = self.build(model, max_steps=60)
        self.run_agent(agent)
        notes = [i for i, c in enumerate(model.calls, 1) if seen(c, "Which of the steps")]
        self.assertTrue(notes, "the model was asked which steps are finished")
        first = notes[0]
        self.assertGreaterEqual(first, track.SYNC_LAG_EVENTS, "not before the work had been past the open step for a while")
        self.assertLessEqual(first, track.SYNC_LAG_EVENTS + 5)
        text = next(m["content"] for m in model.calls[first - 1] if "Which of the steps" in str(m.get("content")))
        self.assertIn("step 1 as open", text)
        self.assertIn("step 4", text)
        self.assertIn("parser.py", text)
        self.assertIn("plan tool", text)
        plans = [d for k, d in self.events if k == "plan"]
        self.assertEqual(plans[0]["active"], -1)
        focus = [d["active"] for k, d in self.events if k == "plan_focus"]
        self.assertEqual(focus[0], 3, "the screen was told the work is on step 4 while step 1 was still open")
        # the model answers the note by ticking (the gate decided; the harness never ticks for it): the plan is current again
        self.assertEqual([s["done"] for s in plans[0]["steps"]], [False] * 5)
        self.assertEqual([s["done"] for s in plans[-1]["steps"]], [True, True, True, False, False])
        self.assertEqual(plans[-1]["active"], -1)
        self.assertEqual(agent._tracker._syncs, 1, "asked once: no second note within 40 steps")


class ReviewFixes(unittest.TestCase):
    def test_a_restored_streak_is_a_live_failure_for_the_help(self):
        tr = track.Tracker("goal", 100)
        tr.restore_stuck({"n": 3, "key": "python grade.py", "name": "python grade.py", "fp": "AssertionError", "ended": True})
        self.assertEqual(tr.help_failure()["cmd"], "python grade.py")
        self.assertEqual(tr.recent_failure()["cmd"], "python grade.py")
        tr.after_tool_call(ctx(3, "shell", {"command": "python other.py"}, "exit code 1\nTraceback (most recent call last):\nValueError: x"))
        self.assertEqual(tr.recent_failure()["cmd"], "python other.py", "a new failure is numbered after the restored one")

    def test_the_plan_sync_key_is_kept_until_the_line_goes_out(self):
        tr = track.Tracker("goal", 100)
        tr.plan.call({"action": "set", "steps": "Implement B-tree\nImplement catalog\nWrite grade.py random query generator"})
        tr._passed_key = "python grade.py"
        tr._syncs = track.SYNC_MAX  # no line may go out now
        c = ctx(100, "shell", {"command": "python grade.py"}, "exit code 0\nok")
        self.assertEqual(tr._plan_sync(c), "")
        self.assertEqual(tr._passed_key, "python grade.py", "no line was sent: the key still waits")
        tr._syncs = 0
        self.assertIn("Which of", tr._plan_sync(c))
        self.assertEqual(tr._passed_key, "")

    def test_a_cut_short_scan_is_flagged_and_the_tracker_adds_the_files_the_run_wrote(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i in range(12):
                (root / f"f{i:02d}.txt").write_text("x")
            with mock.patch.object(planfocus, "MAX_ENTRIES", 5):
                found, cut = planfocus.recent_sources_cut(root, time.time() - 60)
                self.assertTrue(cut)
                tr = track.Tracker("goal", 100)
                tr._written = ["mine.py"]
                with mock.patch.object(tr, "_root", return_value=root):
                    self.assertIn("mine.py", tr.changed_sources())

    def test_an_empty_scan_falls_back_to_the_files_the_run_wrote(self):
        tr = track.Tracker("goal", 100)
        tr._written = ["a.py", "notes.md", "b.py"]
        with mock.patch.object(tr, "_root", return_value="C:/tmp/trigami-scratch/b88/no_such_folder_xyz"):
            self.assertEqual(tr.changed_sources(), ["b.py", "a.py"])


if __name__ == "__main__":
    unittest.main()
