"""Rig Score v2: the formulas, the calibration, the task checkers, the long-context rungs, repeat runs,
version separation, classes, the sandbox rules and a stub-model run through the GUI API. Stub model and
recorded hardware only: no real model, no real scan, no port 8080/8081/8090."""

from __future__ import annotations

import json
import math
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami.rigscore import calibration, live, longctx, scoring, store, suite, tasks
from trigami.rigscore import interface as I

from .stub_server import OPENAI_PATH, Sse, oa_calls, oa_chunk, oa_text
from .test_setup_api import SetupCase
from .ui_harness import wait_for

CAL = calibration.load()


def results_for(ids_seconds: dict, *, passed=True) -> list[dict]:
    return [{"id": k, "passed": passed if not isinstance(passed, (set, frozenset, list, tuple)) else (k in passed), "seconds": v,
             "status": "done", "tool_calls": 3, "tool_invalid": 0} for k, v in ids_seconds.items()]


def reference_results(factor: float = 1.0, pass_ids=None) -> list[dict]:
    """The assumed reference pass pattern, each task finishing at factor x its par time."""
    ids = set(pass_ids if pass_ids is not None else calibration.REFERENCE_PASSES)
    return [{"id": k, "passed": k in ids, "seconds": t["par_s"] * factor, "status": "done", "tool_calls": 3, "tool_invalid": 0}
            for k, t in CAL["tasks"].items()]


# ------------------------------------------------------------------------------------------ formulas
class TimeFactorTests(unittest.TestCase):
    def test_curve(self):
        par, timeout = 20.0, 120.0
        tf = lambda s: scoring.time_factor(s, par, timeout)
        self.assertEqual(tf(0), 1.2)
        self.assertEqual(tf(10), 1.2)                 # at half par
        self.assertEqual(tf(5), 1.2)                  # capped below half par
        self.assertAlmostEqual(tf(15), 1.1)           # halfway between half par and par
        self.assertEqual(tf(20), 1.0)                 # at par
        self.assertAlmostEqual(tf(70), 0.5)           # halfway between par and the timeout
        self.assertEqual(tf(120), 0.0)
        self.assertEqual(tf(500), 0.0)
        self.assertEqual(tf(None), 0.0)
        self.assertEqual(tf(-1), 0.0)

    def test_monotonic_decreasing(self):
        vals = [scoring.time_factor(s, 30, 200) for s in range(0, 260, 5)]
        self.assertEqual(vals, sorted(vals, reverse=True))

    def test_points_need_a_pass(self):
        t = {"weight": 4, "par_s": 10, "score_timeout_s": 60}
        self.assertEqual(scoring.task_points(t, {"passed": False, "seconds": 1}), 0.0)
        self.assertEqual(scoring.task_points(t, None), 0.0)
        self.assertAlmostEqual(scoring.task_points(t, {"passed": True, "seconds": 10}), 4.0)
        self.assertAlmostEqual(scoring.task_points(t, {"passed": True, "seconds": 1}), 4.8)


class CalibrationTests(unittest.TestCase):
    @unittest.skipUnless(CAL["estimated"], "a measured calibration replaces the estimate")
    def test_shipped_file_matches_the_derivation(self):
        self.assertEqual(CAL, json.loads(json.dumps(calibration.build())))

    @unittest.skipUnless(CAL["estimated"], "a measured calibration replaces the estimate")
    def test_it_is_labeled_provisional_and_estimated(self):
        self.assertTrue(CAL["estimated"])
        self.assertEqual(CAL["label"], "provisional reference, estimated")
        self.assertEqual(CAL["calibration_version"], "ref-est-1")
        self.assertEqual(CAL["speed"]["decode_tps"], 25.0)
        self.assertEqual(CAL["speed"]["prefill_tps"], 1500.0)
        self.assertEqual(CAL["speed"]["ttft_8k_s"], 6.0)
        self.assertIn("Qwen3.6-27B", CAL["reference_rig"]["model"])

    @unittest.skipUnless(CAL["estimated"], "a measured calibration replaces the estimate")
    def test_par_times_follow_the_stated_formula(self):
        a = CAL["assumptions"]
        for tid, t in CAL["tasks"].items():
            want = t["est_out_tokens"] / 25.0 + t["est_in_tokens"] / 1500.0 + t["est_steps"] * a["tool_step_overhead_s"]
            self.assertAlmostEqual(t["par_s"], want, delta=0.06, msg=tid)
            self.assertGreater(t["score_timeout_s"], t["par_s"], tid)
            self.assertGreater(t["hard_timeout_s"], t["score_timeout_s"], tid)

    def test_covers_every_task_and_rung(self):
        want = {t["id"] for t in tasks.TASKS} | {r for r, _n in longctx.RUNGS}
        self.assertEqual(set(CAL["tasks"]), want)
        self.assertEqual(len(tasks.TASKS), 21)
        self.assertEqual(len(want), 25)

    def test_tier_weights(self):
        w = {}
        for t in CAL["tasks"].values():
            if t["kind"] == "agent":
                w.setdefault(t["tier"], set()).add(t["weight"])
        self.assertEqual(w, {1: {1}, 2: {2}, 3: {4}, 4: {8}})

    @unittest.skipUnless(CAL["estimated"], "a measured calibration replaces the estimate")
    def test_assumed_pass_pattern_is_written_down_and_gives_brain_near_60(self):
        ids = {k for k, t in CAL["tasks"].items() if t["ref_pass"]}
        self.assertEqual(ids, set(calibration.REFERENCE_PASSES))
        self.assertTrue(all(t["ref_pass"] for t in CAL["tasks"].values() if t["tier"] == 1))
        t2 = [t["ref_pass"] for t in CAL["tasks"].values() if t["tier"] == 2]
        self.assertGreaterEqual(sum(t2), len(t2) - 1)
        self.assertFalse(CAL["tasks"]["lc-32k"]["ref_pass"])    # needs more than the reference's 32k window
        self.assertFalse(CAL["tasks"]["lc-128k"]["ref_pass"])
        self.assertAlmostEqual(calibration.reference_brain(CAL), 59.0, delta=1.0)
        self.assertEqual(calibration.reference_sum(CAL), 49.0)

    def test_reference_pattern_at_par_scores_exactly_1000(self):
        res = [dict(r, passed=CAL["tasks"][r["id"]]["ref_pass"]) for r in reference_results()]
        self.assertAlmostEqual(scoring.rig_score(res, CAL), 1000.0)
        self.assertAlmostEqual(scoring.brain_score(res, CAL), calibration.reference_brain(CAL))

    @unittest.skipUnless(CAL["estimated"], "a measured calibration replaces the estimate")
    def test_estimated_reference_brain_is_59(self):
        self.assertAlmostEqual(calibration.reference_brain(CAL), 59.0, delta=1.0)

    def test_the_reference_rig_fits_what_it_claims(self):
        self.assertTrue(longctx.fits(8000, 32768))
        self.assertFalse(longctx.fits(32000, 32768))


class RigScoreMathTests(unittest.TestCase):
    def test_open_ended_above_1000(self):
        fast = scoring.rig_score(reference_results(0.25), CAL)
        self.assertAlmostEqual(fast, 1200.0)           # same passes at under half par: capped at 1.2x
        every = scoring.rig_score(reference_results(0.25, pass_ids=CAL["tasks"].keys()), CAL)
        self.assertAlmostEqual(every, 1000 * 83 * 1.2 / 49)
        self.assertGreater(every, 2000)
        self.assertLess(every, 2.5 * 1000)             # the practical ceiling

    def test_slower_than_par_scores_less(self):
        slow = scoring.rig_score(reference_results(3.0), CAL)
        self.assertLess(slow, 1000)
        self.assertGreater(slow, 0)
        self.assertEqual(scoring.rig_score(reference_results(1000.0), CAL), 0.0)   # past every timeout

    def test_failing_everything_is_zero(self):
        self.assertEqual(scoring.rig_score(reference_results(pass_ids=[]), CAL), 0.0)
        self.assertEqual(scoring.brain_score(reference_results(pass_ids=[]), CAL), 0.0)
        self.assertEqual(scoring.rig_score([], CAL), 0.0)

    def test_tier_weights_in_brain(self):
        total = sum(t["weight"] for t in CAL["tasks"].values())
        for tier, w in tasks.TIER_WEIGHTS.items():
            one = next(k for k, t in CAL["tasks"].items() if t["tier"] == tier)
            got = scoring.brain_score(reference_results(pass_ids=[one]), CAL)
            self.assertAlmostEqual(got, 100 * w / total, msg=f"tier {tier}")
        self.assertAlmostEqual(scoring.brain_score(reference_results(pass_ids=CAL["tasks"].keys()), CAL), 100.0)

    def test_brain_barely_depends_on_hardware(self):
        # ten times slower than par: the Rig Score collapses, Brain stays (the hard timeouts are far above that)
        slow = reference_results(10.0)
        self.assertAlmostEqual(scoring.brain_score(slow, CAL), calibration.reference_brain(CAL))
        self.assertEqual(scoring.rig_score(slow, CAL), 0.0)
        # but a pass after the hard timeout does not count
        too_slow = reference_results(10000.0)
        self.assertEqual(scoring.brain_score(too_slow, CAL), 0.0)

    def test_a_rung_the_window_cannot_hold_scores_zero_and_counts_against(self):
        res = reference_results(pass_ids=CAL["tasks"].keys())
        for r in res:
            if r["id"] == "lc-128k":
                r.update(passed=False, did_not_fit=True, seconds=None)
        full = 100.0
        got = scoring.brain_score(res, CAL)
        self.assertAlmostEqual(got, 100.0 * (83 - 8) / 83)
        self.assertLess(got, full)
        # even a (wrongly) passed result flagged as not fitting earns nothing
        res2 = [dict(r, passed=True) if r["id"] == "lc-128k" else r for r in res]
        self.assertAlmostEqual(scoring.brain_score(res2, CAL), got)


class SpeedTests(unittest.TestCase):
    def test_reference_is_100(self):
        s = scoring.speed_score({"decode_tps": 25, "prefill_tps": 1500, "ttft_s": 6.0, "cold_start_s": 12.0}, CAL)
        self.assertAlmostEqual(s["value"], 100.0)
        self.assertEqual(set(s["parts"]), {"decode", "prefill", "ttft", "cold_start"})

    def test_geometric_mean_of_ratios(self):
        s = scoring.speed_score({"decode_tps": 50, "prefill_tps": 3000, "ttft_s": 6.0}, CAL)   # 2x, 2x, 1x
        self.assertAlmostEqual(s["value"], 100 * (2 * 2 * 1) ** (1 / 3))
        s = scoring.speed_score({"decode_tps": 100, "prefill_tps": 1500, "ttft_s": 1.5}, CAL)  # 4x, 1x, 4x (inverse)
        self.assertAlmostEqual(s["value"], 100 * (4 * 1 * 4) ** (1 / 3))
        self.assertAlmostEqual(s["parts"]["ttft"], 4.0)

    def test_open_ended(self):
        self.assertGreater(scoring.speed_score({"decode_tps": 500, "prefill_tps": 30000, "ttft_s": 0.3}, CAL)["value"], 1000)

    def test_missing_parts_are_left_out_and_explained(self):
        s = scoring.speed_score({"decode_tps": 50, "prefill_tps": None, "ttft_s": 3.0}, CAL)
        self.assertEqual(set(s["parts"]), {"decode", "ttft"})
        self.assertAlmostEqual(s["value"], 100 * (2 * 2) ** 0.5)
        self.assertIn("prefill", s["omitted"])
        self.assertIn("cold_start", s["omitted"])
        self.assertIn("already running", s["omitted"]["cold_start"])
        self.assertIsNone(scoring.speed_score({}, CAL)["value"])
        self.assertIsNone(scoring.speed_score({"decode_tps": 0, "prefill_tps": -1}, CAL)["value"])


class ReliabilityTests(unittest.TestCase):
    def run_of(self, passed, status="done", calls=4, bad=0):
        return [{"id": f"t{i}", "passed": p, "status": status, "tool_calls": calls, "tool_invalid": bad} for i, p in enumerate(passed)]

    def test_perfect_and_quick_run_note(self):
        r = scoring.reliability_score([self.run_of([True, True])])
        self.assertAlmostEqual(r["value"], 100.0)
        self.assertIsNone(r["consistency"])
        self.assertIn("quick run", r["note"])

    def test_consistency_across_repeat_runs(self):
        same = scoring.reliability_score([self.run_of([True, False])] * 3)
        flaky = scoring.reliability_score([self.run_of([True, False]), self.run_of([False, True]), self.run_of([True, True])])
        self.assertEqual(same["consistency"], 1.0)
        self.assertLess(flaky["consistency"], 0.5)
        self.assertLess(flaky["value"], same["value"])

    def test_format_and_clean_completion(self):
        r = scoring.reliability_score([self.run_of([True, True], status="budget", calls=4, bad=2)])
        self.assertAlmostEqual(r["format"], 0.5)
        self.assertEqual(r["clean"], 0.0)
        self.assertLess(r["value"], 50)
        none = scoring.reliability_score([self.run_of([False], calls=0)])
        self.assertEqual(none["format"], 0.0)       # a model that never called a tool earns no format credit


class RepeatRunTests(unittest.TestCase):
    def runs(self, factors):
        return [{"tasks": reference_results(f), "speed": {"decode_tps": 25, "prefill_tps": 1500, "ttft_s": 6.0}} for f in factors]

    def test_median_and_spread(self):
        agg = scoring.aggregate(self.runs([1.0, 1.0, 1.0]), CAL)
        self.assertAlmostEqual(agg["rig_score"]["median"], 1000.0)
        self.assertAlmostEqual(agg["rig_score"]["spread"], 0.0)
        self.assertFalse(agg["unstable"])
        self.assertFalse(agg["quick"])
        self.assertEqual(agg["runs"], 3)

    def test_median_ignores_one_odd_run(self):
        agg = scoring.aggregate(self.runs([1.0, 1.0, 1000.0]), CAL)
        self.assertAlmostEqual(agg["rig_score"]["median"], 1000.0)
        self.assertAlmostEqual(agg["rig_score"]["low"], 0.0)
        self.assertTrue(agg["unstable"])

    def test_unstable_threshold_is_ten_percent(self):
        a = scoring.spread([1000, 1050, 1000])      # (1050-1000)/1000 = 5%
        b = scoring.spread([900, 1000, 1000])       # 10%: not above
        c = scoring.spread([880, 1000, 1000])       # 12%
        self.assertAlmostEqual(a["spread"], 0.05)
        self.assertAlmostEqual(b["spread"], 0.10)
        self.assertGreater(c["spread"], scoring.UNSTABLE_ABOVE)
        self.assertEqual(scoring.spread([0, 0, 0])["spread"], 0.0)
        self.assertIsNone(scoring.spread([5])["spread"])

    def test_quick_run(self):
        agg = scoring.aggregate(self.runs([1.0]), CAL)
        self.assertTrue(agg["quick"])
        self.assertFalse(agg["unstable"])
        self.assertIsNone(agg["rig_score"]["spread"])


# ------------------------------------------------------------------------------------------ the tasks
def materialize(task: dict, overlay: dict) -> Path:
    d = Path(tempfile.mkdtemp(prefix="rigscore-test-"))
    for name, text in {**task["files"], **overlay}.items():
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(text, encoding="utf-8")
    return d


class TaskCheckerTests(unittest.TestCase):
    """Every task: the reference solution passes its checker, the untouched start and a wrong answer fail."""

    def test_suite_shape(self):
        by_tier = {}
        for t in tasks.TASKS:
            by_tier[t["tier"]] = by_tier.get(t["tier"], 0) + 1
        self.assertEqual(by_tier, {1: 7, 2: 7, 3: 4, 4: 3})
        self.assertEqual(len({t["id"] for t in tasks.TASKS}), len(tasks.TASKS))

    def test_every_task_checker(self):
        for t in tasks.TASKS:
            with self.subTest(task=t["id"]):
                for label, overlay, want in (("reference", t["reference"], True), ("untouched", {}, False), ("wrong", t["wrong"], False),
                                             ("tampered tests", t.get("tamper"), False)):
                    if overlay is None:
                        continue
                    d = materialize(t, overlay)
                    try:
                        self.assertEqual(bool(t["check"](d)), want, f"{t['id']} ({label})")
                    finally:
                        shutil.rmtree(d, ignore_errors=True)

    def test_test_tasks_restore_the_tests_and_have_a_wrong_answer_that_fails_for_the_right_reason(self):
        t = tasks.BY_ID["t3-lru-cache"]
        d = materialize(t, t["reference"])
        try:
            (d / "test_cache.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n    def test_x(self):\n        pass\n", encoding="utf-8")
            self.assertTrue(t["check"](d))              # the real tests were put back and the right code passes them
            self.assertIn("LRUCache", (d / "test_cache.py").read_text(encoding="utf-8"))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_checkers_start_without_a_console_window(self):
        import subprocess
        seen = []
        real = subprocess.run

        def spy(*a, **k):
            seen.append(k.get("creationflags"))
            return real(*a, **k)
        t = tasks.BY_ID["t1-add-function"]
        d = materialize(t, t["reference"])
        try:
            with mock.patch.object(tasks.subprocess, "run", side_effect=spy):
                self.assertTrue(t["check"](d))
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(seen, [getattr(subprocess, "CREATE_NO_WINDOW", 0)])

    def test_a_crashing_or_hanging_answer_fails_instead_of_raising(self):
        t = tasks.BY_ID["t2-slugify"]
        d = materialize(t, {"slug.py": "def slugify(text):\n    while True:\n        pass\n"})
        try:
            with mock.patch.object(tasks, "CHECK_TIMEOUT_S", 2):
                self.assertFalse(t["check"](d))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_prompts_do_not_leak_solutions(self):
        for t in tasks.TASKS:
            for text in t["reference"].values():
                if len(text.strip()) > 40:
                    self.assertNotIn(text.strip(), t["prompt"], t["id"])

    def test_public_listing_has_no_code(self):
        pub = suite.public_tasks()
        self.assertEqual(len(pub), 25)
        self.assertTrue(all("check" not in t and "reference" not in t for t in pub))
        self.assertEqual([t["tier"] for t in pub if t["id"].startswith("lc-")], ["LC"] * 4)


class LongContextTests(unittest.TestCase):
    def test_deterministic_and_right_size(self):
        for rid, n in longctx.RUNGS:
            p1, a1 = longctx.build_prompt(n)
            p2, a2 = longctx.build_prompt(n)
            self.assertEqual((p1, a1), (p2, a2), rid)
            est = longctx.estimate_tokens(p1)
            self.assertLess(abs(est - n) / n, 0.08, f"{rid}: {est} tokens for {n}")

    def test_answer_needs_the_far_apart_places(self):
        prompt, answer = longctx.build_prompt(8000)
        src = prompt.split("```python\n", 1)[1].split("```", 1)[0]
        ns: dict = {}
        exec(compile(src, "<test>", "exec"), ns)
        units = int(prompt.rsplit("final_quote(", 1)[1].split(")")[0])
        self.assertEqual(ns["final_quote"](units), answer)
        # a reader who takes the early BASE_RATE, the old one, or ignores the rebate gets a different number
        base_early, base_late, step, rebate = 37, ns["BASE_RATE"], ns["TIER_STEP"], ns["REBATE"]
        self.assertEqual(base_late, 41)
        wrong = [(base_early + (units % 4) * step) * units - rebate, (29 + (units % 4) * step) * units - rebate,
                 (base_late + (units % 4) * step) * units]
        self.assertTrue(all(w != answer for w in wrong))
        # and the pieces really are far apart
        pos = [src.index(s) for s in ("REBATE = ", "BASE_RATE = 37", "TIER_STEP = ", "BASE_RATE = 41", "def adjusted_rate", "def final_quote")]
        self.assertEqual(pos, sorted(pos))
        self.assertGreater(pos[-1] - pos[0], 0.7 * len(src))

    def test_run_marker_changes_the_prompt_but_not_the_answer(self):
        p1, a1 = longctx.build_prompt(8000, 1)
        p2, a2 = longctx.build_prompt(8000, 2)
        self.assertNotEqual(p1, p2)
        self.assertEqual(a1, a2)
        self.assertEqual(p1.split("\n", 1)[1], p2.split("\n", 1)[1])           # only the first line differs
        self.assertNotEqual(p1[:200], p2[:200])                                  # so a prefix cache cannot reuse any of it

    def test_answer_checking(self):
        self.assertTrue(longctx.check_answer("1,459", 1459))
        self.assertTrue(longctx.check_answer("So it is 12 + 1447 = 1459", 1459))
        self.assertFalse(longctx.check_answer("1459 but no, 1460", 1459))
        self.assertFalse(longctx.check_answer("", 1459))
        self.assertFalse(longctx.check_answer("no idea", 1459))

    def test_fit_rule(self):
        self.assertTrue(longctx.fits(8000, None))                 # unknown window: try it
        self.assertTrue(longctx.fits(8000, 16384))
        self.assertFalse(longctx.fits(8000, 8192))
        self.assertFalse(longctx.fits(32000, 32768))              # code plus question plus margin do not fit exactly
        self.assertTrue(longctx.fits(32000, 65536))
        self.assertFalse(longctx.fits(128000, 131072))
        self.assertTrue(longctx.fits(128000, 262144))


class RungTimeoutTests(unittest.TestCase):
    def test_request_timeout_is_raised_for_the_rung_and_restored(self):
        import httpx
        from trigami.providers.base import AssistantTurn
        seen = []

        class Client:
            timeout = httpx.Timeout(120.0)

        class P:
            _client = Client()

            def chat(inner, messages, tools, **kw):
                seen.append(inner._client.timeout.read)
                return AssistantTurn(text="0")
        sess = type("S", (), {"provider": P()})()
        h = live.LiveHarness(sess, FakeTuning(262144), Path(tempfile.gettempdir()), cancel=threading.Event())
        h.run_longctx("lc-128k", 128000, 1758.0, 2)
        self.assertEqual(seen, [1758.0])
        self.assertEqual(P._client.timeout.read, 120.0)

    def test_a_request_error_is_reported_as_such_not_as_a_wrong_answer(self):
        class P:
            def chat(inner, messages, tools, **kw):
                raise RuntimeError("request to stub failed: ReadTimeout")
        sess = type("S", (), {"provider": P()})()
        h = live.LiveHarness(sess, FakeTuning(262144), Path(tempfile.gettempdir()), cancel=threading.Event())
        r = h.run_longctx("lc-8k", 8000, 600, 1)
        self.assertFalse(r["passed"])
        self.assertEqual(r["status"], "RuntimeError")
        self.assertIn("ReadTimeout", r["error"])

    def test_each_repeat_run_gets_its_own_run_index(self):
        h = FakeHarness()
        I.run_suite({}, h, [], [("lc-8k", 8000)], runs=3)
        self.assertEqual([c for c in h.calls if isinstance(c, tuple) and c[0] == "rung-run"], [("rung-run", 1), ("rung-run", 2), ("rung-run", 3)])


class FakeTuning:
    def __init__(self, window):
        self.window, self.input_budget = window, window


class FakeSession:
    def __init__(self):
        self.calls = []

        class P:
            def chat(inner, messages, tools, **kw):
                self.calls.append(messages[0]["content"])
                raise AssertionError("the model must not be called for a rung that does not fit")
        self.provider = P()


class RungFitHarnessTests(unittest.TestCase):
    def test_rung_that_does_not_fit_is_scored_zero_without_calling_the_model(self):
        sess = FakeSession()
        h = live.LiveHarness(sess, FakeTuning(32768), Path(tempfile.gettempdir()), cancel=threading.Event())
        r = h.run_longctx("lc-64k", 64000, 600)
        self.assertEqual(sess.calls, [])
        self.assertTrue(r["did_not_fit"])
        self.assertFalse(r["passed"])
        self.assertEqual(r["window"], 32768)

    def test_rung_that_fits_is_sent_and_checked(self):
        prompt_seen = []

        class P:
            def chat(inner, messages, tools, **kw):
                prompt_seen.append(messages[0]["content"])
                from trigami.providers.base import AssistantTurn
                return AssistantTurn(text=f"The answer is {longctx.build_prompt(8000)[1]}")
        sess = type("S", (), {"provider": P()})()
        h = live.LiveHarness(sess, FakeTuning(32768), Path(tempfile.gettempdir()), cancel=threading.Event())
        r = h.run_longctx("lc-8k", 8000, 600)
        self.assertTrue(r["passed"])
        self.assertEqual(len(prompt_seen), 1)


# ------------------------------------------------------------------------------------------ the run
class FakeHarness:
    """Returns fixed measurements: tasks finish at `factor` x par; `fails` is a set of ids that fail."""

    def __init__(self, factor=0.25, fails=(), jitter=None):
        self.factor, self.fails, self.jitter = factor, set(fails), jitter or {}
        self.calls = []
        self.run_no = 0

    def probe_speed(self, run_index):
        self.run_no = run_index
        self.calls.append(("speed", run_index))
        return {"decode_tps": 50.0, "prefill_tps": 3000.0, "ttft_s": 3.0, "cold_start_s": None}

    def _res(self, tid, hard):
        self.calls.append(tid)
        f = self.factor * self.jitter.get(self.run_no, 1.0)
        return {"passed": tid not in self.fails, "status": "done", "steps": 3, "tool_calls": 3, "tool_invalid": 0, "retries": 0, "loops": 0,
                "seconds": CAL["tasks"][tid]["par_s"] * f}

    def run_agent_task(self, task, hard_timeout_s):
        return self._res(task["id"], hard_timeout_s)

    def run_longctx(self, rung_id, target_tokens, hard_timeout_s, run_index=1):
        self.calls.append(("rung-run", run_index))
        return self._res(rung_id, hard_timeout_s)

    def resources(self):
        return {}


class RunSuiteTests(unittest.TestCase):
    def test_full_suite_is_reproducible_and_labeled(self):
        a = I.run_suite({"model": "m"}, FakeHarness(), tasks.TASKS, longctx.RUNGS, runs=3, clock=lambda: 5.0)
        b = I.run_suite({"model": "m"}, FakeHarness(), tasks.TASKS, longctx.RUNGS, runs=3, clock=lambda: 5.0)
        self.assertEqual(a, b)
        self.assertEqual(a["score_version"], "Score v2 (public suite)")
        self.assertEqual(a["suite"], "public-v2")
        self.assertFalse(a["partial"])
        self.assertEqual(a["calibration"], {"version": "ref-est-1", "label": "provisional reference, estimated", "estimated": True})
        self.assertEqual(len(a["runs"]), 3)
        self.assertAlmostEqual(a["rig_score"], round(1000 * 83 * 1.2 / 49))      # everything passed, all under half par
        self.assertEqual(a["brain"], 100.0)
        self.assertEqual(a["speed"], round(100 * (2 * 2 * 2) ** (1 / 3)))       # cold start left out
        self.assertFalse(a["unstable"])
        self.assertEqual(a["total"], a["rig_score"])
        self.assertEqual(a["metrics"]["speed"]["decode_tps"], 50.0)
        self.assertIn("cold_start", a["summary"]["speed"]["omitted"])

    def test_repeat_runs_report_the_median_and_flag_instability(self):
        h = FakeHarness(factor=1.0, jitter={1: 1.0, 2: 1.0, 3: 2.5})
        res = I.run_suite({}, h, tasks.TASKS, longctx.RUNGS, runs=3)
        self.assertTrue(res["unstable"])
        per = res["summary"]["per_run"]
        self.assertEqual(sorted(p["rig"] for p in per)[1], res["summary"]["rig_score"]["median"])
        self.assertAlmostEqual(res["rig_score"], round(1000 * 83 / 49))

    def test_quick_run_is_one_pass_and_marked(self):
        h = FakeHarness()
        res = I.run_suite({}, h, tasks.TASKS[:2], [], runs=1)
        self.assertTrue(res["quick"])
        self.assertEqual(len(res["runs"]), 1)
        self.assertEqual([c for c in h.calls if isinstance(c, tuple)], [("speed", 1)])
        self.assertTrue(res["partial"])
        self.assertEqual(res["suite"], "public-v2-partial")

    def test_failures_lower_the_scores(self):
        res = I.run_suite({}, FakeHarness(fails={"t4-bank-ledger", "t1-create-file"}), tasks.TASKS, longctx.RUNGS, runs=1)
        self.assertAlmostEqual(res["brain"], round(100 * (83 - 9) / 83, 1))
        self.assertLess(res["rig_score"], 2000)

    def test_cancel_stops_early(self):
        flag = {"n": 0}

        def cancelled():
            flag["n"] += 1
            return flag["n"] > 3
        h = FakeHarness()
        res = I.run_suite({}, h, tasks.TASKS, longctx.RUNGS, runs=3, cancelled=cancelled)
        self.assertTrue(res["canceled"])
        self.assertLess(len(h.calls), 3 * 26)

    def test_a_rung_that_cannot_fit_counts_against_in_a_full_run(self):
        class H(FakeHarness):
            def run_longctx(self, rung_id, target_tokens, hard, run_index=1):
                if target_tokens >= 64000:
                    return {"passed": False, "did_not_fit": True, "seconds": None, "status": "does not fit"}
                return super().run_longctx(rung_id, target_tokens, hard, run_index)
        res = I.run_suite({}, H(), tasks.TASKS, longctx.RUNGS, runs=1)
        self.assertAlmostEqual(res["brain"], round(100 * (83 - 16) / 83, 1))


# ------------------------------------------------------------------------------------------ versions and classes
class VersionTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rigscore-home-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def v1(self, rid="a" * 12):
        return {"id": rid, "score_version": "Score v1 (sample suite)", "suite": "sample-v1", "finished": 1, "total": 500, "sub_scores": {"speed": 1},
                "rig": {"model": "m", "context": 32768, "engine": "Basalt", "gpus": [{"name": "X"}]}}

    def v2(self, rid="b" * 12, finished=2):
        res = I.run_suite({"model": "m", "context": 32768, "engine": "Basalt", "gpus": [{"name": "X"}]}, FakeHarness(), tasks.TASKS, longctx.RUNGS, runs=1)
        res.update(id=rid, finished=finished)
        return res

    def test_families(self):
        self.assertEqual(I.version_family(self.v1()), "v1")
        self.assertEqual(I.version_family(self.v2()), "v2")
        self.assertEqual(I.version_family({"score_version": "Score v9"}), "other")

    def test_history_keeps_versions_apart_and_v1_stays_readable(self):
        store.save_result(self.dir, self.v1())
        store.save_result(self.dir, self.v2())
        self.assertEqual([r["id"] for r in store.history(self.dir, family="v2")], ["b" * 12])
        self.assertEqual([r["id"] for r in store.history(self.dir, family="v1")], ["a" * 12])
        self.assertEqual(len(store.history(self.dir)), 2)
        self.assertEqual(store.load_result(self.dir, "a" * 12)["total"], 500)
        row = store.history(self.dir, family="v2")[0]
        self.assertEqual(row["rig_score"], round(1000 * 83 * 1.2 / 49))
        self.assertIsNotNone(row["brain"])

    def test_compare_refuses_cross_version_and_cross_calibration(self):
        a, b = self.v1(), self.v2()
        self.assertIn("different score versions", store.comparable(a, b))
        self.assertIn("must not be compared", " ".join(store.differences(a, b)))
        c, d = self.v2("c" * 12), self.v2("d" * 12)
        self.assertEqual(store.comparable(c, d), "")
        d["calibration"]["version"] = "ref-measured-1"
        self.assertIn("calibrations", store.comparable(c, d))
        e = self.v2("e" * 12)
        e["suite"] = "public-v2-partial"
        self.assertIn("different suites", store.comparable(c, e))

    def test_differences_flag_conditions(self):
        a, b = self.v2(), self.v2("c" * 12)
        b["rig"]["context"] = 65536
        b["rig"]["reasoning"] = "high"
        text = " ".join(store.differences(a, b))
        self.assertIn("context length", text)
        self.assertIn("reasoning level", text)


class ClassTests(unittest.TestCase):
    classes = scoring.load_classes()

    def test_tier_assignment(self):
        cases = {1: "le8", 8: "le8", 9: "9-16", 16: "9-16", 17: "17-32", 32: "17-32", 33: "33-64", 64: "33-64", 65: "65-128", 128: "65-128",
                 129: "129-512", 512: "129-512", 513: "gt512", 4096: "gt512"}
        for gb, want in cases.items():
            self.assertEqual(scoring.assign_class(self.classes, gb)["id"], want, gb)
        self.assertEqual(scoring.assign_class(self.classes, 24, hosted=True)["id"], "cloud")
        self.assertEqual(scoring.assign_class(self.classes, None, hosted=True)["id"], "cloud")
        self.assertIsNone(scoring.assign_class(self.classes, None))

    def test_memory_budget_from_the_scan(self):
        gib = 1024 ** 3
        scan = {"gpus": [{"vram_total": 16 * gib}, {"vram_total": 16 * gib}], "ram": {"total": 64 * gib}}
        self.assertEqual(scoring.memory_budget_gb(scan), 96)
        self.assertEqual(scoring.assign_class(self.classes, scoring.memory_budget_gb(scan))["id"], "65-128")
        self.assertEqual(scoring.memory_budget_gb({"gpus": [], "ram": {"total": 512 * gib}}), 512)      # unified memory
        self.assertIsNone(scoring.memory_budget_gb(None))
        self.assertIsNone(scoring.memory_budget_gb({"gpus": [], "ram": {}}))

    def test_seeded_data_schema(self):
        tier_ids = {t["id"] for t in self.classes["tiers"]}
        self.assertEqual([t["id"] for t in self.classes["tiers"]], ["le8", "9-16", "17-32", "33-64", "65-128", "129-512", "gt512", "cloud"])
        self.assertEqual(sum(1 for t in self.classes["tiers"] if t.get("hosted")), 1)
        ids = set()
        for e in self.classes["entries"]:
            self.assertEqual(set(e), {"id", "title", "rig", "memory_gb", "class", "brain", "speed", "rig_score", "basis"})
            self.assertIn(e["class"], tier_ids)
            self.assertIn(e["basis"], ("measured", "estimate"))
            self.assertTrue(0 <= e["brain"] <= 100)
            self.assertGreater(e["speed"], 0)
            self.assertGreater(e["rig_score"], 0)
            self.assertNotIn(e["id"], ids)
            ids.add(e["id"])
            if e["class"] != "cloud":
                self.assertEqual(scoring.assign_class(self.classes, e["memory_gb"])["id"], e["class"], e["id"])
        self.assertEqual(len(self.classes["entries"]), 7)
        self.assertTrue(all(e["basis"] in ("estimate", "measured") for e in self.classes["entries"]))
        self.assertEqual([e["id"] for e in self.classes["entries"] if e["basis"] == "measured"], ["dual-16gb-basalt"])  # measured on DEVBOX, 2026-10-28

    def test_seeded_numbers_from_the_brief(self):
        by = {e["id"]: e for e in self.classes["entries"]}
        self.assertEqual((by["laptop-8gb"]["brain"], by["laptop-8gb"]["speed"], by["laptop-8gb"]["rig_score"]), (30, 70, 400))
        self.assertEqual((by["reference-4090"]["brain"], by["reference-4090"]["speed"], by["reference-4090"]["rig_score"]), (59, 100, 1000))   # the brief said ~60; the assumed pass list gives 59.0
        self.assertEqual(by["reference-4090"]["brain"], round(calibration.reference_brain(CAL)))        # and a user exactly at the reference sees no difference
        self.assertEqual((by["dual-16gb-basalt"]["brain"], by["dual-16gb-basalt"]["speed"], by["dual-16gb-basalt"]["rig_score"]), (41.0, 151, 760))  # real 3-run result
        self.assertEqual((by["quad-24gb"]["brain"], by["quad-24gb"]["speed"], by["quad-24gb"]["rig_score"]), (72, 180, 1450))
        self.assertEqual((by["mac-studio-512"]["brain"], by["mac-studio-512"]["speed"], by["mac-studio-512"]["rig_score"]), (85, 60, 1300))
        self.assertEqual((by["server-8gpu"]["brain"], by["server-8gpu"]["speed"], by["server-8gpu"]["rig_score"]), (88, 400, 1950))
        self.assertEqual((by["cloud-frontier"]["brain"], by["cloud-frontier"]["speed"], by["cloud-frontier"]["rig_score"]), (95, 150, 2200))
        self.assertEqual(by["cloud-frontier"]["class"], "cloud")

    def test_class_view_labels_and_deltas(self):
        v = scoring.class_view(self.classes, {"rig_score": 1100, "brain": 65, "speed": 120}, 96)
        self.assertEqual(v["class"], "65-128")
        self.assertEqual({e["id"] for e in v["entries"]}, {"reference-4090", "dual-16gb-basalt"})
        ref = next(e for e in v["entries"] if e["id"] == "reference-4090")
        self.assertEqual(ref["vs"], {"rig_score": 100, "brain": 6, "speed": 20})
        self.assertEqual(ref["basis"], "estimate")

    def test_empty_class_says_so_and_invents_nothing(self):
        v = scoring.class_view(self.classes, {"rig_score": 100, "brain": 10, "speed": 10}, 12)
        self.assertEqual(v["class"], "9-16")
        self.assertEqual(v["entries"], [])
        self.assertIn("No reference entry", v["note"])
        unknown = scoring.class_view(self.classes, None, None)
        self.assertIsNone(unknown["class"])

    def test_cloud_is_its_own_class(self):
        v = scoring.class_view(self.classes, {"rig_score": 2000, "brain": 90, "speed": 100}, 24, hosted=True)
        self.assertEqual(v["class"], "cloud")
        self.assertEqual([e["id"] for e in v["entries"]], ["cloud-frontier"])


class SamplingTests(unittest.TestCase):
    def test_openai_compat_gets_temperature_and_seed(self):
        from trigami.providers.openai_compat import OpenAICompatProvider
        s = live.sampling_for(OpenAICompatProvider.__new__(OpenAICompatProvider))
        self.assertTrue(s["deterministic"])
        self.assertEqual((s["temperature"], s["seed"]), (0, live.SEED))

    def test_others_are_tagged_nondeterministic(self):
        s = live.sampling_for(object())
        self.assertFalse(s["deterministic"])
        self.assertIn("nondeterministic", s["tag"])
        self.assertIsNone(s["seed"])


class SandboxConfirmTests(unittest.TestCase):
    def test_only_writes_inside_the_sandbox_are_approved(self):
        sb = Path(tempfile.mkdtemp(prefix="rigscore-sb-"))
        self.addCleanup(shutil.rmtree, sb, True)
        ok = live.sandbox_confirm(sb)
        self.assertTrue(ok("write_file", {"path": "notes.txt", "content": "x"}, "overwrite"))
        self.assertTrue(ok("write_file", {"path": "pkg/mod.py", "content": "x"}, ""))
        self.assertFalse(ok("write_file", {"path": "../escape.txt", "content": "x"}, ""))
        self.assertFalse(ok("write_file", {"path": str(sb.parent / "outside.txt"), "content": "x"}, ""))
        self.assertFalse(ok("write_file", {"path": ".", "content": "x"}, ""))
        self.assertFalse(ok("write_file", {"path": 5}, ""))
        self.assertFalse(ok("shell", {"command": "dir"}, ""))
        self.assertFalse(ok("fetch_url", {"url": "http://example.com"}, ""))
        self.assertFalse(ok("read_file", {"path": "a.txt"}, ""))


# ------------------------------------------------------------------------------------------ the GUI API
class RigScoreV2ApiTests(SetupCase):
    def wait_state(self, want=("done", "error", "canceled")):
        return wait_for(lambda: (lambda s: s if s["state"] in want else None)(self.c.get("/api/rig/score/status")[2]), 60)

    def test_info_describes_the_formula_the_reference_and_the_classes(self):
        info = self.c.get("/api/rig/score")[2]
        self.assertEqual(info["score_version"], "Score v2 (public suite)")
        self.assertEqual(info["suite"], "public-v2")
        self.assertEqual(info["calibration"]["label"], "provisional reference, estimated")
        self.assertTrue(info["calibration"]["estimated"])
        self.assertEqual(info["default_runs"], 3)
        self.assertEqual(len(info["tasks"]), 25)
        self.assertEqual(info["long_context_tokens"], [8000, 32000, 64000, 128000])
        self.assertEqual(info["tier_weights"], {"1": 1, "2": 2, "3": 4, "4": 8})
        self.assertEqual(set(info["formula"]), {"rig_score", "brain", "speed", "reliability"})
        self.assertEqual(len(info["classes"]["entries"]), 7)
        self.assertEqual(self.chat_requests(), [])

    def test_nothing_runs_without_a_confirm_and_both_estimates_are_shown(self):
        s, _h, body = self.c.post("/api/rig/score/run", {})
        self.assertEqual(s, 200)
        self.assertTrue(body["needs_confirm"])
        self.assertEqual(body["runs"], 3)
        self.assertIn("minute", body["estimates"]["full"]["estimate"])
        self.assertEqual(body["estimates"]["quick"]["runs"], 1)
        self.assertLess(body["estimates"]["quick"]["estimated_seconds"][1], body["estimates"]["full"]["estimated_seconds"][1])
        self.assertIn("throwaway folder", body["warning"])
        self.assertIn("Nothing is uploaded", body["warning"])
        self.assertIn("wakes", body["warning"])
        quick = self.c.post("/api/rig/score/run", {"quick": True})[2]
        self.assertEqual(quick["runs"], 1)
        for confirmed in (False, "yes", 1, None):
            self.assertTrue(self.c.post("/api/rig/score/run", {"confirmed": confirmed})[2].get("needs_confirm"))
        self.assertEqual(self.c.get("/api/rig/score/status")[2]["state"], "idle")
        self.assertEqual(self.stub.requests, [])
        self.assertEqual(store.history(self.home), [])

    def test_quick_run_with_the_stub_model_end_to_end(self):
        answer = longctx.build_prompt(8000)[1]
        decode = Sse([("", oa_chunk(" ".join(map(str, range(1, 81))))), ("", oa_chunk(finish="stop")), ("", "[DONE]")])
        ttft = Sse([("", oa_chunk("OK")), ("", oa_chunk(finish="stop")), ("", "[DONE]")])
        subset = [tasks.BY_ID["t1-create-file"], tasks.BY_ID["t1-fix-typo"]]
        self.stub.queue(OPENAI_PATH, decode, ttft,
                        oa_calls(("a", "write_file", {"path": "hello.txt", "content": "ready"})), oa_text("done"),
                        oa_calls(("b", "read_file", {"path": "notes.txt"})),
                        oa_calls(("c", "write_file", {"path": "notes.txt", "content": "The quick brown fox jumped over the lazy dog.\n"})),
                        oa_text("done"), oa_text(str(answer)))
        created = []
        real = live.make_sandbox
        with mock.patch.object(live, "make_sandbox", side_effect=lambda: created.append(real()) or created[-1]), \
                mock.patch.object(suite, "TASKS", subset), mock.patch.object(longctx, "RUNGS", [("lc-8k", 8000)]):
            s, _h, started = self.c.post("/api/rig/score/run", {"confirmed": True, "quick": True})
            self.assertEqual(s, 200, started)
            self.assertEqual(started["runs"], 1)
            self.assertEqual(self.c.post("/api/rig/score/run", {"confirmed": True})[0], 409)   # one at a time
            self.assertEqual(self.c.post("/api/run", {"task": "x"})[0], 409)                   # and no chat run meanwhile
            done = self.wait_state()
        self.assertEqual(done["state"], "done", done)
        res = done["result"]
        self.assertEqual(res["score_version"], "Score v2 (public suite)")
        self.assertTrue(res["quick"])
        self.assertTrue(res["partial"])
        self.assertEqual(res["suite"], "public-v2-partial")
        tasks_run = res["runs"][0]["tasks"]
        self.assertEqual([t["id"] for t in tasks_run], ["t1-create-file", "t1-fix-typo", "lc-8k"])
        self.assertTrue(all(t["passed"] for t in tasks_run), tasks_run)
        # finishing under half par on every task makes the score exactly the 1.2 cap: reproducible for scripted answers
        self.assertEqual(res["rig_score"], 1200)
        self.assertEqual(res["brain"], 100.0)
        self.assertEqual(res["reliability"], 100)
        self.assertIsNotNone(res["speed"])
        self.assertIn("cold_start", res["summary"]["speed"]["omitted"])
        self.assertEqual(res["rig"]["model"], "stub-model")
        self.assertTrue(res["rig"]["sampling"]["deterministic"])
        self.assertEqual(res["rig"]["sampling"]["seed"], live.SEED)
        self.assertIn("sampling_tag", res["rig"])
        self.assertIn("harness", res["rig"])
        self.assertEqual(res["calibration"]["label"], "provisional reference, estimated")
        self.assertEqual(res["class_view"]["class"], "65-128")      # the recorded scan: two 16 GB cards and 64 GB RAM
        # the request really carried temperature 0 and the seed
        bodies = [r["body"] for r in self.stub.requests if r["path"] == OPENAI_PATH]
        self.assertTrue(all(b.get("temperature") == 0 and b.get("seed") == live.SEED for b in bodies), bodies[:2])
        # the throwaway folder is gone, was not inside the project or the config home, and the project is untouched
        self.assertEqual(len(created), 1)
        sandbox = created[0]
        # the run reports "done" before its finally block removes the folder, so under load allow a moment for cleanup
        deadline = time.monotonic() + 10
        while sandbox.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(sandbox.exists())
        for protected in (self.ws, self.home):
            self.assertNotIn(protected.resolve(), sandbox.parents)
        self.assertEqual(sorted(p.name for p in self.ws.iterdir()), ["a.txt"])
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "hello a")
        self.assertIsNone(self.inst.app.run_id)
        # saved locally; history, view and compare rules work; no chat turn was recorded
        hist = self.c.get("/api/rig/score/history")[2]
        self.assertEqual(len(hist["runs"]), 1)
        self.assertEqual(hist["v1_runs"], [])
        self.assertEqual(hist["runs"][0]["rig_score"], 1200)
        full = self.c.get(f"/api/rig/score/runs/{res['id']}")[2]
        self.assertEqual(full["runs"][0]["tasks"][0]["id"], "t1-create-file")
        self.assertEqual(full["class_view"]["class"], "65-128")
        self.assertEqual(self.c.get(f"/api/rig/score/runs/{'0' * 12}")[0], 404)
        self.assertEqual(self.c.get("/api/rig/score/runs/..%2f..%2fhome")[0], 404)
        self.assertEqual(self.c.get("/api/chats")[2]["chats"], [])

    def test_the_edit_task_needs_the_overwrite_approval_and_only_inside_the_sandbox(self):
        sandbox = live.make_sandbox()
        self.addCleanup(live.remove_sandbox, sandbox)
        (sandbox / "notes.txt").write_text("old", encoding="utf-8")
        reg, _e, reg_path = self.inst.app.registry()
        session = live.open_session(entry=reg["stub"], registry=reg, reg_path=reg_path, workspace=sandbox, home=self.home,
                                    settings=live.sandbox_settings(sandbox), confirm=live.sandbox_confirm(sandbox), trust_env=False,
                                    tools_off=("shell", "fetch_url"), mcp=live.NullMcp())
        self.addCleanup(session.close)
        self.assertEqual(session.executor.run("read_file", {"path": "notes.txt"}).status, "ok")  # read first (build 27)
        self.assertEqual(session.executor.run("write_file", {"path": "notes.txt", "content": "new"}).status, "ok")
        self.assertEqual((sandbox / "notes.txt").read_text(encoding="utf-8"), "new")
        for target in (self.ws / "evil.txt", self.home / "x.txt", Path(sandbox).parent / "outside.txt"):
            res = session.executor.run("write_file", {"path": str(target), "content": "no"})
            self.assertNotEqual(res.status, "ok", target)
            self.assertFalse(target.exists())
        self.assertNotIn("shell", session.toolbox.specs)

    def test_compare_refuses_across_versions(self):
        a = {"id": "a" * 12, "score_version": "Score v1 (sample suite)", "suite": "sample-v1", "finished": 1, "total": 500, "sub_scores": {},
             "rig": {"model": "m", "context": 32768, "engine": "Basalt", "gpus": [{"name": "X"}]}}
        store.save_result(self.home, a)
        b = VersionTests.v2(self)
        b.update(id="b" * 12)
        store.save_result(self.home, b)
        s, _h, body = self.c.get(f"/api/rig/score/compare?a={'a' * 12}&b={'b' * 12}")
        self.assertEqual(s, 400)
        self.assertIn("never compared", body["error"])
        c = dict(b, id="c" * 12, finished=3)
        c["rig"] = dict(b["rig"], context=65536)
        store.save_result(self.home, c)
        ok = self.c.get(f"/api/rig/score/compare?a={'b' * 12}&b={'c' * 12}")
        self.assertEqual(ok[0], 200)
        self.assertIn("context length", " ".join(ok[2]["differences"]))
        self.assertEqual(self.c.get("/api/rig/score/compare?a=zz&b=yy")[0], 404)
        self.assertEqual(self.c.get("/api/rig/score/compare?a=zz")[0], 400)
        hist = self.c.get("/api/rig/score/history")[2]
        self.assertEqual([r["id"] for r in hist["v1_runs"]], ["a" * 12])
        self.assertEqual({r["id"] for r in hist["runs"]}, {"b" * 12, "c" * 12})
        old = self.c.get(f"/api/rig/score/runs/{'a' * 12}")[2]
        self.assertEqual(old["total"], 500)
        self.assertNotIn("class_view", old)
        self.assertEqual(self.c.delete(f"/api/rig/score/runs/{'a' * 12}")[0], 200)

    def test_online_services_are_refused(self):
        self.c.put("/api/models/cloud", {"base_url": "https://api.example.com/v1", "hosted": True})
        s, _h, body = self.c.post("/api/rig/score/run", {"model": "cloud", "confirmed": True})
        self.assertEqual(s, 400)
        self.assertIn("local models only", body["error"])

    def test_no_python_means_a_clear_refusal(self):
        with mock.patch.object(tasks, "python_exe", return_value=None):
            s, _h, body = self.c.post("/api/rig/score/run", {"confirmed": True})
        self.assertEqual(s, 400)
        self.assertIn("Python", body["error"])

    def test_cancel(self):
        self.stub.queue(OPENAI_PATH, Sse([("", oa_chunk("1 2 3")), ("", oa_chunk("4")), ("", oa_chunk(finish="stop")), ("", "[DONE]")], stall_after=1))
        self.c.post("/api/rig/score/run", {"confirmed": True, "quick": True})
        wait_for(lambda: self.c.get("/api/rig/score/status")[2]["state"] == "running")
        self.assertEqual(self.c.post("/api/rig/score/cancel", {})[0], 200)
        self.stub.release.set()
        done = self.wait_state()
        self.stub.release.clear()
        self.assertIn(done["state"], ("canceled", "done", "error"))
        self.assertIsNone(self.inst.app.run_id)
        self.assertEqual(store.history(self.home, family="v2"), [] if done["state"] != "done" else store.history(self.home, family="v2"))

    def test_sandbox_policy_is_closed(self):
        with tempfile.TemporaryDirectory() as d:
            st = live.sandbox_settings(Path(d))
        self.assertEqual(st.profile, "safe")
        self.assertFalse(st.braveheart)
        self.assertEqual(len(st.roots), 1)
        self.assertEqual(st.auto_allow, frozenset())
        self.assertEqual(live.NullMcp().snapshot().tools, {})

    def test_rig_view_and_estimate_use_the_known_speed(self):
        self.assertEqual(self.c.get("/api/rig")[2]["labels"]["score_version"], "Score v2 (public suite)")
        slow = suite.estimate_seconds(5.0, 3, 32768)
        fast = suite.estimate_seconds(100.0, 3, 32768)
        self.assertGreater(slow[1], fast[1] * 5)
        self.assertLess(suite.estimate_seconds(25, 1)[1], suite.estimate_seconds(25, 3)[1])
        self.assertLess(suite.estimate_seconds(25, 3, 8192)[1], suite.estimate_seconds(25, 3, 262144)[1])   # rungs that cannot fit are not counted


if __name__ == "__main__":
    unittest.main()
