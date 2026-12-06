"""The Clip hotkey: parsing the text the user types ("Win+Alt+S") and the system-wide registration of it.
It only receives the one registered combination (RegisterHotKey on its own thread with its own message loop);
it reads no other key press and produces none. Same pattern as trigami/eyes/hotkey.py."""

from __future__ import annotations

import sys
import threading
from typing import Callable

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
ERROR_HOTKEY_ALREADY_REGISTERED = 1409
HOTKEY_ID = 0x434C
DEFAULT_HOTKEY = "Win+Alt+S"

_MODS = {"win": MOD_WIN, "windows": MOD_WIN, "super": MOD_WIN, "alt": MOD_ALT, "ctrl": MOD_CONTROL,
         "control": MOD_CONTROL, "shift": MOD_SHIFT}
_NAMES = {MOD_CONTROL: "Ctrl", MOD_ALT: "Alt", MOD_SHIFT: "Shift", MOD_WIN: "Win"}
_NAMED_KEYS = {"space": 0x20, "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
               "pause": 0x13, "scrolllock": 0x91}


def parse_hotkey(text: str) -> tuple[int, int, str]:
    """(modifier flags, virtual key code, normalized text). Raises ValueError with a plain sentence."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Type a shortcut such as Win+Alt+S.")
    parts = [p.strip() for p in text.replace(" ", "").split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError("A shortcut needs at least one modifier (Win, Alt or Ctrl) and a key, such as Win+Alt+S. "
                         "A plain key would stop you from typing it.")
    mods, key = 0, parts[-1]
    for p in parts[:-1]:
        flag = _MODS.get(p.lower())
        if flag is None:
            raise ValueError(f"'{p}' is not a modifier. Use Win, Alt, Ctrl or Shift.")
        if mods & flag:
            raise ValueError(f"'{p}' is listed twice.")
        mods |= flag
    if key.lower() in _MODS:
        raise ValueError("The last part must be a key, such as S or F9.")
    if len(key) == 1 and key.isalnum() and key.isascii():
        vk, shown = ord(key.upper()), key.upper()
    elif key.upper().startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk, shown = 0x70 + int(key[1:]) - 1, "F" + str(int(key[1:]))
    elif key.lower() in _NAMED_KEYS:
        vk, shown = _NAMED_KEYS[key.lower()], key.capitalize()
    else:
        raise ValueError(f"'{key}' is not a key this shortcut can use. Try a letter, a digit or F1 to F24.")
    if not mods & (MOD_WIN | MOD_ALT | MOD_CONTROL):
        raise ValueError("Add Win, Alt or Ctrl. Shift plus a key is what you type with.")
    if mods == (MOD_WIN | MOD_SHIFT) and vk == ord("S"):
        raise ValueError("Win+Shift+S belongs to the Snipping Tool. Choose another shortcut; Win+Alt+S is free.")
    name = "+".join(_NAMES[m] for m in (MOD_WIN, MOD_CONTROL, MOD_ALT, MOD_SHIFT) if mods & m)
    return mods, vk, f"{name}+{shown}"


class ClipKey:
    """Registers the shortcut while the Clip feature is on. `start` returns (ok, plain reason)."""

    def __init__(self, on_press: Callable[[], None]) -> None:
        self.on_press = on_press
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._ready = threading.Event()
        self._ok = False
        self._why = ""

    def start(self, hotkey: str) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "The Clip shortcut works on Windows only for now."
        try:
            mods, vk, shown = parse_hotkey(hotkey)
        except ValueError as e:
            return False, str(e)
        self.stop()
        self._ready.clear()
        self._ok, self._why = False, ""
        self._thread = threading.Thread(target=self._run, args=(mods, vk, shown), name="clip-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(3.0)
        return self._ok, self._why

    def _run(self, mods: int, vk: int, shown: str) -> None:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # makes this thread's message queue exist
        self._tid = kernel32.GetCurrentThreadId()
        self._ok = bool(user32.RegisterHotKey(None, HOTKEY_ID, mods | MOD_NOREPEAT, vk))
        if not self._ok:
            err = ctypes.get_last_error()
            self._why = (f"Windows says another program already uses {shown}. Choose a different shortcut."
                         if err == ERROR_HOTKEY_ALREADY_REGISTERED
                         else f"Windows would not register {shown} (error {err}). Choose a different shortcut.")
        self._ready.set()
        if not self._ok:
            return
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    try:
                        self.on_press()
                    except Exception:
                        pass
        finally:
            user32.UnregisterHotKey(None, HOTKEY_ID)

    def stop(self) -> None:
        t, tid = self._thread, self._tid
        self._thread, self._tid, self._ok = None, 0, False
        if sys.platform != "win32" or t is None or not tid:
            return
        import ctypes
        for _ in range(20):
            if ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0) or not t.is_alive():
                break
            t.join(0.05)
        t.join(2.0)
