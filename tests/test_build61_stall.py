"""Build 61 (7c, 6e): a long tool call is a wait, not a stall; remote reads count as activity."""

import unittest

from trigami.track import SLOW_TOOL_SECS, ToolCallCtx, TrackConfig, Tracker


def tracker():
    events = []
    t = Tracker("goal", 50, TrackConfig(stall_steps=4), lambda k, d: events.append((k, d)))
    t.plan.steps, t.plan.done = ["a", "b"], [False, False]
    t._wrote = True  # past orientation: the short credit applies
    return t, events


def feed(t, calls):
    out = []
    for i, (name, args, secs) in enumerate(calls, start=1):
        out.append(t.after_tool_call(ToolCallCtx(i, name, args, "ok", f"out {i}", secs)))
    return out


class SlowCalls(unittest.TestCase):
    def test_without_slow_calls_the_same_run_stalls(self):
        t, ev = tracker()
        feed(t, [("shell", {"command": f"ls d{i}"}, 1.0) for i in range(1, 6)])
        self.assertTrue([1 for k, d in ev if k == "loop" and d.get("detail") == "stall"])

    def test_a_long_call_does_not_advance_the_stall_counter(self):
        t, ev = tracker()
        calls = [("shell", {"command": f"ls d{i}"}, 1.0) for i in range(1, 4)] + [("shell", {"command": "ls slow"}, SLOW_TOOL_SECS + 270)]
        feed(t, calls)
        self.assertFalse([1 for k, d in ev if k == "loop" and d.get("detail") == "stall"])


class RemoteReads(unittest.TestCase):
    def test_distinct_remote_reads_are_activity_but_rereading_the_same_file_stalls(self):
        t, ev = tracker()
        t._wrote = False  # an investigation step
        feed(t, [("remote_read_file", {"path": f"f{i}.py"}, 0.5) for i in range(1, 6)])
        self.assertFalse([1 for k, d in ev if k == "loop" and d.get("detail") == "stall"])
        t2, ev2 = tracker()
        feed(t2, [("remote_read_file", {"path": "same.py"}, 0.5)] * 8)
        self.assertTrue([1 for k, d in ev2 if k == "loop"])


if __name__ == "__main__":
    unittest.main()
