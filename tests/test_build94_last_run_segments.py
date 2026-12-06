"""Build 94: last_run covers every segment of a run an automatic resume continued."""
import threading
import types

from trigami.speed import merge_timing
from trigami.ui.state import GuiApp


def _timing(model=10.0, prefill=4.0, decode=4.0, wait=1.0, tail=0.5, calls=3, pt=100, cached=50, hit=0.5, steps=3):
    return {"wall_secs": 20.0, "model_secs": model, "prefill_secs": prefill, "decode_secs": decode, "first_wait_secs": wait,
            "tail_secs": tail, "timed_calls": calls, "tool_secs": 5.0, "check_secs": 1.0, "prep_secs": 0.5, "wrap_secs": 0.5,
            "other_secs": 3.0, "waits": {"loading": 2.0}, "model_calls": calls, "main_calls": calls, "side_calls": 0, "side_secs": 0.0,
            "prompt_tokens": pt, "evaluated_tokens": 60, "cached_tokens": cached, "completion_tokens": 30, "rounds": {"a": 1},
            "model_other_secs": 2.0, "model_other_explained_secs": 1.5, "cache_hit_rate": 0.5, "main_cache_hit_rate": hit,
            "steps": [{"n": i} for i in range(steps)]}


def _app():
    app = object.__new__(GuiApp)
    app.lock = threading.RLock()
    app.chats = types.SimpleNamespace(finish=lambda s: False)
    app.bus = types.SimpleNamespace(publish=lambda *a, **k: None)
    app.run_id = "r"
    return app


def _sum(steps, **kw):
    return {"run": "r", "status": "done", "steps": steps, "timing": _timing(**kw)}


def test_two_segments_sum():
    app = _app()
    app.end_run(_sum(469), pending_resume=True, run_id="r")
    app.run_id = "r"
    app.end_run(_sum(68), pending_resume=False, run_id="r")
    lr = app.last_run
    assert lr["segments"] == 2 and lr["steps"] == 537
    t = lr["timing"]
    assert t["wall_secs"] == 40.0 and t["model_calls"] == 6 and t["tool_secs"] == 10.0
    assert t["waits"] == {"loading": 4.0} and t["rounds"] == {"a": 2}
    assert len(t["steps"]) == 6


def test_derived_keys_recomputed():
    a, b = _timing(model=10, prefill=4, decode=4, wait=1, tail=0.5), _timing(model=20, prefill=6, decode=6, wait=5, tail=5, pt=300, cached=0, hit=0.0)
    m = merge_timing(a, b)
    assert m["model_other_secs"] == 10.0  # 30 - 10 - 10, not 2 + 8
    assert m["model_other_explained_secs"] == 10.0  # min(1 + 5 + 0.5 + 5, 10)
    assert m["cache_hit_rate"] == round(50 / 400, 3)
    assert m["main_cache_hit_rate"] == 0.25  # weighted by main calls


def test_new_user_turn_does_not_merge():
    app = _app()
    app.end_run(_sum(10), pending_resume=True, run_id="r")
    app._seg_carry = None  # what Runner.note_user_start does
    app.run_id = "r"
    app.end_run(_sum(5), pending_resume=False, run_id="r")
    assert app.last_run["steps"] == 5 and "segments" not in app.last_run


def test_single_segment_unchanged():
    app = _app()
    s = _sum(7)
    app.end_run(s, pending_resume=False, run_id="r")
    assert app.last_run is s and "segments" not in s
    app.run_id = "r"
    s2 = _sum(9)
    app.end_run(s2, pending_resume=False, run_id="r")
    assert app.last_run is s2


def test_three_segments():
    app = _app()
    for i, pend in enumerate((True, True, False)):
        app.run_id = "r"
        app.end_run(_sum(10), pending_resume=pend, run_id="r")
    assert app.last_run["segments"] == 3 and app.last_run["steps"] == 30
