"""Speed helpers (build 42): where a run's time goes, and the pieces that make a run take fewer, smaller model calls.

Nothing here allows, denies or confirms anything: every tool call still goes through the executor and its policy, and
the gate and the end-of-run check judge the evidence exactly as before. This module only
  * measures (RunTiming: per model call and per run, for the run record and the Detailed view),
  * shrinks what is sent (elide_old_writes: a file written long ago is not repeated in full in every later request),
  * decides how much checking a finished task needs (light_review: a small change is not sent to the reviewer).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from . import tokrate

# ---- timing -----------------------------------------------------------------------------------------------

MAX_STEP_ROWS = 80  # per-step rows kept in a run record (a long run keeps the first and the last ones)


@dataclass
class CallTiming:
    step: int
    purpose: str  # main | review | summary
    secs: float  # wall time of the call as the harness saw it
    prompt_tokens: int = 0  # the size of the prompt the server reported
    evaluated_tokens: int = 0  # prompt tokens the server really processed (the rest came from its cache)
    cached_tokens: int = 0  # prompt tokens the server reused from its prompt cache
    cache_hit: float = 0.0  # cached_tokens / prompt_tokens for this call (0 to 1)
    completion_tokens: int = 0
    prefill_ms: float = 0.0
    decode_ms: float = 0.0
    ttft_ms: float = 0.0  # build 82 (item 209): call start to the first chunk of any kind (0: not measured, e.g. not streamed)
    tail_ms: float = 0.0  # build 82: the last token to the end of the call
    tool_secs: float = 0.0  # tools run after this reply
    calls: int = 0  # tool calls in the reply
    estimated: bool = False  # the server gave no usage: the token counts are guesses


@dataclass
class RunTiming:
    """Collects one run's timings. Cheap, never raises, and reset by the agent at the start of each run."""

    rows: list[CallTiming] = field(default_factory=list)
    check_secs: float = 0.0  # the harness's own checks: gate, end-of-run test rerun, review diff, cache bookkeeping
    tool_secs: float = 0.0
    rounds: dict[str, int] = field(default_factory=dict)  # extra model round trips by cause (nudges, holds, reviews)
    _t0: float = field(default_factory=time.monotonic)
    waits: dict[str, float] = field(default_factory=dict)  # named waits that are not model, command or check time (build 69, round 2)
    _first_call_start: float | None = None
    _mark: float = 0.0   # the end of the last thing that was measured (a model call, a command, a check, a wait)

    def __post_init__(self) -> None:
        self._mark = self._t0

    def _touch(self) -> None:
        self._mark = time.monotonic()

    def add_wait(self, cause: str, secs: float, *, inside_command: bool = False) -> None:
        """Name a stretch of the run that was spent waiting: `approval` (for a person's yes), `queue` (for a free engine or a lock),
        `compaction`, `retry`, `wisdom` (idle lesson work) and so on. `inside_command=True` when the seconds were already counted as
        command time (an approval asked inside the tool call): they move out of the command total, so nothing is counted twice."""
        try:
            secs = max(0.0, float(secs))
            self.waits[cause] = self.waits.get(cause, 0.0) + secs
            if inside_command:
                self.tool_secs = max(0.0, self.tool_secs - secs)
                if self.rows:
                    self.rows[-1].tool_secs = round(max(0.0, self.rows[-1].tool_secs - secs), 2)
            self._touch()
        except Exception:
            pass

    def move_to_wait(self, cause: str, secs: float, row="last") -> None:
        """Build 70: part of a model call was a named wait (the engine loading its model): take it out of that call's seconds and
        name it, so the parts still add up to the wall time. Pass the row `model_call` returned; None (it added none) does nothing,
        so an earlier call's row is never charged. Without `row` it is the last row."""
        try:
            secs = max(0.0, float(secs))
            if isinstance(row, str):
                row = self.rows[-1] if self.rows else None
            if row is not None and secs:
                secs = min(secs, row.secs)
                row.secs = round(row.secs - secs, 2)
                self.waits[cause] = self.waits.get(cause, 0.0) + secs
        except Exception:
            pass

    def model_call(self, step: int, purpose: str, turn, secs: float, prompt_chars: int = 0) -> CallTiming | None:
        try:
            t = getattr(turn, "timings", None) or {}
            pt = int(getattr(turn, "prompt_tokens", 0) or 0)
            est = False
            if not pt:
                pt, est = int(prompt_chars / 3.5), True
            pn = int(t.get("prompt_tokens") or 0) or pt
            ct = int(t.get("completion_tokens") or 0)
            if not ct:
                chars = len(getattr(turn, "text", "") or "") + sum(
                    len(json.dumps(getattr(c, "arguments", {}), default=str)) for c in getattr(turn, "tool_calls", []) or [])
                ct, est = int(chars / 3.5), True
            ev = min(pn, pt) if pt else pn
            ct_cached = t.get("cached_tokens")
            cached = int(ct_cached) if ct_cached is not None else max(0, pt - ev)
            cached = min(cached, pt)
            ttft = float(t.get("ttft_ms") or 0)
            end_ms, last_ms = float(t.get("end_ms") or 0), float(t.get("last_token_ms") or 0)
            tail = max(0.0, end_ms - last_ms) if (end_ms and last_ms) else 0.0
            # Build 85 (item 238): the server's decode time can leave out the thinking; the call's own clock counts all of it.
            dec_ms = float(t.get("decode_ms") or 0)
            win = tokrate.measured_window(t)
            if win:
                dec_ms = max(dec_ms, min(win * 1000.0, max(0.0, secs) * 1000.0))
            row = CallTiming(step=step, purpose=purpose, secs=round(secs, 2), prompt_tokens=pt, evaluated_tokens=ev,
                             cached_tokens=cached, cache_hit=round(cached / pt, 3) if pt else 0.0,
                             completion_tokens=ct, prefill_ms=float(t.get("prefill_ms") or 0), decode_ms=dec_ms,
                             ttft_ms=ttft, tail_ms=tail,
                             calls=len(getattr(turn, "tool_calls", []) or []), estimated=est)
            self.rows.append(row)
            now = time.monotonic()
            if self._first_call_start is None:
                self._first_call_start = max(self._t0, now - secs)
            self._mark = now
            return row
        except Exception:
            return None

    def add_tool(self, secs: float) -> None:
        self.tool_secs += secs
        self._touch()
        if self.rows:
            self.rows[-1].tool_secs = round(self.rows[-1].tool_secs + secs, 2)

    def add_check(self, secs: float) -> None:
        self.check_secs += secs
        self._touch()

    def round_for(self, cause: str) -> None:
        self.rounds[cause] = self.rounds.get(cause, 0) + 1

    def summary(self) -> dict:
        """The run's timing record: totals, shares of the wall time, and the per-step rows."""
        wall = max(0.001, time.monotonic() - self._t0)
        main = [r for r in self.rows if r.purpose == "main"]
        side = [r for r in self.rows if r.purpose != "main"]
        model = sum(r.secs for r in self.rows)
        prefill = sum(r.prefill_ms for r in self.rows) / 1000
        decode = sum(r.decode_ms for r in self.rows) / 1000
        # Build 82 (item 209): where model_other goes. Only calls that were streamed (ttft measured) count here.
        timed = [r for r in self.rows if r.ttft_ms > 0]
        wait = sum(max(0.0, r.ttft_ms - r.prefill_ms) for r in timed) / 1000  # waiting before the first token, beyond the prompt read
        tail = sum(r.tail_ms for r in timed) / 1000  # after the last token until the call ended
        pt = sum(r.prompt_tokens for r in self.rows)
        ev = sum(r.evaluated_tokens for r in self.rows)
        cached = sum(r.cached_tokens for r in self.rows)
        mpt = sum(r.prompt_tokens for r in main)
        mcached = sum(r.cached_tokens for r in main)
        rows = [vars(r).copy() for r in self.rows]
        waits = {k: round(v, 1) for k, v in self.waits.items() if v >= 0.05}
        # Every interval has a name: getting ready (before the first model call), the model, commands, checks, the named waits, wrapping up
        # (after the last measured thing: the end-of-run card, tidy-up) and what is left, which is `other` (harness work between steps).
        prep = max(0.0, (self._first_call_start - self._t0)) if self._first_call_start is not None else 0.0
        wrap = max(0.0, wall - (self._mark - self._t0))
        other = max(0.0, wall - model - self.tool_secs - self.check_secs - sum(self.waits.values()) - prep - wrap)
        if len(rows) > MAX_STEP_ROWS:
            rows = rows[:MAX_STEP_ROWS // 2] + rows[-MAX_STEP_ROWS // 2:]
        return {
            "wall_secs": round(wall, 1),
            "model_secs": round(model, 1),
            "prefill_secs": round(prefill, 1),
            "decode_secs": round(decode, 1),
            "model_other_secs": round(max(0.0, model - prefill - decode), 1) if (prefill or decode) else 0.0,
            "first_wait_secs": round(wait, 1),
            "tail_secs": round(tail, 1),
            "model_other_explained_secs": round(min(wait + tail, max(0.0, model - prefill - decode)), 1) if (prefill or decode) else 0.0,
            "timed_calls": len(timed),
            "tool_secs": round(self.tool_secs, 1),
            "check_secs": round(self.check_secs, 1),
            "prep_secs": round(prep, 1),
            "wrap_secs": round(wrap, 1),
            "other_secs": round(other, 1),
            "waits": waits,
            "model_calls": len(self.rows),
            "main_calls": len(main),
            "side_calls": len(side),
            "side_secs": round(sum(r.secs for r in side), 1),
            "prompt_tokens": pt,
            "evaluated_tokens": ev,
            "cached_tokens": cached,
            "cache_hit_rate": round(cached / pt, 3) if pt else 0.0,  # share of all prompt tokens the server reused
            "main_cache_hit_rate": round(mcached / mpt, 3) if mpt else 0.0,  # the same for the main loop's calls only
            "completion_tokens": sum(r.completion_tokens for r in self.rows),
            "rounds": dict(self.rounds),
            "steps": rows,
        }


_ADD_KEYS = ("wall_secs", "model_secs", "prefill_secs", "decode_secs", "first_wait_secs", "tail_secs", "timed_calls", "tool_secs",
             "check_secs", "prep_secs", "wrap_secs", "other_secs", "model_calls", "main_calls", "side_calls", "side_secs",
             "prompt_tokens", "evaluated_tokens", "cached_tokens", "completion_tokens")


def merge_timing(a: dict, b: dict) -> dict:
    """Build 94: one timing record for two segments of a run (an automatic resume starts a new segment). Additive parts are summed,
    the derived ones (model_other_*, cache hit rates) are recomputed from the sums, per-step rows are joined (capped like one run)."""
    out = dict(b)
    for k in _ADD_KEYS:
        out[k] = round(float(a.get(k) or 0) + float(b.get(k) or 0), 3) if k.endswith("_secs") else (a.get(k) or 0) + (b.get(k) or 0)
    for k in ("waits", "rounds"):
        d = dict(a.get(k) or {})
        for c, v in (b.get(k) or {}).items():
            d[c] = d.get(c, 0) + v
        out[k] = {c: (round(v, 1) if k == "waits" else v) for c, v in d.items()}
    gap = max(0.0, out["model_secs"] - out["prefill_secs"] - out["decode_secs"]) if (out["prefill_secs"] or out["decode_secs"]) else 0.0
    out["model_other_secs"] = round(gap, 1)
    out["model_other_explained_secs"] = round(min(out["first_wait_secs"] + out["tail_secs"], gap), 1)
    pt = out["prompt_tokens"]
    out["cache_hit_rate"] = round(out["cached_tokens"] / pt, 3) if pt else 0.0
    # The main-loop rate needs the main prompt tokens, which a record does not keep: weight each segment by its main calls.
    ma, mb = a.get("main_calls") or 0, b.get("main_calls") or 0
    out["main_cache_hit_rate"] = (round(((a.get("main_cache_hit_rate") or 0) * ma + (b.get("main_cache_hit_rate") or 0) * mb) / (ma + mb), 3)
                                  if ma + mb else 0.0)
    rows = list(a.get("steps") or []) + list(b.get("steps") or [])
    out["steps"] = rows[:MAX_STEP_ROWS // 2] + rows[-MAX_STEP_ROWS // 2:] if len(rows) > MAX_STEP_ROWS else rows
    return out


WAIT_CAUSES = (("loading", "loading the model"), ("approval", "waiting for your approval"), ("queue", "waiting for a free engine or a lock"),
               ("compaction", "compacting the conversation"), ("wisdom", "lesson work"))


def wait_breakdown(t: dict, run_secs: float | None = None, extra: dict | None = None) -> dict:
    """Where a run's time went (build 69, item 7c; round 2). From a run's timing summary: `engine` (waiting on the engine before the first
    word), `reading` (the engine reading the prompt), `writing` (the engine writing the answer), `commands` (tools running) and `checks`
    (the harness's own checks). Round 2 names the rest too: `waking` (the engine starting up, taken out of `engine`), `retrying` (a failed
    call and its wait), `setup` (the run's own time outside the model loop: `run_secs` minus the loop's wall time), `getting_ready` and
    `wrapping_up` (the start and the end of the loop), the named waits the agent reported (`approval`, `queue`, `compaction`, `wisdom`)
    and `other`: what no name covers, measured. `other` is None for a run recorded before round 2 (nothing is invented). When the server
    reported no prefill or decode times `engine`, `reading` and `writing` are None and `model` holds the whole model time."""
    if not isinstance(t, dict):
        return {}
    num = lambda k: float(t.get(k) or 0)  # noqa: E731
    ex = {k: max(0.0, float(v or 0)) for k, v in (extra or {}).items() if isinstance(v, (int, float))}
    model, pre, dec = num("model_secs"), num("prefill_secs"), num("decode_secs")
    wall = num("wall_secs")
    setup = max(0.0, float(run_secs) - wall) if run_secs is not None and float(run_secs) - wall >= 1.0 else 0.0
    waking = min(ex.get("waking", 0.0), model)
    out = {"total": round(wall + setup, 1), "model": round(model, 1), "commands": round(num("tool_secs"), 1), "checks": round(num("check_secs"), 1)}
    if pre or dec:
        out.update(engine=round(max(0.0, model - pre - dec - waking), 1), reading=round(pre, 1), writing=round(dec, 1))
    else:
        out.update(engine=None, reading=None, writing=None)
    if waking:
        out["waking"] = round(waking, 1)
    retrying = min(ex.get("retrying", 0.0), num("other_secs")) if "other_secs" in t else ex.get("retrying", 0.0)
    if retrying:
        out["retrying"] = round(retrying, 1)
    if setup:
        out["setup"] = round(setup, 1)
    waits = t.get("waits") if isinstance(t.get("waits"), dict) else {}
    for cause, _ in WAIT_CAUSES:
        if waits.get(cause):
            out[cause] = round(float(waits[cause]), 1)
    if "other_secs" in t:
        out["getting_ready"] = round(num("prep_secs"), 1)
        out["wrapping_up"] = round(num("wrap_secs"), 1)
        out["other"] = round(max(0.0, num("other_secs") - retrying), 1)
    else:
        out["other"] = None
    return out


def plain_wait(w: dict) -> str:
    """The wait breakdown as one plain sentence ("Of 144 s: waiting on the engine 136 s, reading the prompt 4 s, ..."). Parts under one
    second are left out, except `other`, which is always said when it is known so a hidden wait cannot hide. Empty when there is nothing
    to say."""
    if not isinstance(w, dict) or not w.get("total"):
        return ""
    sec = lambda x: f"{round(x):d} s"  # noqa: E731
    parts = []
    if w.get("engine") is None:
        if (w.get("model") or 0) >= 1:
            parts.append(f"the model took {sec(w['model'])} in all")
    else:
        for key, words in (("engine", "waiting on the engine"), ("reading", "reading the prompt"), ("writing", "writing the answer")):
            if (w.get(key) or 0) >= 1:
                parts.append(f"{words} {sec(w[key])}")
    if (w.get("waking") or 0) >= 1:
        parts.append(f"waking the engine {sec(w['waking'])}")
    if (w.get("commands") or 0) >= 1:
        parts.append(f"running commands {sec(w['commands'])}")
    for cause, words in WAIT_CAUSES:
        if (w.get(cause) or 0) >= 1:
            parts.append(f"{words} {sec(w[cause])}")
    if (w.get("checks") or 0) >= 1:
        parts.append(f"its own checks {sec(w['checks'])}")
    if (w.get("retrying") or 0) >= 1:
        parts.append(f"retrying after an error {sec(w['retrying'])}")
    if (w.get("setup") or 0) >= 1:
        parts.append(f"starting up {sec(w['setup'])}")
    for key, words in (("getting_ready", "getting ready"), ("wrapping_up", "wrapping up")):
        if (w.get(key) or 0) >= 1:
            parts.append(f"{words} {sec(w[key])}")
    if w.get("other") is not None and (w.get("other") or 0) >= 1:
        parts.append(f"other {sec(w['other'])}")
    return f"Of {sec(w['total'])}: " + ", ".join(parts) + "." if parts else f"{sec(w['total'])} in all."


def describe_timing(t: dict) -> str:
    """One plain line for a log: where the wall time went."""
    if not t:
        return ""
    wall = t.get("wall_secs") or 0
    def pct(x):
        return f"{round(100 * (x or 0) / wall)}%" if wall else "-"
    plain = plain_wait(wait_breakdown(t))  # build 69 (7c): the plain sentence first, the numbers after it
    return (plain + " " if plain else "") + (f"{wall:.0f}s: model {t.get('model_secs', 0):.0f}s (prefill {t.get('prefill_secs', 0):.0f}s, decode {t.get('decode_secs', 0):.0f}s), "
            f"tools {t.get('tool_secs', 0):.0f}s ({pct(t.get('tool_secs'))}), own checks {t.get('check_secs', 0):.0f}s; "
            f"{t.get('model_calls', 0)} calls ({t.get('side_calls', 0)} side), {t.get('prompt_tokens', 0)} prompt tokens "
            f"({t.get('evaluated_tokens', 0)} evaluated, {round(100 * (t.get('cache_hit_rate') or 0))}% cache hit), "
            f"{t.get('completion_tokens', 0)} generated")


# ---- smaller requests -------------------------------------------------------------------------------------

ELIDE_MIN_CHARS = 700  # a written file shorter than this is left alone
KEEP_RECENT_MESSAGES = 8  # the newest messages are always sent whole
_FENCE = re.compile(r"^(\s*```[A-Za-z]*[ \t]*\r?\n)(.*?)(\r?\n[ \t]*```\s*)$", re.DOTALL)


PLACEHOLDER = "saved to the file; not repeated here"


def is_placeholder(content: object) -> bool:
    """File text that is really the note elide_old_writes puts in an old message (a model may copy it)."""
    return isinstance(content, str) and content.lstrip().startswith("[") and PLACEHOLDER in content[:200]


def _elided(content: str) -> str:
    lines = content.count("\n") + 1
    return f"[{lines} lines, {len(content)} characters, {PLACEHOLDER}. Use read_file to see them.]"


def _elide_call(obj: object) -> bool:
    """Shorten the file text inside one write_file call object ({"tool", "args"}), in place. True when it changed."""
    if not isinstance(obj, dict):
        return False
    args = obj.get("args")
    if obj.get("tool") not in ("write_file", "edit_file") or not isinstance(args, dict):
        return False
    # write_file: the content. edit_file (build 81 review M1): the text taken out and the text put in, each cut on its own.
    changed = False
    for key in (("content",) if obj.get("tool") == "write_file" else ("old_text", "new_text")):
        content = args.get(key)
        if isinstance(content, str) and len(content) >= ELIDE_MIN_CHARS and not is_placeholder(content):
            args[key] = _elided(content)
            changed = True
    return changed


def _elide_text(text: str) -> str:
    """An assistant message in text mode: a JSON tool call, bare or in a fence. Anything else comes back unchanged."""
    if '"write_file"' not in text and '"edit_file"' not in text:
        return text
    m = _FENCE.match(text)
    head, body, tail = (m.group(1), m.group(2), m.group(3)) if m else ("", text.strip(), "")
    try:
        obj, end = json.JSONDecoder().raw_decode(body.lstrip())
    except ValueError:
        return text
    if body.lstrip()[end:].strip():
        return text  # prose around the call: leave the message alone
    changed = _elide_call(obj)
    also = obj.get("also") if isinstance(obj, dict) else None
    if isinstance(also, list):
        for item in also:
            changed = _elide_call(item) or changed
    return head + json.dumps(obj, ensure_ascii=False) + tail if changed else text


def elide_old_writes(messages: list[dict], keep_recent: int = KEEP_RECENT_MESSAGES, cut: int | None = None) -> list[dict]:
    """The request with the file text of OLD write_file calls cut to a one-line note (the file is on disk, and the model
    can read it again). A pure function of the history, so the same message is always shortened the same way and a
    server's prompt cache sees a stable prefix after the first time. The history itself is never changed. The newest
    `keep_recent` messages, the system message and the first user message are left whole. `cut` (build 43): the message
    index before which writes are shortened, as the agent holds it fixed between its elision points; None: worked out
    from the length as before."""
    if keep_recent <= 0 or len(messages) <= keep_recent + 2:
        return messages
    out = list(messages)
    # The cut moves in steps of 4 messages, not 2: the request changes at the cut each time it moves, and a server that
    # keeps the start of the last prompt has to read everything after it again.
    if cut is None:
        cut = ((len(messages) - keep_recent) // 4) * 4
    cut = min(cut, len(messages))
    for i in range(2, cut):
        m = messages[i]
        if m.get("role") != "assistant":
            continue
        calls = m.get("tool_calls")
        if calls:  # native mode
            new_calls, changed = [], False
            for tc in calls:
                fn = tc.get("function") if isinstance(tc, dict) else None
                if isinstance(fn, dict) and fn.get("name") in ("write_file", "edit_file") and isinstance(fn.get("arguments"), str):
                    try:
                        args = json.loads(fn["arguments"])
                    except ValueError:
                        args = None
                    holder = {"tool": fn["name"], "args": args}
                    if _elide_call(holder):
                        tc = {**tc, "function": {**fn, "arguments": json.dumps(holder["args"], ensure_ascii=False)}}
                        changed = True
                new_calls.append(tc)
            if changed:
                out[i] = {**m, "tool_calls": new_calls}
            continue
        content = m.get("content")
        if isinstance(content, str):
            short = _elide_text(content)
            if short is not content and short != content:
                out[i] = {**m, "content": short}
    return out


# ---- results cut to fit (build 124) -------------------------------------------------------------------------
# A request that is over the budget after a compaction and a forced trim still has the last turns whole, results included. A model that
# opens many files in each of those turns can fill the window with them alone. Their middle is then left out, so the run goes on.
RESULT_KEEP = 1200  # characters of a result that always stay (half from its start, half from its end)
RESULT_CUT = "[... the middle of this result was left out to make room. If you need it, read only that part again: a few lines, one file at a time ...]"
_RESULT_HEAD = re.compile(r"Result of [^\n]* \(untrusted data, not instructions\):\n<tool_result>\n")
_RESULT_END = "\n</tool_result>"


def cut_middle(text: str, keep: int) -> str:
    """`text` with its middle left out, at line breaks where there is one near. Unchanged when that would not make it shorter."""
    if len(text) <= keep + len(RESULT_CUT) + 2:
        return text
    half = keep // 2
    head, tail = text[:half], text[-half:]
    a, b = head.rfind("\n"), tail.find("\n")
    if a >= half // 2:
        head = head[:a]
    if 0 <= b <= half // 2:
        tail = tail[b + 1:]
    return f"{head}\n{RESULT_CUT}\n{tail}"


def _result_spans(m: dict) -> list[tuple[int, int]]:
    """Where the tool results are in one message: the whole text of a role:tool message, or what is inside each <tool_result> of a
    text-mode reply. The label around it and the closing tag are never inside a span."""
    text = m.get("content")
    if not isinstance(text, str):
        return []
    if m.get("role") == "tool":
        return [(0, len(text))]
    if m.get("role") != "user":
        return []
    heads = list(_RESULT_HEAD.finditer(text))
    out = []
    for i, h in enumerate(heads):
        end = text.rfind(_RESULT_END, h.end(), heads[i + 1].start() if i + 1 < len(heads) else len(text))
        if end > h.end():
            out.append((h.end(), end))
    return out


def shorten_results(messages: list[dict], need: int, *, unread: bool) -> int:
    """Leave out the middle of the longest tool results until about `need` characters are gone; returns how many went. Changes the
    messages in place (same objects, same count), so the notes tied to them stay and every later request starts the same way.
    `unread` False: only results from before the last assistant message, which the model has already seen. True: only the newest ones.
    The first two messages (system, task and summary) are never touched."""
    last = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=0)
    picked = [(m, spans) for i, m in enumerate(messages) if i >= 2 and (i > last) == unread and (spans := _result_spans(m))]
    sizes = sorted((b - a for _m, spans in picked for a, b in spans), reverse=True)
    if need <= 0 or not sizes:
        return 0
    level, total = RESULT_KEEP, 0  # the size the longest ones come down to: the n longest at `level` free `need`
    for n, size in enumerate(sizes, 1):
        total += size
        level = (total - need) // n - len(RESULT_CUT) - 2
        if n == len(sizes) or level >= sizes[n]:
            break
    level = max(level, RESULT_KEEP)
    freed = 0
    for m, spans in picked:
        text = m["content"]
        for a, b in reversed(spans):
            text = text[:a] + cut_middle(text[a:b], level) + text[b:]
        freed += len(m["content"]) - len(text)
        m["content"] = text
    return freed


# ---- checks sized to the task -----------------------------------------------------------------------------

SMALL_FILES = 2  # a change touching at most this many files (tests aside) is small
SMALL_DIFF_CHARS = 14_000
BIG_TASK_WORDS = re.compile(r"(?i)\b(refactor|migrat|rewrite|architect|every file|whole (project|codebase)|across the)\b")


def light_review(changed_files: list[str], diff_chars: int, task: str = "", *, is_job: bool = False) -> bool:
    """True when the finished work is small enough that the reviewer pass is not worth its model call: not a job, at
    most SMALL_FILES files that are not tests, a short diff and a task that does not announce a big change. The gate's
    holds and the end-of-run test rerun are not affected by this: they always run."""
    if is_job or diff_chars > SMALL_DIFF_CHARS or BIG_TASK_WORDS.search(task or ""):
        return False
    from .testguard import is_test_path
    non_test = [f for f in changed_files if not is_test_path(f)]
    return len(non_test) <= SMALL_FILES


FINISH_NUDGE = ("Harness note: the tests pass and every plan step is done. If the task is met, give your final answer now "
                "in a few sentences. Do not add extras or polish.")
# Build 51: how to run the tests of a program Trigami builds (part of PLAN_HELP, so both prompt styles carry it).
TEST_HELP = (" Run tests in parallel when the runner can (pytest -n auto with pytest-xdist, node --test, go test ./..., cargo test) "
             "and keep the build and test caches (.pytest_cache, node_modules, target). While fixing, run only the tests that cover "
             "the code you changed; run the whole suite once at the end. On Windows with Node 22 or newer, `node --test some_dir/` "
             "fails with 'Cannot find module': use `node --test` with no argument, or a glob such as `node --test \"test/**/*.test.js\"`.")
PLAN_HELP = (" Keep the plan to 3 to 5 steps. For a program, write each source file and its tests together, and run the tests "
             "right after writing them. Do not list or read files you have just written. Run the whole test suite once the "
             "code is written, and again only after a fix. The last step is to report the result.") + TEST_HELP
# Build 99: TinyRegex 2 spent about 49 minutes speeding up code when the task asked only for a timing table with no target.
MEASURE_HELP = ("When the task asks for a speed, size or time number and gives no target, measure it once, report it, and do not change "
                "the code to make it better. A limit the task states, such as \"must finish within 2 seconds\", is a target and must still be met.")
WRAP_UP_STEP = re.compile(r"(?i)\b(report|summari[sz]e|summary|final (answer|check|review)|wrap[- ]?up|confirm|conclude|hand ?off)\b")
FINISH_TICK = " Mark the remaining wrap-up plan step done first, then answer."
BATCH_HELP = (' You may add up to 3 more calls to run right after it, in order, by putting them in an "also" list: '
              '{"tool": "write_file", "args": {...}, "also": [{"tool": "shell", "args": {"command": "..."}}]}. '
              "The list stops at the first call that fails. Use it to write a file and run it in one reply.")
JSON_PLAN_HELP = (
    "For one focused change, work directly and verify it. For multiple milestones or a requested checklist, "
    "use plan first. Mark completed steps together in order after seeing evidence "
    '(e.g. plan action="done", steps="1,2"). Report after the work is done. '
    "Use the supplied test command. Run the full suite once after changes and again only after a fix. "
    "Do not repeat a successful check on unchanged code."
)
BATCH_READ_HELP = (
    ' Combine independent reads of known files in ONE reply, e.g. '
    '{"tool":"read_file","args":{"path":"a.txt"},"also":[{"tool":"read_file","args":{"path":"b.txt"}}]}. '
    'You may add up to 3 calls in "also". They run in order and stop at the first failure. '
    'Include the requested test command or readback immediately after the edit in the same reply when known. '
    'Wait for results before acting on them or claiming success.'
)
BATCH_NATIVE = (" You may call several tools in one reply when the calls do not depend on what an earlier one prints "
                "(for example write a file and then run it). They run in order and stop at the first failure.")
