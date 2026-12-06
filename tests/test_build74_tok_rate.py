"""Build 74: the tokens-per-second figure is guarded against absurd server timings (no network)."""

import logging
from types import SimpleNamespace

from trigami import tokrate
from trigami.agent import Agent


def test_sane_figure_passes_through_exact():
    out = tokrate.rates({"completion_tokens": 300, "decode_ms": 2000.0, "prompt_tokens": 500, "prefill_ms": 1000.0},
                        decode_wall=2.1, prefill_wall=1.2)
    assert out == {"decode_tok_s": 150.0, "prefill_tok_s": 500.0}


def test_absurd_decode_falls_back_to_wall_rate_as_about(caplog):
    # 400 tokens "in 0.1 s" is 4000 tok/s; the wall clock says 3 s (about 133 tok/s)
    with caplog.at_level(logging.DEBUG, logger="trigami.tokrate"):
        out = tokrate.rates({"completion_tokens": 400, "decode_ms": 100.0}, decode_wall=3.0)
    assert out["decode_tok_s"] == 133.3
    assert out["decode_tok_s_approx"] is True
    assert out["decode_tok_s_server"] == 4000.0
    assert sum("rate guard fired" in r.getMessage() for r in caplog.records) == 1


def test_tiny_decode_ms_with_many_tokens_is_not_exact_even_without_wall():
    out = tokrate.rates({"completion_tokens": 50, "decode_ms": 10.0})
    assert out["decode_tok_s_approx"] is True and out["decode_tok_s_server"] == 5000.0
    assert "decode_tok_s" not in out  # nothing trustworthy to show: the page falls back to its own estimate


def test_tiny_decode_with_a_handful_of_tokens_is_fine():
    out = tokrate.rates({"completion_tokens": 5, "decode_ms": 30.0}, decode_wall=0.04)
    assert out == {"decode_tok_s": 166.7}


def test_zero_and_none_never_divide():
    for t in ({"completion_tokens": 10, "decode_ms": 0}, {"completion_tokens": 10, "decode_ms": None},
              {"completion_tokens": 0, "decode_ms": 100.0}, {"completion_tokens": None, "decode_ms": None},
              {"prompt_tokens": 9, "prefill_ms": 0.0}, {}, None):
        assert tokrate.rates(t, decode_wall=0, prefill_wall=None) == {}
    out = tokrate.rates({"completion_tokens": 400, "decode_ms": 10.0}, decode_wall=0.0)
    assert out["decode_tok_s_approx"] is True and "decode_tok_s" not in out


def test_non_streamed_call_uses_whole_call_less_prefill_and_load():
    t = {"completion_tokens": 200, "decode_ms": 20.0, "prefill_ms": 1000.0, "load_ms": 500.0}
    wall = tokrate.decode_window(4.0, None, t)
    assert wall == 2.5
    out = tokrate.rates(t, wall)
    assert out["decode_tok_s"] == 80.0 and out["decode_tok_s_approx"] is True


def test_decode_window_prefers_first_token_and_handles_missing():
    assert tokrate.decode_window(5.0, 1.0, None) == 4.0
    assert tokrate.decode_window(None, 1.0, {}) is None
    assert tokrate.decode_window(2.0, None, {"prefill_ms": 9000.0}) is None  # server claims more prefill than the call took


def test_cached_prompt_prefill_is_guarded_too():
    out = tokrate.rates({"prompt_tokens": 46838, "prefill_ms": 1.0}, prefill_wall=0.5)
    assert out["prefill_tok_s_approx"] is True
    assert out["prefill_tok_s"] == 93676.0 and out["prefill_tok_s_server"] == 46838000.0


def _event(timings, call_secs, first):
    seen = []
    fake = SimpleNamespace(_emit=lambda kind, data: seen.append((kind, data)))
    Agent._timing_event(fake, SimpleNamespace(timings=timings), 3, call_secs, first)
    return seen[0][1] if seen else None


def test_agent_event_keeps_raw_keys_and_adds_approx():
    d = _event({"completion_tokens": 300, "decode_ms": 70.0, "prompt_tokens": 800, "prefill_ms": 2000.0}, 4.0, 1.5)
    assert d["decode_ms"] == 70.0 and d["completion_tokens"] == 300 and d["step"] == 3
    assert d["decode_tok_s"] == 120.0 and d["decode_tok_s_approx"] is True and d["decode_tok_s_server"] == 4285.7
    assert d["prefill_tok_s"] == 400.0 and "prefill_tok_s_approx" not in d


def test_agent_event_without_timings_or_clock():
    assert _event(None, 1.0, None) is None
    d = _event({"completion_tokens": 300, "decode_ms": 2000.0}, None, None)
    assert d["decode_tok_s"] == 150.0
