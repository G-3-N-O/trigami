"""The system-wide Pause key for Eyes (ARCHITECTURE 1.28): Pause/Break, registered only while Eyes is on, so it
works while the user is in the window being watched. It only listens for that one key (RegisterHotKey); it reads
no other key and sends none. Where Windows refuses the key, `start` returns False and the panel says the key
works inside Trigami only."""

from __future__ import annotations

import sys
import threading
from typing import Callable

VK_PAUSE = 0x13
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


class PauseKey:
    def __init__(self, on_press: Callable[[], None]) -> None:
        self.on_press = on_press
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._ready = threading.Event()
        self._ok = False

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="eyes-pause-key", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self._ok

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        self._tid = kernel32.GetCurrentThreadId()
        self._ok = bool(user32.RegisterHotKey(None, 0x4559, MOD_NOREPEAT, VK_PAUSE))
        self._ready.set()
        if not self._ok:
            return
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    try:
                        self.on_press()
                    except Exception:
                        pass
        finally:
            user32.UnregisterHotKey(None, 0x4559)

    def stop(self) -> None:
        if sys.platform != "win32" or not self._tid or not self._ok:
            return
        import ctypes
        ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(2.0)
        self._tid, self._ok = 0, False
