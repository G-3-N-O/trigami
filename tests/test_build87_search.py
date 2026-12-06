"""Build 87: the harness searches the web EARLIER (look for help on the web sooner than the first stall), cheaply.

One described search after the second counted failure of a check (once per problem). Build 88: a new plan step no longer searches, and the
query is built from the failing check (help_query), not from the plan. Wisdom is asked first and a matching lesson skips the search. Same executor path as the ladder's research rung (policy, audit,
per-run cache); the ladder's research rung later reuses what the early search found instead of searching again. Real Agent loop with a scripted
model, a fake web search and a fake shell: nothing here touches the network (the Stuck fixture patches the toolbox, and the address resolver
is a stub).
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from trigami import track

from .gate_helpers import call, plan_set, say
from .test_b85_stuck import FakeFallback, Model, Stuck, check, edit, loop_rule, seen

TECH_STEP = "fix the B+ tree internal node split"


def audit_rows(path, kind="harness_search"):
    rows = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if row.get("tool") == kind:
            rows.append(row)
    return rows


class EarlySearch(Stuck):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(track, "EARLY_SEARCH", True))  # the base class switches it off

    def run_loop(self, model, **kw):
        agent = self.build(model, **kw)
        return agent, self.run_agent(agent)

    def test_the_second_failure_makes_one_described_search_and_it_is_not_repeated(self):
        model = Model(loop_rule(extra_final_at=17))
        agent, _res = self.run_loop(model)
        # call 1 plan, edit/check pairs: failing checks at calls 4, 6, 8, ...; the second one is call 6
        described = [q for q in self.searches if "AssertionError node missing" in q]
        self.assertEqual(len(described), 1, self.searches)
        self.assertTrue(described[0].startswith("python AssertionError node missing"), described[0])
        self.assertNotIn("btree.py", described[0], "build 91: no file names in a query")
        self.assertIn("split", described[0], "the plan step agrees with the failure (btree), so its words the query lacked are added")
        self.assertLessEqual(len(described[0].split()), 12)
        first_seen = next(i for i, c in enumerate(model.calls, 1) if seen(c, "Trigami searched the web for you (query: " + described[0]))
        self.assertEqual(first_seen, 7, "the few lines reach the model on the call after the second failing check")
        rows = [r for r in audit_rows(self.audit_path) if r["reason"] == "second_failure"]
        self.assertEqual(len(rows), 1)
        lines = [d["line"] for k, d in self.events if k == "help_step" and d["line"].startswith("Searched the web for '")]
        self.assertTrue(any(described[0] in ln and "': found " in ln for ln in lines), lines)  # what was searched and what was found

    def test_the_research_rung_reuses_the_early_result_instead_of_searching_again(self):
        model = Model(loop_rule(extra_final_at=17))
        agent, _res = self.run_loop(model, fallback=FakeFallback())
        self.assertEqual(len([q for q in self.searches if "AssertionError node missing" in q]), 1, "second failure, then the sixth failure took the research rung")
        self.assertTrue(any(seen(c, "web search. Trigami searched the web") for c in model.calls), "the research rung still gave the model the results")
        reasons = [r["reason"] for r in audit_rows(self.audit_path)]
        self.assertIn("stuck", reasons)
        stuck_row = next(r for r in audit_rows(self.audit_path) if r["reason"] == "stuck")
        self.assertEqual(stuck_row["args"].get("status"), "reused")
        self.assertEqual(stuck_row["args"].get("chars"), 0)

    def test_an_early_search_records_its_cost_in_the_audit(self):
        model = Model(loop_rule(extra_final_at=12))
        self.run_loop(model)
        rows = audit_rows(self.audit_path)
        self.assertEqual(sorted(r["reason"] for r in rows), ["second_failure"])
        for r in rows:
            self.assertGreater(r["args"]["chars"], 20)
            self.assertEqual(r["args"]["status"], "ok")
            self.assertTrue(r["args"]["query"])

    def test_a_new_plan_step_makes_no_search(self):
        """Build 88: the plan-step-start search is gone (it fired on a late tick and was about work already finished)."""
        def rule(messages, n):
            if n == 1:
                return plan_set("implement the B+ tree page split", "write the notes")
            if n == 2:
                return call("plan", action="done", steps="1")
            if n == 3:
                return plan_set("implement the SQL parser and tokenizer", "write the notes")
            return say("done for now")
        model = Model(rule)
        self.run_loop(model)
        self.assertEqual(self.searches, [], self.searches)
        self.assertEqual(audit_rows(self.audit_path), [])
        self.assertFalse(any(seen(c, "Trigami searched the web for you") for c in model.calls))

    def test_a_wisdom_lesson_that_fits_skips_the_early_searches(self):
        model = Model(loop_rule(extra_final_at=12))
        agent = self.build(model)
        agent.ladder.wisdom_lookup = lambda: "Lesson: split the node before inserting."
        self.run_agent(agent)
        self.assertEqual(self.searches, [])
        self.assertEqual(audit_rows(self.audit_path), [])

    def test_with_web_search_unavailable_nothing_is_searched_and_nothing_breaks(self):
        model = Model(loop_rule(extra_final_at=12))
        agent, res = self.run_loop(model, search=False)
        self.assertEqual(self.searches, [])
        self.assertEqual(audit_rows(self.audit_path), [])
        self.assertEqual(res.status, "done")

    def test_a_search_that_finds_nothing_says_so_once_and_costs_the_model_no_text(self):
        model = Model(loop_rule(extra_final_at=12))
        agent = self.build(model)
        tb = agent.executor.toolbox
        import dataclasses
        tb.specs["web_search"] = dataclasses.replace(tb.specs["web_search"], func=lambda a: "no results for: " + str(a.get("query")))
        self.run_agent(agent)
        self.assertFalse(any(seen(c, "Trigami searched the web for you") for c in model.calls))
        lines = [d["line"] for k, d in self.events if k == "help_step" and d["line"].endswith("': nothing useful.")]
        self.assertTrue(lines)

    def test_the_same_query_is_never_made_twice_by_the_early_path(self):
        model = Model(loop_rule(extra_final_at=12))
        agent = self.build(model)
        self.run_agent(agent)
        hs = agent.helpsteps
        before = len(self.searches)
        again = hs.search(reason="second_failure")
        self.assertEqual(len(self.searches), before)
        self.assertEqual(again.query, "")
        self.assertTrue("already" in again.reason or "no error" in again.reason, again.reason)

    def test_an_ended_command_is_not_searched_early(self):
        from .test_b86_help_steps import QUIET
        self.shell_result = lambda k: QUIET

        def rule(messages, n):
            if n == 1:
                return plan_set("run the speed test", "write the notes")
            if n < 10:
                return call("shell", command=f"python -u speed_test.py {n}")
            return say("stopping")
        self.run_loop(Model(rule))
        self.assertEqual(self.searches, [], "Trigami's own words are never a query")


class NoNetworkInTests(unittest.TestCase):
    def test_a_bare_helpsteps_agent_with_no_search_tool_does_nothing(self):
        """A fake agent whose toolbox has no web_search (a job, Private mode, a test stub) makes no search and no row."""
        from types import SimpleNamespace

        from trigami.helpsteps import HelpSteps
        tb = SimpleNamespace(specs={})
        agent = SimpleNamespace(executor=SimpleNamespace(toolbox=tb), provider=SimpleNamespace(), _tracker=None)
        hs = HelpSteps(agent)
        out = hs.search(reason="second_failure")
        self.assertEqual((out.text, out.query), ("", ""))
        self.assertIn("switched off", out.reason)


class QueryCleanup(unittest.TestCase):
    """A harness query is a short plain description: whole words, symbols of the step kept, no braces, quotes or colons."""

    def test_a_failing_kinds_mapping_becomes_plain_words(self):
        from trigami.helpsteps import _kind_words
        self.assertEqual(_kind_words("{'insert': 56, 'select': 35, 'agg': 26, 'update': 1, 'snapshot'"), "insert, select, agg")
        self.assertEqual(_kind_words('{"select": 10, "insert": 1}'), "select, insert")
        self.assertEqual(_kind_words("NOT NULL, LIKE"), "NOT NULL, LIKE")

    def test_the_step_keeps_its_target_symbols_and_drops_dumps(self):
        from trigami.helpsteps import _query_words
        self.assertEqual(_query_words("Run grade.py, fix mismatches to >=98%, run speed test"), "Run grade.py, fix mismatches to >=98%, run speed test")
        got = _query_words("check rows [1, 2, 3, 4, 5, 6, 7, 8, 9] and 0xdeadbeef at 'a very long quoted dump of data here'")
        self.assertEqual(got, "check rows and at")
        self.assertEqual(_query_words('Build "MiniSQL": a {x} engine'), "Build MiniSQL a x engine")

    def test_cut_at_a_word_boundary_never_ends_on_a_small_word(self):
        from trigami.helpsteps import _cut_words, _fit_query
        self.assertEqual(_cut_words("Build MiniSQL a SQL database engine in pure Python", 48), "Build MiniSQL a SQL database engine in pure")
        self.assertEqual(_cut_words("Build MiniSQL a SQL database engine in pure Python", 36), "Build MiniSQL a SQL database engine")
        self.assertEqual(_cut_words("Run grade.py, fix mismatches to >=98%, run speed test, write REPORT.md", 50), "Run grade.py, fix mismatches to >=98%")
        long = ["word%d" % i for i in range(30)]
        q = _fit_query([" ".join(long)], "python")
        self.assertLessEqual(len(q.split()), 14)
        self.assertLessEqual(len(q), 120)
        self.assertTrue(q.endswith("python"))
        self.assertEqual(_fit_query(["do the thing in a"], "python"), "do the thing python")


if __name__ == "__main__":
    unittest.main()
