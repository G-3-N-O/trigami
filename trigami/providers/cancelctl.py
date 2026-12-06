"""Cancel support shared by the model providers (build 69, item 85).

Two gaps made Cancel look broken: a model call that is still waiting for the server (nothing has come back yet, or the call
is not a stream) could not be interrupted, and a provider that never got a cancel flag from the agent (the agent passes one
only for streaming calls) could not be stopped at all. This module closes both without touching the agent:

* the runner binds the run's own cancel flag for the run thread (`bind`); a provider falls back to it (`ambient`) when the
  agent gave it none;
* `run_cancellable` runs a blocking call (an HTTP request, the opening of a stream) on a helper thread and gives the
  caller back as soon as the flag is set. The helper's late answer is thrown away and a late stream is closed.

A canceled call raises `CallCanceled`, a `ProviderError`; the runner turns a run that ended that way into a canceled one."""

from __future__ import annotations

import contextvars
import threading
from typing import Callable

from .base import ProviderError

POLL_S = 0.1  # how often a waiting caller looks at the cancel flag

_AMBIENT: contextvars.ContextVar = contextvars.ContextVar("trigami_ambient_cancel", default=None)


class CallCanceled(ProviderError):
    """The call was given up because the run was canceled."""

    def __init__(self, message: str = "canceled"):
        super().__init__(message)


def bind(cancel) -> contextvars.Token:
    """Make `cancel` (anything with is_set()) the ambient flag of this thread and of threads it copies its context to."""
    return _AMBIENT.set(cancel)


def unbind(token: contextvars.Token) -> None:
    try:
        _AMBIENT.reset(token)
    except (ValueError, RuntimeError):
        _AMBIENT.set(None)


def ambient():
    return _AMBIENT.get()


def run_is_canceled() -> bool:
    flag = _AMBIENT.get()
    try:
        return bool(flag is not None and flag.is_set())
    except Exception:
        return False


def pick(cancel):
    """The flag a provider should watch: the one it was given, else the run's."""
    return cancel if cancel is not None else _AMBIENT.get()


def run_cancellable(fn: Callable[[], object], cancel, *, on_abandon: Callable[[], None] | None = None,
                    discard: Callable[[object], None] | None = None, poll: float = POLL_S):
    """Call `fn()`; return its result, or raise `CallCanceled` as soon as `cancel` is set. With no flag, `fn` runs right here.

    `on_abandon()` runs once when the caller gives up (close the connection). `discard(result)` gets the result of an
    abandoned call if it ever arrives (close a stream that opened too late)."""
    if cancel is None:
        return fn()
    if cancel.is_set():
        raise CallCanceled()
    box: list = []
    abandoned = threading.Event()
    lock = threading.Lock()
    ctx = contextvars.copy_context()

    def work() -> None:
        try:
            out = (True, ctx.run(fn))
        except BaseException as exc:  # handed to the caller, or dropped when nobody waits any more
            out = (False, exc)
        with lock:
            if abandoned.is_set():
                if out[0] and discard is not None:
                    try:
                        discard(out[1])
                    except Exception:
                        pass
                return
            box.append(out)

    thread = threading.Thread(target=work, name="trigami-call", daemon=True)
    thread.start()
    while True:
        thread.join(poll)
        with lock:
            if box:
                ok, value = box[0]
                break
            if cancel.is_set():
                abandoned.set()
                ok, value = None, None
                break
    if ok is None:
        if on_abandon is not None:
            try:
                on_abandon()
            except Exception:
                pass
        raise CallCanceled()
    if ok:
        return value
    raise value


class Watch:
    """While open, a thread watches `cancel` and calls `on_cancel()` once when it is set. Used to break a read that is
    waiting on a socket for a cancel flag that cannot do it itself (a plain Event)."""

    def __init__(self, cancel, on_cancel: Callable[[], None], poll: float = POLL_S):
        self._cancel, self._on_cancel, self._poll = cancel, on_cancel, poll
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "Watch":
        if self._cancel is not None:
            self._thread = threading.Thread(target=self._loop, name="trigami-cancel-watch", daemon=True)
            self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self._poll):
            if self._cancel.is_set():
                try:
                    self._on_cancel()
                except Exception:
                    pass
                return

    def __exit__(self, *exc) -> None:
        self._stop.set()
