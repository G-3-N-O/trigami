"""Wake on demand: start the engine when a paired computer asks, stop it after it sits idle.

The two commands are argv lists the owner typed (a program and its arguments), run without a shell.
The engine is started once however many requests arrive together, and it is stopped only if this
module started it (an engine the owner already had running is never touched). The idle time can be
changed while running (`set_idle`; None means never stop). The clock, the sleep and both process
actions are injectable so tests need no real time and no real programs."""

from __future__ import annotations

import subprocess
import sys
import threading
import time


class WakeError(Exception):
    """The engine could not be reached or started. The message is safe to show the paired computer."""


def _spawn(argv: list[str]):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    return subprocess.Popen(argv, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=flags)


def _run_stop(argv: list[str]) -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    subprocess.run(argv, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=60, creationflags=flags, check=False)


def _alive(proc) -> bool:
    """False only when we hold a process that has already exited (a test double without poll() counts as alive)."""
    poll = getattr(proc, "poll", None)
    return poll is None or poll() is None


def tiny_completion_check(base_url: str, model: str, headers: dict | None = None, timeout: float = 120.0):
    """A `ready_check` for an engine that answers /models before its weights are loaded: one real one-token
    completion. True only when it comes back 200 (a loading engine answers late, or with an error)."""
    import httpx

    def check() -> bool:
        try:
            r = httpx.post(base_url.rstrip("/") + "/chat/completions", trust_env=False, timeout=timeout,
                           headers={"Content-Type": "application/json", **(headers or {})},
                           json={"model": model, "max_tokens": 1, "stream": False,
                                 "messages": [{"role": "user", "content": "Hi"}]})
            return r.status_code == 200
        except httpx.HTTPError:
            return False
    return check


class Wake:
    def __init__(self, probe, start_argv: list[str] | None = None, stop_argv: list[str] | None = None, *,
                 idle_s: float | None = 600.0, clock=time.monotonic, sleep=time.sleep, spawn=_spawn,
                 run_stop=_run_stop, wake_timeout_s: float = 300.0, poll_s: float = 1.0):
        self._probe = probe
        self.start_argv = list(start_argv or [])
        self.stop_argv = list(stop_argv or [])
        self.idle_s = idle_s  # None: never stop it
        self._clock, self._sleep = clock, sleep
        self._spawn, self._run_stop = spawn, run_stop
        self.wake_timeout_s, self.poll_s = wake_timeout_s, poll_s
        self._lock = threading.Lock()  # held by whoever is waking OR stopping the engine
        self._state = threading.Lock()  # guards the counters below
        self.waking = False
        self._stopping = False
        self.started_by_us = False
        self._proc = None
        self.active = 0
        self.last_used = clock()
        self.starts = 0  # how many times the start command ran (tests and the status screen)
        self._timer: threading.Thread | None = None
        self._stop_timer = threading.Event()
        self._poke = threading.Event()
        self._early_lock = threading.Lock()
        self._early = False  # build 61: an early wake (a page opened or someone is typing) is in flight
        self._wake_began: float | None = None
        self.last_wake_s: float | None = None  # how long the last full load took (the "about N s" on the page)
        # An engine can answer the probe long before its weights are loaded (Basalt: about 1 s after it starts, a full
        # load takes minutes). When set, `ready_check()` must really succeed (a tiny completion) before an early wake
        # reports "ready".
        self.ready_check = None
        self._loaded = False

    def probe(self) -> bool:
        return bool(self._probe())

    def set_idle(self, idle_s: float | None) -> None:
        """Change the idle time while running. The timer thread looks again right away."""
        with self._state:
            self.idle_s = idle_s
        self._poke.set()

    # ---- early wake (build 61) ---------------------------------------------------------------------------------
    def wake_early(self) -> dict:
        """Start waking the engine in the background if it is asleep: the same wake the first request triggers, ahead of
        the request. At most one early wake runs at a time. It counts as a short use (begin, then end), so the idle
        timer starts from the moment the engine is up and the engine sleeps on its normal timer when nobody asks for it.
        Returns `info()`. Never raises."""
        if not self.start_argv:
            return self.info()
        with self._early_lock:
            if self._early or self.waking or (self._probe() and (self.ready_check is None or self._loaded)):
                return self.info()
            self._early = True
        threading.Thread(target=self._early_run, daemon=True, name="early-wake").start()
        return self.info(waking=True)

    def _early_run(self) -> None:
        began = self._clock()
        self._wake_began = began
        try:
            self.begin(None)  # counted as active from here, so the idle stop cannot take the engine under the check
            try:
                if self.ready_check is not None:
                    deadline = self._clock() + self.wake_timeout_s
                    while not self._loaded:
                        try:
                            ok = bool(self.ready_check())
                        except Exception:
                            ok = False
                        if ok:
                            self._loaded = True
                            self.last_wake_s = self._clock() - began
                            break
                        if self._clock() > deadline:
                            break
                        self._sleep(self.poll_s)
            finally:
                self.end()
        except Exception:
            pass  # the page asks again when the person types; a real request reports the error itself
        finally:
            self._wake_began = None
            with self._early_lock:
                self._early = False

    def info(self, waking: bool = False) -> dict:
        """State for a page: {state, eta_s}. Reading it never wakes the engine and never counts as use."""
        up = self._probe() and (self.ready_check is None or self._loaded)  # answering is not loaded (see ready_check)
        state = "waking" if (waking or self.waking or self._early) else ("ready" if up else "off")
        eta = 0.0
        if state == "waking":
            typical = self.last_wake_s or 240.0
            began = self._wake_began
            elapsed = (self._clock() - began) if began is not None else 0.0
            eta = max(5.0, typical - elapsed)
        return {"state": state, "eta_s": round(eta)}

    # ---- status ----------------------------------------------------------------------------------------------
    def state(self) -> str:
        if self.waking:
            return "waking"
        return "ready" if self._probe() else "off"

    # ---- per request -----------------------------------------------------------------------------------------
    def begin(self, keepalive=None) -> None:
        """Make sure the engine answers, then count this request as active. `keepalive()` is called
        about once a second while waiting (it writes an SSE comment; an OSError from it, meaning the
        caller went away, stops the wait and leaves the engine to the idle timer).

        The request is counted BEFORE the engine is checked, so an idle stop that has not yet decided
        sees it; a stop that already decided is waited out and the engine is woken again."""
        with self._state:
            self.active += 1
            self.last_used = self._clock()
            stopping = self._stopping
        try:
            if stopping:
                self._hold(keepalive, self._clock() + self.wake_timeout_s)
                self._lock.release()
            if not self._probe():
                self._wake(keepalive)
        except BaseException:
            with self._state:
                self.active = max(0, self.active - 1)
            raise
        with self._state:
            self.last_used = self._clock()

    def end(self) -> None:
        with self._state:
            self.active = max(0, self.active - 1)
            self.last_used = self._clock()

    def hold(self):
        """Build 62: keep the engine up for as long as a run is active, including the minutes a run waits on the user's
        approval between two model calls (the idle timer only knew about calls in flight). Does not wake anything. Returns
        a function that lets go; calling it twice is the same as once. The idle clock starts again from that moment."""
        with self._state:
            self.active += 1
            self.last_used = self._clock()
        done = threading.Event()

        def release() -> None:
            if done.is_set():
                return
            done.set()
            self.end()
        return release

    def _hold(self, keepalive, deadline: float) -> None:
        """Take the wake/stop lock, waiting with keepalives while someone else has it."""
        while not self._lock.acquire(timeout=0.05):
            if keepalive:
                keepalive()
            if self._clock() > deadline:
                raise WakeError("The model took too long to start.")
            self._sleep(self.poll_s)

    def _wake(self, keepalive) -> None:
        if not self.start_argv:
            raise WakeError("The model is not running on this computer.")
        deadline = self._clock() + self.wake_timeout_s
        self._hold(keepalive, deadline)  # someone else is waking it: wait with them
        try:
            if self._probe():
                return
            self.waking = True
            self._loaded = False
            if self._wake_began is None:
                self._wake_began = self._clock()
            try:
                proc = self._spawn(self.start_argv)
            except OSError:
                raise WakeError("The start command could not run on this computer.") from None
            self._proc = proc
            self.starts += 1
            while True:
                up, alive = self._probe(), _alive(proc)
                if up:
                    with self._state:
                        # Ours only if the process we started is still running; if it already exited,
                        # the engine that answers belongs to someone else and is never stopped by us.
                        self.started_by_us = alive
                        self.last_used = self._clock()
                    if not alive:
                        self._proc = None
                    return
                if not alive:
                    self._proc = None
                    raise WakeError("The start command ended before the model came up.")
                if self._clock() > deadline:
                    raise WakeError("The model took too long to start.")
                if keepalive:
                    keepalive()
                self._sleep(self.poll_s)
        finally:
            self.waking = False
            self._lock.release()

    # ---- idle stop ---------------------------------------------------------------------------------------------
    def tick(self) -> bool:
        """Stop the engine if this module started it and it has been idle long enough. True if it stopped.

        The decision and the stop happen under the wake/stop lock, and a request that begins after
        the decision waits for the stop to finish (see begin), so the engine is never stopped under
        a request."""
        if not self._lock.acquire(blocking=False):
            return False  # it is being woken or stopped right now
        try:
            with self._state:
                due = (self.idle_s is not None and self.started_by_us and self.active == 0 and not self.waking
                       and self._clock() - self.last_used >= self.idle_s)
                if not due:
                    return False
                self.started_by_us = False
                self._stopping = True
            try:
                self._stop_engine()
            finally:
                with self._state:
                    self._stopping = False
            return True
        finally:
            self._lock.release()

    def stop_now(self) -> bool:
        """Build 46 (the model broker's swap): stop the engine right now if this module started it and no request is
        running. True when it is stopped (or was never started by us, so there is nothing of ours to free). The
        next request wakes it again through `begin`."""
        if not self._lock.acquire(timeout=5.0):
            return False
        try:
            with self._state:
                if self.active or self.waking:
                    return False
                if not self.started_by_us:
                    return True
                self.started_by_us = False
                self._stopping = True
            try:
                self._stop_engine()
            finally:
                with self._state:
                    self._stopping = False
            return True
        finally:
            self._lock.release()

    def _stop_engine(self) -> None:
        try:
            if self.stop_argv:
                self._run_stop(self.stop_argv)
            elif self._proc is not None:
                self._proc.terminate()
        except Exception:
            pass  # a stop that fails is the owner's to see on the host; the share carries on
        self._proc = None
        self._loaded = False

    def start_timer(self, every_s: float = 10.0) -> None:
        if self._timer is not None:
            return

        def loop():
            while not self._stop_timer.is_set():
                self._poke.wait(every_s)
                self._poke.clear()
                if self._stop_timer.is_set():
                    break
                self.tick()
        self._timer = threading.Thread(target=loop, daemon=True, name="share-idle")
        self._timer.start()

    def close(self) -> None:
        self._stop_timer.set()
        self._poke.set()
        with self._state:
            ours = self.started_by_us
            self.started_by_us = False
        if ours:
            self._stop_engine()
