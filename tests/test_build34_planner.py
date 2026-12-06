"""Build 34, planner scope: milestones follow the parts the goal names; validation and polish milestones the goal never
asked for are dropped; a list longer than the goal is retried once and then folded, never a failed job."""

from __future__ import annotations

import json
import unittest

from trigami.job import planner as pl

from .test_job import FakeProvider, planner_with

NOTES_GOAL = ("a command-line note-taker: notes.py with add, list and search backed by a JSON file, with unit tests; "
              "then a README")
TWO_PARTS = "Build a small calculator module and write unit tests for it."


def reply(*titles):
    return json.dumps({"milestones": [{"title": t, "task": f"do {t}", "test": f"python t{i}.py"}
                                      for i, t in enumerate(titles, 1)]})


SEVEN = ("Scaffold project", "Storage layer", "Add command", "List command", "Search command", "Input validation",
         "Unit tests and README")


class CounterTests(unittest.TestCase):
    def test_parts_of_real_goals(self):
        self.assertEqual(pl.count_parts(NOTES_GOAL), 2, "'add, list and search' is one part")
        self.assertEqual(pl.scope_cap(NOTES_GOAL, 12), 3)
        self.assertEqual(pl.count_parts("Build a calculator. Add unit tests. Write a README."), 3)
        self.assertEqual(pl.count_parts("1. parser 2. evaluator 3. tests"), 3)
        self.assertEqual(pl.count_parts("a tiny web page"), 1)
        self.assertEqual(pl.count_parts(""), 1)

    def test_cap_bounds(self):
        self.assertEqual(pl.scope_cap("a tiny web page", 12), 3)
        self.assertEqual(pl.scope_cap(NOTES_GOAL, 2), 2, "never above the job's own cap")
        self.assertEqual(pl.scope_cap("; ".join(f"part number {i}" for i in range(20)), 12), 12)


class ExtrasTests(unittest.TestCase):
    def ms(self, *titles):
        return [pl.new_milestone(t, "x", "y") for t in titles]

    def test_validation_and_polish_titles_are_dropped_when_the_goal_never_names_them(self):
        got = pl.drop_extras(self.ms("Add and list", "Input validation", "Polish output", "Tests"), NOTES_GOAL)
        self.assertEqual([m["title"] for m in got], ["Add and list", "Tests"])

    def test_the_goal_naming_validation_keeps_it(self):
        got = pl.drop_extras(self.ms("Parser", "Input validation", "Tests"), "a parser with input validation and tests")
        self.assertEqual(len(got), 3)

    def test_the_goals_own_words_keep_the_matching_kind_of_work(self):
        goal = "Build a tool and optimize it, with logging to a file"
        got = pl.drop_extras(self.ms("Core", "Optimise the search", "Logging module", "Input validation", "Tests"), goal)
        self.assertEqual([m["title"] for m in got], ["Core", "Optimise the search", "Logging module", "Tests"])

    def test_never_below_two_and_the_last_milestone_stays(self):
        got = pl.drop_extras(self.ms("Validation", "Polish"), NOTES_GOAL)
        self.assertEqual([m["title"] for m in got], ["Validation", "Polish"])
        got = pl.drop_extras(self.ms("Core", "Polish", "Edge case handling"), NOTES_GOAL)
        self.assertEqual([m["title"] for m in got], ["Core", "Edge case handling"])


class PlanTests(unittest.TestCase):
    def test_a_list_within_the_cap_is_returned_as_is(self):
        p, _ = planner_with(FakeProvider([reply("notes.py with add, list, search", "Unit tests", "README")]))
        self.assertEqual(len(p.plan(NOTES_GOAL)), 3)

    def test_the_prompt_states_the_cap_and_forbids_extras(self):
        prov = FakeProvider([reply("A", "B")])
        p, _ = planner_with(prov)
        p.plan(NOTES_GOAL)
        system = prov.calls[0][0][0]["content"]
        self.assertIn("between 2 and 3 milestones", system)
        self.assertIn("input validation", system)
        self.assertNotIn("{cap}", system)

    def test_seven_milestones_are_retried_once_with_the_reason(self):
        prov = FakeProvider([reply(*SEVEN), reply("Notes tool", "Unit tests", "README")])
        p, _ = planner_with(prov)
        got = p.plan(NOTES_GOAL)
        self.assertEqual([m["title"] for m in got], ["Notes tool", "Unit tests", "README"])
        self.assertIn("at most 3 milestones", prov.calls[1][0][1]["content"])

    def test_a_stubborn_planner_is_folded_not_failed(self):
        notes = []
        prov = FakeProvider([reply(*SEVEN), reply(*SEVEN)])
        p, _ = planner_with(prov, notes=notes)
        got = p.plan(NOTES_GOAL)
        self.assertEqual(len(got), 3)
        self.assertEqual(got[-1]["test"], "python t7.py", "the last milestone's check is kept")
        self.assertIn("Search command", got[-1]["task"] + got[1]["task"] + got[0]["task"])
        self.assertTrue(any("folding" in n for n in notes))

    def test_validation_milestone_is_dropped_even_within_the_cap(self):
        p, _ = planner_with(FakeProvider([reply("Notes tool", "Input validation", "Unit tests and README")]))
        self.assertEqual([m["title"] for m in p.plan(NOTES_GOAL)], ["Notes tool", "Unit tests and README"])

    def test_a_good_list_after_an_unreadable_one_still_works_and_two_unreadable_still_fail(self):
        p, _ = planner_with(FakeProvider(["no json", reply("A", "B")]))
        self.assertEqual(len(p.plan(TWO_PARTS)), 2)
        p, _ = planner_with(FakeProvider(["no json", "still none"]))
        with self.assertRaises(pl.PlanFailed):
            p.plan(TWO_PARTS)


class ReviseTests(unittest.TestCase):
    def remaining(self):
        return [pl.new_milestone("Tests", "t", "x"), pl.new_milestone("README", "r", "y")]

    def test_a_replan_cannot_inflate_the_list(self):
        prov = FakeProvider([reply("A", "B", "C", "D", "E")])
        p, _ = planner_with(prov)
        self.assertIsNone(p.revise(NOTES_GOAL, ["d1"], self.remaining(), "", 10))
        self.assertIn("between 1 and 3 milestones", prov.calls[0][0][0]["content"])

    def test_a_replan_drops_validation_the_goal_never_asked_for(self):
        p, _ = planner_with(FakeProvider([reply("Tests", "Input validation", "README")]))
        got = p.revise(NOTES_GOAL, ["d1"], self.remaining(), "", 10)
        self.assertEqual([m["title"] for m in got], ["Tests", "README"])


if __name__ == "__main__":
    unittest.main()


class NoNewWorkTests(unittest.TestCase):
    def test_a_milestone_with_no_new_work_records_no_commit(self):
        from .test_job import LoopTests, ms, sh
        case = LoopTests("test_every_milestone_passes_and_is_committed")
        case.setUp()
        try:
            lp = case.loop(case.writer("a.txt", "a.txt"), ms("First", "Second"))
            p = lp.start("one file", "stub")
            assert p.state == "done", p.reason
            assert p.milestones[0]["commit"], "the first milestone made a commit"
            assert p.milestones[1]["commit"] == ""
            assert "No new work" in p.milestones[1]["notes"]
            assert p.last_good == p.milestones[0]["commit"], "the last good commit is still the first one"
        finally:
            case.doCleanups()
