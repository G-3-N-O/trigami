"""Build 81: notice that a shell command has ended at once, not up to 0.2 seconds later.

`cmdwatch.supervise` checks a command every `poll` seconds with a sleep in between, so even a command that ends in 50 ms
was reported 200 ms after it started (measured: whole step times in multiples of 0.2 s). `Waking` is a small stand-in for
the process that makes the check itself the wait: `poll()` blocks for up to `nap` seconds and returns as soon as the
process ends. The caller passes `poll=0` to `supervise`, so the cadence of every other check (cancel, time limit, repeated
output, quiet, cycle, the admin-prompt watch, the status line) stays one pass per `nap` seconds, exactly as before (the
first pass is still at once; the first wait comes after it).

Nothing here starts, ends or changes a process. A command still runs in a fresh process in the workspace with the same
argument list, environment, folder, job and window flags; only the waiting is shorter."""

from __future__ import annotations

import subprocess
import time

NAP = 0.2  # the old poll interval of cmdwatch.supervise: the cadence of the other checks does not change


class Waking:
    """Looks like the process for `supervise` (only `poll()` is used). Every call after the first waits up to `nap`
    seconds for the process to end and returns the moment it does."""

    def __init__(self, proc, nap: float = NAP) -> None:
        self._proc = proc
        self._nap = nap
        self._first = True

    def poll(self):
        first, self._first = self._first, False
        code = self._proc.poll()
        if code is not None or first:
            return code
        if isinstance(self._proc, subprocess.Popen):
            try:
                self._proc.wait(timeout=self._nap)
            except subprocess.TimeoutExpired:
                pass
            except Exception:  # never let the wake-up break the supervision: plain sleep, as before
                time.sleep(self._nap)
            return self._proc.poll()
        time.sleep(self._nap)  # a stand-in process (tests) or anything without a real wait(): the old behavior
        return None


class EventDone:
    """The sandboxed run's own "ended" flag as a process stand-in: `poll()` is 0 once `done` is set; after the first call it
    waits up to `nap` seconds for it, so the watch thread stops the moment the sandbox call returns."""

    def __init__(self, done, nap: float = NAP) -> None:
        self._done = done
        self._nap = nap
        self._first = True

    def poll(self):
        first, self._first = self._first, False
        if self._done.is_set():
            return 0
        if first:
            return None
        return 0 if self._done.wait(self._nap) else None
