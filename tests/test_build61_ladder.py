"""Build 61, item 8: the 'when stuck' ladder ends with a question to the user, not a bare stop."""
import unittest

from trigami.ladder import Ladder, LadderConfig, RUNGS


class Spy:
    last_outcome = ""

    def escalate(self, req):
        from trigami.ladder import EscalationResult
        return EscalationResult("try X")

    def handoff(self, req):
        return True


def climb(lad, n=20):
    out = []
    for i in range(1, n):
        o = lad.on_stall(i * 4, 12, "goal", "fix the test")
        if o.kind == "act":
            out.append((o.rungs, o.nudge))
        if o.kind == "exhausted":
            out.append((("exhausted",), ""))
            break
    return out


class LadderQuestionTests(unittest.TestCase):
    def test_order_is_read_search_approach_fallback_ask(self):
        self.assertEqual([r for r in RUNGS if r in ("reanchor", "wisdom", "research", "split", "escalate", "ask_user")],
                         ["reanchor", "wisdom", "research", "escalate", "split", "ask_user"])  # build 69 (A11): the fallback before a new approach

    def test_the_last_rung_asks_the_user_and_lists_what_was_tried(self):
        lad = Ladder(LadderConfig(can_switch_mode=False, research=True, escalation=True, handoff=True), escalator=Spy())
        fired = climb(lad)
        names = [r for rungs, _ in fired for r in rungs]
        self.assertEqual(names[-2:], ["ask_user", "exhausted"])
        nudge = next(n for rungs, n in fired if "ask_user" in rungs)
        self.assertIn("ask the user", nudge)
        self.assertIn("searching the web", nudge)
        self.assertIn("different approach", nudge)

    def test_no_rung_repeats_in_an_episode(self):
        lad = Ladder(LadderConfig(can_switch_mode=True, research=True, escalation=True, handoff=True), escalator=Spy())
        names = [r for rungs, _ in climb(lad) for r in rungs if r != "exhausted"]
        self.assertEqual(len(names), len(set(names)))

    def test_events_say_the_rung_in_plain_words(self):
        events = []
        lad = Ladder(LadderConfig(can_switch_mode=False), lambda k, d: events.append((k, d)))
        lad.on_stall(4, 6, "g", "s")
        fired = [d for k, d in events if k == "ladder" and d["status"] == "fired"]
        self.assertIn("reading the real error", fired[0]["message"])

    def test_first_rung_tells_the_model_to_show_the_output(self):
        lad = Ladder(LadderConfig(can_switch_mode=False))
        nudge = lad.on_stall(4, 6, "g", "s").nudge
        self.assertIn("Out-Null", nudge)


class WisdomRungTests(unittest.TestCase):
    def test_wisdom_rung_fires_second_with_the_lessons_and_is_skipped_when_empty(self):
        lad = Ladder(LadderConfig(can_switch_mode=False))
        lad.wisdom_lookup = lambda: "- on buildhost, back up code only"
        first = lad.on_stall(4, 6, "g", "s")
        second = lad.on_stall(8, 6, "g", "s")
        self.assertEqual(first.rungs, ("reanchor",))
        self.assertEqual(second.rungs, ("wisdom",))
        self.assertIn("back up code only", second.nudge)
        self.assertIn("advice only", second.nudge)  # review H1f: the rung says "advice only, check before using", not "try what they say"
        self.assertNotIn("Try what they say", second.nudge)
        lad2 = Ladder(LadderConfig(can_switch_mode=False))
        lad2.on_stall(4, 6, "g", "s")
        self.assertEqual(lad2.on_stall(8, 6, "g", "s").rungs, ("split",))  # nothing in the bank: skipped

    def test_a_failing_lookup_never_crashes_the_ladder(self):
        lad = Ladder(LadderConfig(can_switch_mode=False))
        lad.wisdom_lookup = lambda: 1 / 0
        lad.on_stall(4, 6, "g", "s")
        self.assertEqual(lad.on_stall(8, 6, "g", "s").rungs, ("split",))


if __name__ == "__main__":
    unittest.main()
