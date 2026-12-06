"""Which child processes belong to the current run (build 71).

`ui/procsweep.kill_new` used to end EVERY new child of the whole app after a Cancel, so a Cancel could also end work the run did
not start: another chat's command, a tool server started meanwhile, Basalt setup, a console link (and, in the test suite, the
child of an unrelated test that shared the process). Now each run owns a `RunProcs`; the places where a run starts a program of
its own (a shell command, the sandbox helper, a model program, an ssh client) call `track(proc)`, and the sweep ends only those
processes and what they started.

The run's scope is a context variable: it is set on the run thread, and a helper thread made with `contextvars.copy_context()`
(the cancelable model call) sees it too. A thread started plainly (another chat, a server, a setup job) does not, so what it
starts is never attributed to the run. Stdlib only, so every spawner can import it.

MCP server and browser-extension helper processes are not tracked, and so are not swept on Cancel, by design: they are app-level
(started outside any run's scope) and belong to every chat, not to the run that happened to be going."""

from __future__ import annotations

import contextvars
import threading

_CURRENT: contextvars.ContextVar = contextvars.ContextVar("trigami_run_procs", default=None)


class RunProcs:
    """The programs one run started. Holds the Popen objects, not bare numbers: an open process handle keeps Windows from handing the
    same pid to a stranger, so "is it still ours" is a plain `poll()`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: list = []

    def add(self, proc) -> None:
        with self._lock:
            self._procs.append(proc)

    def live_pids(self) -> set[int]:
        """The pids of the registered programs that are still running (finished ones are dropped)."""
        with self._lock:
            keep, pids = [], set()
            for p in self._procs:
                try:
                    alive = p.poll() is None
                except Exception:
                    alive = False
                if alive:
                    keep.append(p)
                    pids.add(int(p.pid))
            self._procs = keep
            return pids


def bind(scope: RunProcs) -> contextvars.Token:
    """Make `scope` the owner of programs started from this thread (and from threads that copy its context)."""
    return _CURRENT.set(scope)


def unbind(token: contextvars.Token) -> None:
    try:
        _CURRENT.reset(token)
    except (ValueError, RuntimeError):
        _CURRENT.set(None)


def current() -> RunProcs | None:
    return _CURRENT.get()


def track(proc):
    """Record `proc` as started by the current run (nothing happens outside a run). Returns `proc`."""
    scope = _CURRENT.get()
    if scope is not None and proc is not None:
        try:
            scope.add(proc)
        except Exception:
            pass
    return proc
