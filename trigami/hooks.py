"""A tiny hook bus (build 69, package A0). Later packages register small functions here instead of editing agent.py.

A hook only OBSERVES or ADDS CONTEXT. It receives deep copies of what it is given, so it can never change a tool's arguments, a gate
decision or a policy verdict, and an exception in a hook is caught and logged: a hook can never break a run.

Events (every hook is called with keyword arguments only):
  run_start(run, task)                                   a run begins
  extra_context(run, task)             -> str            text added after the task in the first message (capped)
  before_tool(run, tool, args)                           a tool call is about to be judged and run (observe only)
  after_tool_result(run, step, tool, args, status, text) a tool call finished (text is cut to AFTER_TOOL_TEXT_MAX characters)
  wait_status(run, step, message)                        the model has not answered for a while (called on a timer thread)
  run_end(run, status, steps)                            a run ended, however it ended
  card_facts(run, status)              -> dict          facts for the end-of-run card; the harness's own facts always win
"""

from __future__ import annotations

import copy
import logging
import threading
from typing import Callable

log = logging.getLogger("trigami.hooks")

EVENTS = ("run_start", "extra_context", "before_tool", "after_tool_result", "wait_status", "run_end", "card_facts")
EXTRA_CONTEXT_EACH_MAX = 1200   # characters one hook may add
EXTRA_CONTEXT_MAX = 5600        # characters all hooks may add together (the project-notes hook may add up to 4,000 of them)
# The one hook that may add more than EXTRA_CONTEXT_EACH_MAX: the project's own instruction files, (module, function name) -> characters.
EXTRA_CONTEXT_EACH_MAX_FOR = {("trigami.projectfiles", "_hook_extra_context"): 4000}
AFTER_TOOL_TEXT_MAX = 20000

_lock = threading.Lock()
_hooks: dict[str, list[Callable]] = {e: [] for e in EVENTS}


def register(event: str, fn: Callable) -> Callable:
    """Add `fn` to `event` (a second registration of the same function is ignored). An unknown event is a programming error."""
    if event not in _hooks:
        raise ValueError(f"unknown hook event: {event!r}")
    if not callable(fn):
        raise TypeError("a hook must be callable")
    with _lock:
        if fn not in _hooks[event]:
            _hooks[event].append(fn)
    return fn


def unregister(event: str, fn: Callable) -> None:
    with _lock:
        if event in _hooks and fn in _hooks[event]:
            _hooks[event].remove(fn)


def clear(event: str | None = None) -> None:
    """Remove every hook (of one event, or of all). For tests."""
    with _lock:
        for e in ([event] if event else list(_hooks)):
            if e in _hooks:
                _hooks[e].clear()


def has(event: str) -> bool:
    return bool(_hooks.get(event))


def _copy(value):
    try:
        return copy.deepcopy(value)
    except Exception:
        return value if isinstance(value, (str, int, float, bool, type(None))) else repr(value)[:2000]


def _emit(event: str, **kw) -> list:
    """(hook, result) pairs for the hooks that returned something; a hook that raises is logged and skipped."""
    with _lock:
        fns = list(_hooks.get(event, ()))
    out = []
    for fn in fns:
        try:
            res = fn(**{k: _copy(v) for k, v in kw.items()})
        except Exception as exc:  # noqa: BLE001  (a hook must never break a run)
            log.warning("hook %s for %s failed: %s", getattr(fn, "__name__", fn), event, type(exc).__name__)
            continue
        if res is not None:
            out.append((fn, res))
    return out


def emit(event: str, **kw) -> list:
    """Call every hook of `event` with its own copy of `kw`. Returns the non-None results; a hook that raises is logged and skipped."""
    return [res for _fn, res in _emit(event, **kw)]


def _plain(text: str) -> str:
    return "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32).strip()


def extra_context(**kw) -> str:
    """The text the `extra_context` hooks add: strings only, control characters dropped, each hook and the total capped."""
    parts, used = [], 0
    for fn, res in _emit("extra_context", **kw):
        if not isinstance(res, str):
            continue
        each = EXTRA_CONTEXT_EACH_MAX_FOR.get((getattr(fn, "__module__", ""), getattr(fn, "__name__", "")), EXTRA_CONTEXT_EACH_MAX)
        text = _plain(res)[:each]
        if not text or used + len(text) > EXTRA_CONTEXT_MAX:
            continue
        parts.append(text)
        used += len(text)
    return "\n\n".join(parts)


def card_facts(**kw) -> dict:
    """The dicts the `card_facts` hooks return, merged (an earlier hook's key wins). The caller adds them with setdefault."""
    out: dict = {}
    for res in emit("card_facts", **kw):
        if isinstance(res, dict):
            for k, v in res.items():
                if isinstance(k, str) and k not in out:
                    out[k] = v
    return out
