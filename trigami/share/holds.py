"""A run on another computer keeps the shared model loaded between its steps (build 121).

The computer with the model sees single requests; between two of them the other computer runs a command or a test, and the model
looks idle. So the run says when it starts and when it ends (`POST /hold`), and meanwhile the host does not unload the model or give
the cards to another one. A hold never starts a model. It runs out on its own when the other computer stops renewing it (it was
closed, lost the network, crashed), so nothing stays loaded for a run that is gone.

`HostHolds` is the host's list; `RunHold` is the other computer's side, one small thread for one run."""

from __future__ import annotations

import re
import threading
import time

HOLD_S = 120.0  # a hold that was not renewed for this long is over
RENEW_S = 40.0  # the run renews this often: two renewals may get lost
MAX_HOLDS = 8  # runs in progress per paired computer
LET_GO_S = 2.0  # how long the end of a run waits for the last message to go out
_RUN = re.compile(r"[A-Za-z0-9_-]{1,64}")


def read_hold(req: object) -> tuple[str, bool] | None:
    """(run id, on) from a `/hold` request, or None when it is not one."""
    if not isinstance(req, dict) or not isinstance(req.get("on"), bool):
        return None
    run = req.get("run")
    return (run, req["on"]) if isinstance(run, str) and _RUN.fullmatch(run) else None


class HostHolds:
    """The runs in progress on paired computers. `hold()` is `Wake.hold`: it counts one and returns the function that lets go."""

    def __init__(self, hold, clock=time.monotonic):
        self._hold, self._clock = hold, clock
        self._lock = threading.Lock()
        self._runs: dict[tuple[str, str], list] = {}  # (device, run) -> [let go, when it runs out]

    def on(self, device: str, run: str) -> bool:
        """Start or renew. False when this computer already has MAX_HOLDS others."""
        self.sweep()
        with self._lock:
            have = self._runs.get((device, run))
            if have is None:
                if sum(1 for d, _run in self._runs if d == device) >= MAX_HOLDS:
                    return False
                have = self._runs[(device, run)] = [self._hold(), 0.0]
            have[1] = self._clock() + HOLD_S
        return True

    def off(self, device: str, run: str) -> None:
        with self._lock:
            have = self._runs.pop((device, run), None)
        if have is not None:
            have[0]()

    def sweep(self, everything: bool = False, device: str | None = None) -> None:
        """Let go of the runs that stopped renewing (or of all of them, or also of those of one computer: it was removed)."""
        now = self._clock()
        with self._lock:
            over = [self._runs.pop(k) for k, v in list(self._runs.items()) if everything or k[0] == device or v[1] <= now]
        for have in over:
            have[0]()


class RunHold:
    """Keeps one run's hold. `send(on)` tells the host and returns False when there is no point in going on (an older host that does
    not know holds, or this computer was unpaired); a message that got lost is simply sent again at the next renewal. Nothing here
    makes the run wait, except `release()` for a moment, so the program does not exit with the last message unsent."""

    def __init__(self, send, done=None, *, renew_s: float = RENEW_S):
        self._send, self._done, self._renew_s = send, done, renew_s
        self._change = threading.Condition()
        self._waits = 0  # questions the person has not answered yet
        self._over = False
        self._thread = threading.Thread(target=self._loop, daemon=True, name="share-hold")
        self._thread.start()

    def person_waits(self, waiting: bool) -> None:
        """The run waits for the person (True) or goes on (False): meanwhile the host may give the cards to another model."""
        with self._change:
            self._waits = max(0, self._waits + (1 if waiting else -1))
            self._change.notify()

    def release(self) -> None:
        with self._change:
            self._over = True
            self._change.notify()
        self._thread.join(LET_GO_S)

    def _loop(self) -> None:
        told, due = False, 0.0  # what the host heard last, and when to say it again
        try:
            while True:
                with self._change:
                    while not self._over and (not told if self._waits else told and time.monotonic() < due):
                        self._change.wait(None if self._waits else due - time.monotonic())
                    over, on = self._over, not self._over and not self._waits
                if over and not told:
                    return
                if self._send(on) is False or over:
                    return
                told, due = on, time.monotonic() + self._renew_s
        except Exception:
            pass  # a hold is a convenience: without it the host works as it did before
        finally:
            if self._done is not None:
                self._done()
