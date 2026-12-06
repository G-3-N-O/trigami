"""Build 61: the context breakdown (parts add up to the bar), manual "Compact now" and /compact."""

import json
import shutil
import subprocess
import threading
import unittest
from pathlib import Path

from trigami.context_parts import PART_KEYS, context_parts, raw_sizes
from trigami.track import compactable

from .gate_helpers import GateCase, ScriptProvider, call, say

ROOT = Path(__file__).resolve().parent.parent


class PartsMath(unittest.TestCase):
    def test_parts_sum_to_used_and_the_bar(self):
        for used, window, at in ((0, 1000, 80), (333, 1000, 80), (799, 1000, 80), (800, 1000, 80), (950, 1000, 80),
                                 (1200, 1000, 80), (50, 7, 50)):
            sizes = {"instructions": 1234, "tools": 777, "notes": 51, "conversation": 3000, "tool_results": 9}
            p = context_parts(used, window, at, sizes)
            self.assertEqual(sum(p[k] for k in PART_KEYS), used, (used, window))
            if used <= window:
                self.assertEqual(used + p["free"] + p["buffer"], window, (used, window))
            self.assertTrue(all(isinstance(v, int) and v >= 0 for v in p.values()))

    def test_buffer_is_the_part_above_the_compaction_threshold(self):
        p = context_parts(100, 1000, 80, {"conversation": 5})
        self.assertEqual((p["buffer"], p["free"]), (200, 700))

    def test_raw_sizes_native_and_text_mode(self):
        msgs = [{"role": "system", "content": "SYS" * 10 + "NOTES"}, {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]}, {"role": "tool", "content": "x" * 100}]
        s = raw_sizes(msgs, [{"name": "t"}], notes_chars=5)
        self.assertEqual(s["notes"], 5)
        self.assertEqual(s["tool_results"], 100)
        self.assertGreater(s["tools"], 0)
        self.assertGreater(s["conversation"], 5)
        text = [{"role": "system", "content": "intro\nAvailable tools:\n- a: x\n- b: y\nFORMAT"},
                {"role": "user", "content": "<tool_result>\nabc\n</tool_result>"}]
        t = raw_sizes(text, None, 0, "FORMAT")
        self.assertEqual(t["tools"], len("- a: x\n- b: y\n"))
        self.assertGreater(t["tool_results"], 0)
        self.assertEqual(t["conversation"], 0)

    def test_compactable_matches_compact_messages(self):
        base = [{"role": "system", "content": "s"}, {"role": "user", "content": "goal"}]
        self.assertFalse(compactable(base, 2))
        turns = [{"role": "assistant", "content": str(i)} for i in range(3)]
        self.assertTrue(compactable(base + turns, 2))
        self.assertFalse(compactable(base + turns[:2], 2))


class AgentEvents(GateCase):
    def test_context_pct_carries_parts_that_add_up(self):
        provider = ScriptProvider(call("read_file", path="a.txt"), say("done"))
        self.agent(provider, context_window=8000, input_budget=6000, memory="Remember: blue.").run("read a")
        pcts = [d for k, d in self.events if k == "context_pct"]
        self.assertTrue(pcts)
        for d in pcts:
            p = d["parts"]
            self.assertEqual(sum(p[k] for k in PART_KEYS), d["used"])
            self.assertEqual(d["used"] + p["free"] + p["buffer"], d["window"])
            self.assertGreater(p["instructions"], 0)
            self.assertGreater(p["tools"], 0)
            self.assertGreater(p["notes"], 0)
            self.assertIn("can_compact", d)
        self.assertGreater(pcts[-1]["parts"]["tool_results"], 0)
        json.dumps(pcts[-1])  # numbers only: it goes to the LAN page

    def test_manual_compact_cuts_at_the_next_step_with_sizes(self):
        provider = ScriptProvider(*[call("read_file", path="a.txt") for _ in range(4)], say("SUMMARY"), say("done"))
        agent = self.agent(provider, context_window=80000, input_budget=60000, keep_turns=1)
        ev = threading.Event()
        agent.compact_request = ev
        outer = agent._emit
        seen = []

        def on(kind, data):
            outer(kind, data)
            if kind == "context_pct":
                seen.append(data)
                if len(seen) == 3:
                    ev.set()
        agent._emit = on
        agent.run("read a many times")
        comp = [d for k, d in self.events if k == "compaction"]
        self.assertEqual(len(comp), 1, [k for k, _ in self.events])
        self.assertTrue(comp[0]["manual"])
        self.assertGreater(comp[0]["tokens_before"], 0)
        self.assertFalse(ev.is_set())  # taken once: pressing twice cuts once

    def test_manual_compact_with_nothing_to_cut_says_so(self):
        provider = ScriptProvider(say("done"))
        agent = self.agent(provider, context_window=80000, input_budget=60000)
        ev = threading.Event()
        ev.set()
        agent.compact_request = ev
        agent.run("hi")
        self.assertFalse([1 for k, _ in self.events if k == "compaction"])
        self.assertTrue([1 for k, d in self.events if k == "warning" and "Nothing to compact" in d["message"]])
        self.assertFalse(ev.is_set())


class JsSuite(unittest.TestCase):
    def test_ctxbreakdown_suite_passes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "ctxbreakdown.test.js")], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()


class CompactRequestApi(unittest.TestCase):
    def _runner(self, running: bool):
        from types import SimpleNamespace
        from trigami.ui.runner import Runner
        r = Runner.__new__(Runner)
        r.app = SimpleNamespace(run_id="abc" if running else None)
        r.compact_event = threading.Event()
        return r

    def test_request_while_running_sets_the_event_and_twice_is_harmless(self):
        r = self._runner(True)
        self.assertEqual(r.request_compact(), {"queued": True, "already": False})
        self.assertEqual(r.request_compact(), {"queued": True, "already": True})
        self.assertTrue(r.compact_event.is_set())

    def test_request_when_idle_is_refused_with_words(self):
        from trigami.ui.store import ApiError
        r = self._runner(False)
        with self.assertRaises(ApiError) as cm:
            r.request_compact()
        self.assertEqual(cm.exception.status, 409)
        self.assertFalse(r.compact_event.is_set())

    def test_slash_compact_never_becomes_a_task(self):
        from types import SimpleNamespace
        from trigami.ui import api
        r = self._runner(True)
        r.answer_checkin = lambda task: False
        app = SimpleNamespace(runner=r)
        status, body = api.post_run(app, SimpleNamespace(body={"task": " /Compact ", "queue": True}))
        self.assertEqual((status, body["queued"]), (200, True))
        self.assertTrue(r.compact_event.is_set())
