"""Token caps for Wisdom and Memory, scaled to the configured model's context window (the owner's binding item 10: any engine, any model).

The fixed numbers in wisdom.py (RUN_TOKENS 1500, MOMENT_TOKENS 300, a question note of 500, a pin budget of 400, 5 top lessons)
were chosen for a 64k window. `caps_for(context_tokens)` returns the numbers for the window in use:

  * unknown window (None, 0, negative, not a number): the 64k numbers, as before;
  * 8,192 tokens or less ("tiny"): pinned entries only. No top block, no per-command lookup, no question note; the
    whole lesson budget is the pin budget, scaled down with a floor of 50 tokens;
  * above 8k: linear in the window, scale = window / 65,536, never below 0.25 and never above 2.0
    (16k = 0.25, 32k = 0.5, 64k = 1.0, 128k and more = 2.0).

Nothing here knows an engine or a model name; the window comes from the registry entry or the probe (abilities / tuning).
"""

from __future__ import annotations

BASE_WINDOW = 65_536  # the window the fixed numbers were chosen for
TINY_WINDOW = 8_192  # at or below this: pinned entries only
MIN_SCALE, MAX_SCALE = 0.25, 2.0
MIN_PIN_TOKENS = 50

BASE = {"run_tokens": 1500, "moment_tokens": 300, "answer_tokens": 500, "pin_tokens": 400, "top_lessons": 5, "moment_lessons": 5,
        "answer_lessons": 3}


def caps_for(context_tokens: object = None) -> dict:
    """The Wisdom (and Memory pin) caps for a context window in tokens. Keys: scale, tiny (pinned only), run_tokens (all lessons
    shown in one run, the constant block included), moment_tokens and moment_lessons (one per-command or ladder lookup),
    answer_tokens and answer_lessons (the question note), pin_tokens (shared by pinned lessons and pinned facts), top_lessons
    (the constant block)."""
    try:
        ctx = int(context_tokens)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        ctx = 0
    if isinstance(context_tokens, bool) or ctx <= 0:
        return {**BASE, "scale": 1.0, "tiny": False, "window": 0, "skill_hints": 3, "skill_hint_tokens": 120, "skill_view_chars": 12000}
    if ctx <= TINY_WINDOW:
        pins = max(MIN_PIN_TOKENS, round(BASE["pin_tokens"] * ctx / BASE_WINDOW))
        return {"scale": round(ctx / BASE_WINDOW, 4), "tiny": True, "window": ctx, "run_tokens": pins, "pin_tokens": pins, "moment_tokens": 0,
                "moment_lessons": 0, "answer_tokens": 0, "answer_lessons": 0, "top_lessons": 0,
                "skill_hints": 0, "skill_hint_tokens": 0, "skill_view_chars": 0}
    f = min(MAX_SCALE, max(MIN_SCALE, ctx / BASE_WINDOW))
    return {"scale": f, "tiny": False, "window": ctx,
            "run_tokens": round(BASE["run_tokens"] * f), "moment_tokens": round(BASE["moment_tokens"] * f),
            "answer_tokens": round(BASE["answer_tokens"] * f), "pin_tokens": round(BASE["pin_tokens"] * f),
            "top_lessons": max(1, round(BASE["top_lessons"] * f)), "moment_lessons": max(1, round(BASE["moment_lessons"] * f)),
            "answer_lessons": max(1, round(BASE["answer_lessons"] * f)),
            "skill_hints": min(3, max(1, round(3 * f))), "skill_hint_tokens": round(120 * f),
            "skill_view_chars": max(3000, round(12000 * f))}
