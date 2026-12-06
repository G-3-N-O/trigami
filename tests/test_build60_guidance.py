"""Build 60: edge-case self-check, plan ticking and the quieter cache audit row."""

import unittest

from trigami import agent
from trigami.agent import CACHE_REREAD_TOKENS, HABITS


class GuidanceTests(unittest.TestCase):
    def test_habits_ask_for_edge_cases_and_ticking(self):
        for word in ("negative number", "minus", "zero", "empty input", "Tick each plan step"):
            self.assertIn(word, HABITS)
        self.assertNotIn("spreadsheet", HABITS.lower())  # generic, not tied to the case that found it

    def test_ordinary_growth_is_not_audited(self):
        self.assertGreaterEqual(CACHE_REREAD_TOKENS, 6000)
        logged = []
        a = agent.Agent.__new__(agent.Agent)
        a._audit_event = lambda kind, **kw: logged.append(kind)
        a._elide_cut = 0

        class Row:
            estimated = False
            prompt_tokens, cached_tokens, cache_hit = 30000, 26000, 0.87

        class Turn:
            timings = {"prompt_tokens": 30000, "cached_tokens": 26000}

        a._audit_cache_reread(Row, Turn, 5)
        self.assertEqual(logged, [])  # a 4,000-token re-read at 87% reuse
        Row.cached_tokens, Row.cache_hit = 20000, 0.66
        a._audit_cache_reread(Row, Turn, 6)
        self.assertEqual(logged, ["cache"])  # a 10,000-token re-read is still written

    def test_wrap_up_note_carries_edge_cases(self):
        from trigami.track import Tracker
        import inspect
        src = inspect.getsource(Tracker.anchor)
        self.assertIn("negative number", src)
        self.assertIn("mark every plan step", src)


if __name__ == "__main__":
    unittest.main()
