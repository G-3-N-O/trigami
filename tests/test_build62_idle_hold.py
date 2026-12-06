"""Build 62: the idle stop does not put the engine to sleep while a run is active (for example waiting on an approval)."""
import time
import unittest
from types import SimpleNamespace

from trigami import agent
from trigami.providers.waking import WakingProvider
from trigami.share.wake import Wake


def make_wake(now):
    w = Wake(lambda: True, ["engine"], None, idle_s=600, clock=lambda: now[0], sleep=lambda s: None,
             spawn=lambda argv: SimpleNamespace(poll=lambda: None, terminate=lambda: None))
    w.started_by_us = True  # Trigami started this engine
    return w


class HoldTests(unittest.TestCase):
    def test_a_held_engine_is_not_stopped_however_long_it_idles(self):
        now = [0.0]
        w = make_wake(now)
        release = w.hold()
        now[0] = 5000.0  # a run waiting on approval for over an hour
        self.assertFalse(w.tick())
        self.assertTrue(w.started_by_us)
        release()
        self.assertFalse(w.tick())  # the idle clock restarts when the hold ends
        now[0] += 601
        self.assertTrue(w.tick())

    def test_release_twice_is_once(self):
        now = [0.0]
        w = make_wake(now)
        a, b = w.hold(), w.hold()
        a(); a()
        self.assertEqual(w.active, 1)
        b()
        self.assertEqual(w.active, 0)

    def agent_with(self, outcome):
        now = [0.0]
        w = make_wake(now)
        a = agent.Agent.__new__(agent.Agent)
        a.provider = WakingProvider(SimpleNamespace(), w)
        a.usage = None
        a._finish_card = lambda r: None
        a._emit = lambda *x, **k: None

        def run(task, ctx):
            self.assertEqual(w.active, 1)  # the hold is on while the run works
            now[0] = 9999.0
            self.assertFalse(w.tick())
            return outcome()
        a._run = run
        return a, w

    def test_hold_ends_when_the_run_finishes(self):
        a, w = self.agent_with(lambda: SimpleNamespace(status="done", steps=1, final="", timing=None))
        a.run("t")
        self.assertEqual(w.active, 0)

    def test_hold_ends_when_the_run_is_canceled(self):
        a, w = self.agent_with(lambda: SimpleNamespace(status="canceled", steps=1, final="", timing=None))
        a.run("t")
        self.assertEqual(w.active, 0)

    def test_hold_ends_when_the_run_fails(self):
        def boom():
            raise RuntimeError("provider blew up")
        a, w = self.agent_with(boom)
        with self.assertRaises(RuntimeError):
            a.run("t")
        self.assertEqual(w.active, 0)


if __name__ == "__main__":
    unittest.main()
