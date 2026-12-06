"""Golden replay (cleanup program WP0, part 2): three scripted runs through the real agent loop must send the same request bytes and emit
the same events as the stored record in tests/golden/replay/. A later refactor that moves one byte of a request fails here, with the first
differing request printed as a diff.

Regenerate on purpose (after a change that is meant to alter requests or events, and only then):
    TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_golden_replay.py

How the runs are built, and what is normalized, is written at the top of tests/golden/replay_harness.py.
"""

from __future__ import annotations

import json
import os
import sys
import unittest

from trigami import speed
from trigami.agent import QUIET_END_NUDGE, VERIFY_NUDGE  # noqa: F401  (VERIFY_NUDGE: the text the build run must have sent)

from .golden import replay_harness as h

UPDATE = os.environ.get("TRIGAMI_GOLDEN_UPDATE") == "1"  # exactly "1": the same rule in all three golden tests
REGEN = "TRIGAMI_GOLDEN_UPDATE=1 ./.venv/Scripts/python.exe -m pytest tests/test_golden_replay.py"


def _text(rp: "h.Replay") -> str:
    return "\n".join(json.dumps(r["body"], ensure_ascii=False) for r in rp.requests)


def _events(rp: "h.Replay", kind: str) -> list[dict]:
    return [e["data"] for e in rp.events if e["kind"] == kind]


@unittest.skipUnless(sys.platform == "win32", "the record was made on Windows (the shell tool text, the install-scope paragraph)")
class GoldenReplay(unittest.TestCase):
    maxDiff = None

    # ---- the comparison, shared by the three runs
    def check_record(self, rp: "h.Replay") -> None:
        req_path = h.GOLDEN_DIR / f"{rp.name}.jsonl"
        ev_path = h.GOLDEN_DIR / f"{rp.name}.events.jsonl"
        req_lines, ev_lines = h.record(rp)
        if UPDATE:
            h.GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
            req_path.write_text("\n".join(req_lines) + "\n", encoding="utf-8", newline="\n")
            ev_path.write_text("\n".join(ev_lines) + "\n", encoding="utf-8", newline="\n")
            return
        self.assertTrue(req_path.exists() and ev_path.exists(), f"no record for run '{rp.name}': generate it with\n  {REGEN}")
        stored = h.load_requests(req_path)
        fresh = [{"body": r["body"], "kind": r["kind"]} for r in rp.requests]
        for i, (s, f) in enumerate(zip(stored, fresh), 1):  # the stored hash itself must match its own stored body (a hand-edited record)
            self.assertEqual(h.digest(s["body"]), s["sha256"], f"{rp.name}: the record's request {i} does not match its own hash")
        fresh_hashes = [h.digest(r["body"]) for r in rp.requests]
        stored_hashes = [s["sha256"] for s in stored]
        if fresh_hashes != stored_hashes:
            self.fail(f"run '{rp.name}': the requests sent to the model changed ({len(fresh_hashes)} now, {len(stored_hashes)} recorded).\n"
                      + h.first_difference(stored, fresh) + f"\nIf the change is meant, regenerate with\n  {REGEN}")
        stored_events = ev_path.read_text(encoding="utf-8").splitlines()
        if stored_events != ev_lines:
            self.fail(f"run '{rp.name}': the emitted events changed.\n" + h.first_event_difference(stored_events, ev_lines)
                      + f"\nIf the change is meant, regenerate with\n  {REGEN}")

    # ---- run 1: plan, writes (batched), a program run, the end checks
    def test_build_run(self):
        rp = h.run_in_temp("build")
        # coverage: a later change must not silently stop the replay from reaching these
        self.assertEqual(rp.result["status"], "done", rp.result)
        self.assertGreaterEqual(len(_events(rp, "plan")), 4, "planning: the plan was set and ticked")
        tools = [e["name"] for e in _events(rp, "tool")]
        self.assertEqual(tools.count("write_file"), 2)
        self.assertIn("shell", tools)
        self.assertTrue(any(w["message"].startswith("the model said it was done without running what it built") for w in _events(rp, "warning")),
                        "the verify nudge did not fire")
        self.assertIn(VERIFY_NUDGE, _text(rp))
        gate = [g["decision"] for g in _events(rp, "gate")]
        self.assertIn("final_held", gate, "the gate did not hold a final answer with open steps")
        self.assertIn("goldfish_pass", gate, "the goldfish reader did not run")
        self.assertIn(speed.FINISH_NUDGE, _text(rp), "the finish nudge was not sent")
        kinds = [r["kind"] for r in rp.requests]
        self.assertEqual((kinds.count("goldfish"), kinds.count("finish_check")), (1, 1))
        fc = _events(rp, "finish_check")
        self.assertEqual(len(fc), 1)
        self.assertEqual(fc[0]["status"], "checked")
        self.assertGreaterEqual(sum("pytest" in c for c in rp.shell_commands), 2, "the end-of-run test rerun did not happen")
        self.check_record(rp)

    # ---- run 2: edits, a failing check, the stuck handling with its help steps
    def test_stuck_run(self):
        rp = h.run_in_temp("stuck")
        self.assertEqual(rp.result["status"], "done", rp.result)
        self.assertIn("edit_file", [e["name"] for e in _events(rp, "tool")])
        self.assertTrue(any(w["message"].startswith("Stuck:") for w in _events(rp, "warning")), "the stuck line did not appear")
        help_steps = _events(rp, "help_step")
        # Build 87: the harness searches early (step 6: the second failure), then the ladder's research rung reuses what was found (no
        # second search) and the fallback follows at once. Build 88: a new plan step no longer searches (it was a third line, at step 1).
        self.assertEqual([s["rung"] for s in help_steps], ["research", "research", "escalate"], help_steps)
        self.assertEqual(len(rp.searches), 1, "the early web searches (fakes) were not made once each, or the research rung searched again")
        self.assertEqual([r["kind"] for r in rp.requests].count("fallback"), 1, "the fallback model (a fake) was not asked once")
        self.assertIn("Advice from Claude", _text(rp), "the fallback's advice never reached the model")
        self.check_record(rp)

    # ---- run 3: old writes shortened, the history compacted
    def test_long_run(self):
        rp = h.run_in_temp("long")
        self.assertEqual(rp.result["status"], "done", rp.result)
        self.assertGreaterEqual(len(_events(rp, "elision")), 1, "no elision happened")
        self.assertIn(speed.PLACEHOLDER, _text(rp), "no request carried a shortened write")
        comp = _events(rp, "compaction")
        self.assertGreaterEqual(len(comp), 1, "no compaction happened")
        self.assertTrue(all(c["method"] == "summary" for c in comp), comp)
        kinds = [r["kind"] for r in rp.requests]
        self.assertEqual(kinds.count("summary"), len(comp))
        tools = [e["name"] for e in _events(rp, "tool")]
        self.assertIn("edit_file", tools)
        self.assertIn("write_file", tools)
        self.check_record(rp)


if __name__ == "__main__":
    unittest.main()
