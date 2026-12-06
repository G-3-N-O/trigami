"""Build 74: tokens-per-second figures that do not lie.

The model server's own timings (`predicted_ms`, `prompt_ms`) are sometimes far too small for the work done (the owner
saw "Last reply 4145 tok/s" while the server's own log said 93 to 165). Trigami times each call itself, so a
server figure that the wall clock contradicts is shown as "about N tok/s" from our own measurement, and the raw
server numbers stay in the event for diagnosis. Pure functions, no I/O beyond one debug log line, never raises,
never divides by zero or None."""

from __future__ import annotations

import logging

_log = logging.getLogger("trigami.tokrate")

MAX_SERVER_OVER_WALL = 1.5   # a server rate above this multiple of the wall-based rate is not believed
MIN_REAL_MS = 50.0           # a stretch this short cannot have produced more than a handful of tokens
MIN_TOKENS_FOR_MS_RULE = 8   # "more than a handful"
MIN_WALL_SECS = 0.05         # a wall window shorter than this is too noisy to divide by
MIN_MEASURE_SECS = 1.0       # build 85 (item 238): our own decode figure is shown only for a window this long...
MIN_MEASURE_TOKENS = 32      # ...and a reply this big; shorter ones are too noisy to give a number
MAX_DECODE_TOK_S = 1500.0    # a local model writing faster than this is not believed (a server figure above it is "contradicted")


def _pos(value: object) -> float | None:
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return v if v == v and v > 0 and v != float("inf") else None


def _one(tokens: object, server_ms: object, wall_secs: object, key: str) -> dict:
    """The fields for one rate (key "decode" or "prefill"). Empty when the server reported no usable figure."""
    n = _pos(tokens)
    ms = _pos(server_ms)
    if n is None:
        return {}
    wall = _pos(wall_secs)
    wall = wall if wall is not None and wall >= MIN_WALL_SECS else None
    wall_rate = n / wall if wall is not None else None
    if ms is None:
        return {}  # nothing reported (or zero): no figure, as before
    server_rate = n / (ms / 1000.0)
    short = ms < MIN_REAL_MS and n > MIN_TOKENS_FOR_MS_RULE
    decode = key == "decode"
    contradicted = (wall_rate is not None and server_rate > MAX_SERVER_OVER_WALL * wall_rate) or (decode and server_rate > MAX_DECODE_TOK_S)
    if not (short or contradicted):
        return {f"{key}_tok_s": round(server_rate, 1)}
    _log.debug("%s rate guard fired: server says %d tokens in %.1f ms (%.0f tok/s), wall %s", key, int(n), ms, server_rate,
               "unknown" if wall is None else f"{wall:.2f}s ({wall_rate:.0f} tok/s)")
    out: dict = {f"{key}_tok_s_server": round(server_rate, 1), f"{key}_tok_s_approx": True}
    # Build 85: our own decode figure needs a window long enough to measure and a believable rate; otherwise no number is shown.
    measurable = not decode or (wall is not None and wall >= MIN_MEASURE_SECS and n >= MIN_MEASURE_TOKENS
                                and wall_rate is not None and wall_rate <= MAX_DECODE_TOK_S)
    if wall_rate is not None and measurable:
        out[f"{key}_tok_s"] = round(wall_rate, 1)
    return out


def rates(timings: dict | None, decode_wall: object = None, prefill_wall: object = None) -> dict:
    """Event fields (decode_tok_s, prefill_tok_s plus *_approx / *_server when the guard fired) from a call's
    normalized server timings and our own measured seconds: `decode_wall` from the first streamed token (or, with
    none seen, the whole call less the server's prefill and load time) to the end of the call, `prefill_wall` from
    the start of the call to the first token (None when not known)."""
    if not isinstance(timings, dict):
        return {}
    out = _one(timings.get("completion_tokens"), timings.get("decode_ms"), decode_wall, "decode")
    out.update(_one(timings.get("prompt_tokens"), timings.get("prefill_ms"), prefill_wall, "prefill"))
    return out


def measured_window(timings: dict | None, call_secs: float | None = None) -> float | None:
    """Build 85 (item 238): seconds the model spent producing tokens, thinking included, from the call's own stamps:
    from the first chunk of any kind (`ttft_ms`), but not before the server finished reading the prompt, to the last
    token (`last_token_ms`, else the end of the stream). The first piece the page SEES can be the short visible tail
    of a long silent reasoning, so it is never used as the start. None when the call has no stamps."""
    t = timings if isinstance(timings, dict) else {}
    ttft = _pos(t.get("ttft_ms"))
    if ttft is None:
        return None
    end = _pos(t.get("last_token_ms")) or _pos(t.get("end_ms"))
    if end is None and _pos(call_secs) is not None:
        end = float(call_secs) * 1000.0
    if end is None:
        return None
    start = max(ttft, (_pos(t.get("prefill_ms")) or 0.0) + (_pos(t.get("load_ms")) or 0.0))
    return (end - start) / 1000.0 if end > start else None


def decode_window(call_secs: float | None, first_token_secs: float | None, timings: dict | None) -> float | None:
    """Seconds the call spent producing its reply. From the first streamed token to the end when one was seen,
    else the whole call less the server's own prefill and load time (a streamed tool-call-only reply and a
    non-streamed call have no first-token time). None when the call was not timed."""
    call = _pos(call_secs)
    if call is None:
        return None
    measured = measured_window(timings, call)  # build 85: the provider's stamps beat the page's first visible piece
    if measured is not None:
        return measured
    ft = _pos(first_token_secs)
    if ft is not None and ft < call:
        return call - ft
    t = timings if isinstance(timings, dict) else {}
    spent = ((_pos(t.get("prefill_ms")) or 0.0) + (_pos(t.get("load_ms")) or 0.0)) / 1000.0
    return call - spent if call - spent > 0 else None
