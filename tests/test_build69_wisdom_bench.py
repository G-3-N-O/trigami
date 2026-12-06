"""Build 69 (A4), item 90, speed: a lookup at a failed step costs almost nothing and uses no model.

Budget (owner): under 50 ms per lookup with 2,000 lessons and under 200 ms with 50,000 (wisdom_tuning.LOOKUP_BUDGET_MS), warm, no model call,
no database write. Synthetic data (tests/wisdom_synth.py: realistic programs and error words, every lesson distinct, hundreds sharing a
program and an error, which is the worst case for an index). Timings are the best of three rounds of 40 lookups (a measurement may be running
on the same machine); the numbers are printed so the QA doc can quote them. Run with -s."""
import statistics
import time

import pytest

from tests import wisdom_synth as S
from tests._ci import SLOWDOWN
from trigami import wisdom_tuning as T
from trigami.wisdom import Wisdom, WisdomRun


@pytest.fixture(scope="module")
def banks(tmp_path_factory):
    out = {}
    for n in (2000, 50000):
        home = tmp_path_factory.mktemp(f"bank{n}")
        w = Wisdom(home, clock=lambda: S.NOW)
        S.seed(w, n)
        run = WisdomRun(w, "p", set(), clock=lambda: S.NOW)
        run.run_id = "bench"
        run.defer_writes = True  # what a real run does
        run.active  # reads the on/off switch once, as the start of a run does
        t0 = time.perf_counter()
        run._cands()
        cold = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        run._matcher_for()
        build = (time.perf_counter() - t0) * 1000
        out[n] = (w, run, cold, build)
    return out


def failure_lookup(run, i):
    run.shown.clear()
    run.tokens = 0
    prog, err = S.PROGRAMS[i % len(S.PROGRAMS)], S.ERRORS[(i * 7) % len(S.ERRORS)]
    return run.lookup(tool="shell", command=f"{prog} install thing{i}", error=f"error: {err} at step {i}\nexit code 1", how="retry")


def command_lookup(run, i):
    run.shown.clear()
    run.tokens = 0
    return run.lookup(tool="shell", command=f"{S.PROGRAMS[i % len(S.PROGRAMS)]} install {S.DETAIL[i % len(S.DETAIL)]} batch {i}", how="command")


def best_of_three(fn) -> tuple[float, float]:
    """Median and p95 over 40 calls, each call timed as the fastest of three tries (build 72). Under a parallel suite a single
    scheduler stall inside a pass lifted the p95 past the budget; the fastest try measures the lookup's own cost, the budget is unchanged."""
    times = []
    for i in range(40):
        tries = []
        for _ in range(3):
            t0 = time.perf_counter()
            fn(i)
            tries.append((time.perf_counter() - t0) * 1000)
        times.append(min(tries))
    return statistics.median(times), sorted(times)[int(len(times) * 0.95) - 1]


@pytest.mark.parametrize("n", [2000, 50000])
def test_a_lookup_at_a_failure_is_fast(banks, n):
    w, run, cold, build = banks[n]
    failure_lookup(run, 0)  # warm
    med, p95 = best_of_three(lambda i: failure_lookup(run, i))
    cmed, cp95 = best_of_three(lambda i: command_lookup(run, i))
    print(f"\n{n:,} lessons: lookup at a failure median {med:.1f} ms, p95 {p95:.1f} ms; before a command median {cmed:.1f} ms, p95 {cp95:.1f} ms "
          f"(one-time per run: read and check {cold:.0f} ms, build the index {build:.0f} ms; budget {T.LOOKUP_BUDGET_MS[n] * SLOWDOWN:.0f} ms)")
    assert p95 < T.LOOKUP_BUDGET_MS[n] * SLOWDOWN
    assert cp95 < T.LOOKUP_BUDGET_MS[n] * SLOWDOWN


@pytest.mark.parametrize("n", [2000, 50000])
def test_the_start_of_task_search_is_fast_and_a_trivial_task_costs_nothing(banks, n):
    w, run, _cold, _b = banks[n]
    run2 = WisdomRun(w, "p", set(), clock=lambda: S.NOW)
    run2.defer_writes = True
    run2.active
    questions = [f"my {S.DETAIL[i % 26]} {S.PROGRAMS[i % 40]} batch keeps failing with {S.ERRORS[i % 30]}, what should I do about it" for i in range(40)]
    run2.question_note(questions[0])
    med, p95 = best_of_three(lambda i: (setattr(run2, "shown", set()), setattr(run2, "tokens", 0), run2.question_note(questions[i]))[2])
    t0 = time.perf_counter()
    note = run2.question_note("Reply with exactly: onoff-ok")
    trivial = (time.perf_counter() - t0) * 1000
    print(f"\n{n:,} lessons: start-of-task search median {med:.1f} ms, p95 {p95:.1f} ms; \"Reply with exactly: onoff-ok\": {note!r} in {trivial:.1f} ms")
    assert note == ""
    assert p95 < T.LOOKUP_BUDGET_MS[n] * SLOWDOWN


@pytest.mark.parametrize("n", [2000, 50000])
def test_a_lookup_writes_nothing_and_asks_no_model(banks, n):
    w, run, _c, _b = banks[n]
    before = w.stamp()
    with w._conn() as c:
        shown0 = c.execute("SELECT COALESCE(SUM(shown),0) FROM lessons").fetchone()[0]
        logged0 = c.execute("SELECT COUNT(*) FROM shown_log").fetchone()[0]
    for i in range(20):
        failure_lookup(run, i)
        command_lookup(run, i)
    with w._conn() as c2:
        assert c2.execute("SELECT COALESCE(SUM(shown),0) FROM lessons").fetchone()[0] == shown0
        assert c2.execute("SELECT COUNT(*) FROM shown_log").fetchone()[0] == logged0
    assert w.stamp() == before
    assert len(run._p_shown) > 0 and len(run._records) > 0  # it all waits in memory for the end of the run
