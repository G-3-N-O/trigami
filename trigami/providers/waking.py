"""Wake on demand for a local model (build 38a): the engine starts on the first request to the model and is
stopped again after it sits idle. It reuses `trigami.share.wake.Wake` (the share host's wake), so the rules are
the same: the engine is started once however many requests arrive together, and it is stopped only if Trigami
started it (an engine you already had running is never touched).

A model entry opts in with `wake_start` (an argv list, written by the Basalt setup). Stopping kills the whole
process tree of the process Trigami started, by process id; it never matches programs by name, so another
copy of the same engine on this PC (for example one you run by hand) is left alone."""

from __future__ import annotations

import atexit
import subprocess
import sys
import threading
import time

import httpx

from ..share.wake import Wake, WakeError, tiny_completion_check
from .base import ProviderError

_WAKES: dict[tuple, Wake] = {}
_LOCK = threading.Lock()


class TreeProc:
    """A started process whose stop takes its children with it (powershell -> basalt.exe -> python -> engine)."""

    def __init__(self, proc, run=subprocess.run) -> None:
        self._proc = proc
        self._run = run
        self.pid = getattr(proc, "pid", None)

    def poll(self):
        return self._proc.poll()

    def terminate(self) -> None:
        if self.pid and sys.platform == "win32":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                self._run(["taskkill", "/T", "/F", "/PID", str(self.pid)], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
                          creationflags=flags, check=False)
                return
            except (OSError, subprocess.SubprocessError):
                pass
        self._proc.terminate()


def tree_spawn(argv: list[str]) -> TreeProc:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    proc = subprocess.Popen(argv, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=flags)
    return TreeProc(proc)


def server_probe(base_url: str, timeout: float = 2.0):
    """True when something answers on the model's address (any answer below 500 counts as up)."""
    def probe() -> bool:
        try:
            r = httpx.get(base_url.rstrip("/") + "/models", timeout=timeout, trust_env=False)
            return r.status_code < 500
        except httpx.HTTPError:
            return False
    return probe


def wake_for(entry, *, probe=None, spawn=tree_spawn, **kw) -> Wake:
    """The one Wake for this model entry (made on first use, with its idle timer)."""
    key = (entry.name, entry.base_url, tuple(entry.wake_start), entry.wake_idle_minutes)
    with _LOCK:
        w = _WAKES.get(key)
        if w is None:
            idle = None if entry.wake_idle_minutes <= 0 else entry.wake_idle_minutes * 60.0
            w = Wake(probe or server_probe(entry.base_url), list(entry.wake_start), None, idle_s=idle, spawn=spawn,
                     wake_timeout_s=float(entry.wake_timeout), **kw)
            hdr = {"Authorization": f"Bearer {entry.api_key()}"} if entry.api_key() else {}
            w.ready_check = tiny_completion_check(entry.base_url, entry.model or entry.name, hdr)  # build 61: /models answers early
            w.start_timer(every_s=15.0)
            _WAKES[key] = w
        return w


def close_all() -> None:
    """Stop every engine this process started (also runs when Trigami exits)."""
    with _LOCK:
        wakes = list(_WAKES.values())
        _WAKES.clear()
    for w in wakes:
        try:
            w.close()
        except Exception:
            pass


atexit.register(close_all)


class WakingProvider:
    """Wraps a provider: every chat call first makes sure the engine answers, and counts as active meanwhile."""

    _OWN = ("_inner", "_wake")

    def __init__(self, inner, wake: Wake) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_wake", wake)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_inner"), name)

    def __setattr__(self, name, value) -> None:
        if name in self._OWN:
            object.__setattr__(self, name, value)
        else:
            setattr(self._inner, name, value)

    def chat(self, messages, tools, **kw):
        try:
            self._wake.begin()
        except WakeError as exc:
            raise ProviderError(str(exc)) from None
        try:
            out = self._inner.chat(messages, tools, **kw)
            self._wake.answered()
            return out
        finally:
            self._wake.end()

    def hold_run(self):
        """Build 62: the agent holds the engine for the whole run (see Wake.hold); returns the function that lets go."""
        return self._wake.hold()

    def close(self) -> None:
        self._inner.close()  # the engine stays up until it has been idle; the idle timer (or exit) stops it


def wrap(provider, entry):
    """The provider, wrapped for wake on demand when the entry asks for it."""
    if not getattr(entry, "wake_start", ()):
        return provider
    return WakingProvider(provider, wake_for(entry))


# ---- warm-up when the chat page opens (build 69, item 68) ---------------------------------------------------------
# An engine that is running can still have its model cold (about 136 s before the first word on a test PC). When the Chat page opens, one
# one-word request makes it load now instead of at the first Send. Only for a model on hardware the user owns (the same rule as
# `memory_pictures.references_allowed`: this computer, or a host the user marked own_hardware), never for a cloud or hosted API, a
# sign-in (CLI) model or a paired computer (the share host has its own wake), and never for an engine Trigami starts itself
# (`wake_start`: the wake above already ends in a real completion). At most once per idle period per model, never while a run is going.
WARM_IDLE_S = 600.0     # one warm-up per model per this long; also the time an answer keeps the model warm
WARM_TIMEOUT_S = 300.0  # how long the one-word request may take (a cold model loads inside it)
_WARM_LOCK = threading.Lock()
_WARM_LAST: dict[str, float] = {}   # model key -> monotonic time of the last warm-up or answer
_WARM_BUSY: set[str] = set()
_WARM_OPEN: dict[str, float] = {}                # model key -> monotonic start of the warm-up that is running now
_WARM_SPANS: dict[str, list[tuple[float, float]]] = {}   # model key -> finished warm-ups (start, end), the newest 20


def warm_key(entry) -> str:
    """The same key agent.py uses for "when did this model last answer" (server address and model name)."""
    return f"{getattr(entry, 'base_url', '')}|{getattr(entry, 'model', '') or ''}"


def warm_eligible(entry, home) -> str:
    """"" when the model may be warmed, else the plain reason it may not (never a secret)."""
    if entry is None:
        return "no model"
    if getattr(entry, "protocol", "openai") != "openai":
        return "not a model server"
    if getattr(entry, "pair", ""):
        return "a shared model wakes through its host"
    if getattr(entry, "wake_start", ()):
        return "Trigami wakes this engine itself"
    try:
        from ..memory_pictures import references_allowed
        if not references_allowed(entry, home):
            return "not on hardware you own"
    except Exception:
        return "not on hardware you own"
    return ""


def warm_up(entry, home, *, busy: bool = False, check=None, now=time.monotonic, background: bool = True, last_answer=None) -> dict:
    """Start the warm-up for `entry` if the rules allow. Returns {"started": bool, "why": str}. `check` (a function returning True when the
    model answered) is injected by tests; the default is one real one-token request. `last_answer` is a function(key) -> monotonic time or
    None, for the time the model last answered a run."""
    why = warm_eligible(entry, home)
    if why:
        return {"started": False, "why": why}
    if busy:
        return {"started": False, "why": "a task is running"}
    key = warm_key(entry)
    t = now()
    with _WARM_LOCK:
        if key in _WARM_BUSY:
            return {"started": False, "why": "already warming"}
        recent = [x for x in (_WARM_LAST.get(key), last_answer(key) if last_answer else None) if x is not None]
        if recent and t - max(recent) < WARM_IDLE_S:
            return {"started": False, "why": "warm already"}
        _WARM_BUSY.add(key)
        _WARM_LAST[key] = t
        _WARM_OPEN[key] = t
    if check is None:
        hdr = {"Authorization": f"Bearer {entry.api_key()}"} if entry.api_key() else {}
        check = tiny_completion_check(entry.base_url, entry.model or entry.name, hdr, timeout=WARM_TIMEOUT_S)

    def go() -> None:
        try:
            if check():
                with _WARM_LOCK:
                    _WARM_LAST[key] = now()
        except Exception:
            pass
        finally:
            with _WARM_LOCK:
                _WARM_BUSY.discard(key)
                began = _WARM_OPEN.pop(key, None)
                if began is not None:
                    spans = _WARM_SPANS.setdefault(key, [])
                    spans.append((began, now()))
                    del spans[:-20]

    if background:
        threading.Thread(target=go, name="trigami-warm-up", daemon=True).start()
    else:
        go()
    return {"started": True, "why": ""}


def warming_now() -> bool:
    """True while any model's warm-up request is in flight (the engine is loading the model)."""
    with _WARM_LOCK:
        return bool(_WARM_BUSY)


def warming_model(key: str) -> bool:
    """True while a warm-up of THIS model (the key `warm_key` makes) is in flight."""
    with _WARM_LOCK:
        return key in _WARM_BUSY


def warm_secs(key: str, since: float, until: float | None = None, now=time.monotonic) -> float:
    """Build 70: seconds between `since` and `until` (monotonic; default now) in which a warm-up of this model was loading it. A run's first
    model call that starts inside a warm-up is waiting on the same load, so the run's timing names these seconds `loading`."""
    end = now() if until is None else until
    with _WARM_LOCK:
        spans = list(_WARM_SPANS.get(key, ())) + ([(_WARM_OPEN[key], end)] if key in _WARM_OPEN else [])
    return round(sum(max(0.0, min(b, end) - max(a, since)) for a, b in spans), 2)


def reset_warm_for_tests() -> None:
    with _WARM_LOCK:
        _WARM_LAST.clear()
        _WARM_BUSY.clear()
        _WARM_OPEN.clear()
        _WARM_SPANS.clear()
