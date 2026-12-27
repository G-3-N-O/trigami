"""Notice a waiting Windows admin prompt (build 38a).

When a command asks Windows for administrator rights, Windows shows a prompt on a separate "secure desktop" and the
command waits until somebody answers it. On a PC nobody is watching, that is a silent hang. The prompt is drawn by a
program called consent.exe in the user's session, so seeing consent.exe in OUR session means a prompt is waiting.

  prompt_open(lister, session_of_me)  -> True when consent.exe runs in this session (injectable for tests).
  PromptWatcher(...)                  -> a thread that polls while a command runs; after `delay_s` of seeing the prompt it
                                         calls `on_prompt` once (it may block on a card the person answers) and keeps
                                         `waiting` true until the prompt is gone.
  running_elevated()                  -> True when this process itself has an administrator token (it never should).

ctypes only (no new dependency). Off Windows every function says "no prompt".
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Callable

PROMPT_PROGRAM = "consent.exe"
DELAY_S = 2.0
POLL_S = 0.5

# What the person (or the phone) picks on the alert card. These strings are also the card's choice ids.
CHOICE_PC = "pc"        # "Approve at the PC": keep waiting while the person answers the Windows prompt
CHOICE_USER = "user"    # "Install just for me instead"
CHOICE_SKIP = "skip"    # "Skip"
WAITING_TEXT = "Waiting for a Windows admin prompt"


# ---- process lists ------------------------------------------------------------------------------------------------
def _list_processes_windows() -> list[tuple[str, int, int | None]]:
    """(exe name, pid, session id) for every process. The session id comes from the process snapshot's owner session
    through WTSEnumerateProcesses, which does not open the process: consent.exe runs as SYSTEM and cannot be opened from a
    normal (medium integrity) program."""
    import ctypes
    from ctypes import wintypes as w

    class WTS_PROCESS_INFOW(ctypes.Structure):
        _fields_ = [("SessionId", w.DWORD), ("ProcessId", w.DWORD), ("pProcessName", w.LPWSTR), ("pUserSid", ctypes.c_void_p)]

    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    wts.WTSEnumerateProcessesW.argtypes = [w.HANDLE, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.POINTER(WTS_PROCESS_INFOW)),
                                           ctypes.POINTER(w.DWORD)]
    wts.WTSEnumerateProcessesW.restype = w.BOOL
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    base = ctypes.POINTER(WTS_PROCESS_INFOW)()
    count = w.DWORD(0)
    if not wts.WTSEnumerateProcessesW(None, 0, 1, ctypes.byref(base), ctypes.byref(count)):
        return []
    try:
        return [(str(base[i].pProcessName or ""), int(base[i].ProcessId), int(base[i].SessionId)) for i in range(count.value)]
    finally:
        wts.WTSFreeMemory(base)


def my_session_id() -> int | None:
    if sys.platform != "win32":
        return None
    import ctypes
    sid = ctypes.c_ulong(0)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not k32.ProcessIdToSessionId(k32.GetCurrentProcessId(), ctypes.byref(sid)):
        return None
    return int(sid.value)


def prompt_open(lister: Callable[[], list] | None = None, session: int | None = None) -> bool:
    """True when consent.exe is running in `session` (default: this process's session). Never raises."""
    try:
        if lister is None:
            if sys.platform != "win32":
                return False
            lister = _list_processes_windows
        mine = session if session is not None else my_session_id()
        if mine is None:
            return False
        for name, _pid, sess in lister():
            if str(name).lower() == PROMPT_PROGRAM and sess == mine:
                return True
    except Exception:
        return False
    return False


def running_elevated(checker: Callable[[], bool] | None = None) -> bool:
    """True when this process has an elevated (administrator) token. Trigami must never run like that."""
    if checker is not None:
        try:
            return bool(checker())
        except Exception:
            return False
    return elevation() is True


def elevation() -> bool | None:
    """Like running_elevated, but None when Windows did not say (build 126: then the administrator box asks)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes as w
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32.GetCurrentProcess.restype = w.HANDLE
        adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
        adv.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
        tok = w.HANDLE()
        if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
            return None
        try:
            elev = w.DWORD(0)
            got = w.DWORD(0)
            # TokenElevation = 20
            if not adv.GetTokenInformation(tok, 20, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(got)):
                return None
            return bool(elev.value)
        finally:
            k32.CloseHandle(tok)
    except Exception:
        return None


ELEVATED_WARNING = "Trigami is running as administrator; close it and start it normally."


# ---- the watcher --------------------------------------------------------------------------------------------------
class PromptWatcher:
    """Use as a context manager around one running command.

    `on_prompt()` is called once, on the watcher's thread, after the prompt has been open for `delay_s`; it returns one of
    the CHOICE_* strings (or "" for no answer). CHOICE_USER and CHOICE_SKIP call `cancel()` (kill the command) and set
    `decision`; CHOICE_PC and "" keep waiting. `waiting` is true while a prompt is open, and `on_wait(True/False)` is told
    when that changes (for the "waiting for a Windows admin prompt" line). `gone()` lets a card still open close itself
    when the prompt disappears."""

    def __init__(self, on_prompt: Callable[[Callable[[], bool]], str] | None, cancel: Callable[[], object],
                 *, on_wait: Callable[[bool], object] | None = None, lister: Callable[[], list] | None = None,
                 session: int | None = None, delay_s: float = DELAY_S, poll_s: float = POLL_S,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], object] | None = None) -> None:
        self.on_prompt = on_prompt
        self.cancel = cancel
        self.on_wait = on_wait
        self.lister = lister
        self.session = session
        self.delay_s = delay_s
        self.poll_s = poll_s
        self.clock = clock
        self.stop = threading.Event()
        self._sleep = sleep or self.stop.wait
        self.decision = ""
        self.waiting = False
        self.alerted = False
        self._thread: threading.Thread | None = None

    def _open(self) -> bool:
        return prompt_open(self.lister, self.session)

    def _set_waiting(self, on: bool) -> None:
        if on != self.waiting:
            self.waiting = on
            if self.on_wait is not None:
                try:
                    self.on_wait(on)
                except Exception:
                    pass

    def run(self) -> None:
        """The polling loop (a thread target; tests call `step` instead)."""
        seen_at: float | None = None
        while not self.stop.is_set():
            seen_at = self.step(seen_at)
            self._sleep(self.poll_s)

    def step(self, seen_at: float | None) -> float | None:
        """One poll. `seen_at` is when the prompt was first seen (None: not open). Returns the new value."""
        if not self._open():
            self._set_waiting(False)
            self.alerted = False  # a later prompt in the same command is a new alert
            return None
        now = self.clock()
        if seen_at is None:
            seen_at = now
        if now - seen_at >= self.delay_s:
            self._set_waiting(True)
            if not self.alerted:
                self.alerted = True
                self._alert()
        return seen_at

    def _alert(self) -> None:
        if self.on_prompt is None:
            return
        try:
            choice = self.on_prompt(self._still_open)
        except Exception:
            choice = ""
        if choice in (CHOICE_USER, CHOICE_SKIP):
            self.decision = choice
            try:
                self.cancel()
            except Exception:
                pass

    def _still_open(self) -> bool:
        return (not self.stop.is_set()) and self._open()

    def __enter__(self) -> "PromptWatcher":  # noqa: D105
        if sys.platform == "win32" or self.lister is not None:
            self._thread = threading.Thread(target=self.run, name="trigami-uacwatch", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop.set()
        if self.waiting:
            self._set_waiting(False)
        if self._thread is not None:
            self._thread.join(2)


class _NoWatch:
    """Stands in for a PromptWatcher when nobody could answer an alert (or off Windows): does nothing."""
    decision = ""
    waiting = False

    def __enter__(self) -> "_NoWatch":
        return self

    def __exit__(self, *exc) -> None:
        return None


NO_WATCH = _NoWatch()
