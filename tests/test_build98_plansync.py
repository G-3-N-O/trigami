"""Build 98 (fix 1): the plan look asks "which of the steps are finished?" when the work is ONE step past the first open step (it was two).

TinyRegex 1 (1.21.12) wrote its whole package on plan step 2 while step 1 ("probe python -I", no check that can pass) stayed open for 274 steps:
the work was one step past the first open step, so the line never went out. The replay of that run is in test_build98_tinyregex.py; these are
the small cases through the real Agent and Tracker with a scripted model."""

from __future__ import annotations

import unittest

from trigami import track

from .gate_helpers import call, plan_set, say
from .test_b85_stuck import Model, Stuck, seen


class OneStepPastTests(Stuck):
    STEPS = ("Probe the python environment", "Write the catalog", "Write the CLI shell")

    def run_it(self, file_name, calls=50):
        def rule(messages, n):
            if n == 1:
                return plan_set(*self.STEPS)
            if n >= calls:
                return say("stopping")
            return call("write_file", path=file_name, content=f"VALUE = {n}\n")
        model = Model(rule)
        agent = self.build(model, max_steps=80)
        self.run_agent(agent)
        return model, agent

    def test_work_on_step_2_with_step_1_open_asks_which_steps_are_finished(self):
        model, agent = self.run_it("catalog.py")
        notes = [i for i, c in enumerate(model.calls, 1) if seen(c, "Which of the steps")]
        self.assertTrue(notes, "the line went out although the work is only one step past the open step")
        self.assertGreaterEqual(notes[0], track.SYNC_LAG_EVENTS, "not before the work had been there for SYNC_LAG_EVENTS file changes")
        self.assertLessEqual(notes[0], track.SYNC_LAG_EVENTS + 5)
        text = next(m["content"] for m in model.calls[notes[0] - 1] if "Which of the steps" in str(m.get("content")))
        self.assertIn("step 1 as open", text)
        self.assertIn("step 2", text)

    def test_work_on_the_first_open_step_never_asks(self):
        model, agent = self.run_it("probe.py")  # names step 1: the work is not past it
        self.assertFalse([i for i, c in enumerate(model.calls, 1) if seen(c, "Which of the steps")])

    def test_the_line_goes_out_at_most_three_times_and_forty_steps_apart(self):
        model, agent = self.run_it("catalog.py", calls=140)
        self.assertLessEqual(agent._tracker._syncs, track.SYNC_MAX)
        notes = []
        had = False
        for i, c in enumerate(model.calls, 1):
            has = any("Which of the steps" in str(m.get("content")) for m in c[-3:])
            if has and not had:
                notes.append(i)
            had = has
        for a, b in zip(notes, notes[1:]):
            self.assertGreaterEqual(b - a, track.SYNC_EVERY_STEPS)


if __name__ == "__main__":
    unittest.main()
