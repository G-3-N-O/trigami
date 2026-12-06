"""Desktop control: the ONLY file in Trigami that sends keyboard or mouse input (design note section 6, rule D-B1).

`Inputs` is the interface the session talks to; `WinInputs` is the real one (user32 through ctypes). Tests use a fake with the same
methods. Nothing here decides whether an event is allowed: the session runs the guard before every call, and keys that go down always
come back up (`release_all`).

Names of the old input calls (the mouse and keyboard event functions, hooks, posting messages to another program's window) are never
used. The clipboard is never touched.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes as w

_VK = {"enter": 0x0D, "tab": 0x09, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
       "space": 0x20, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27}
_VK.update({f"f{i}": 0x6F + i for i in range(1, 13)})
_MOD_VK = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10}
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0002, 0x0004
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_WHEEL, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x0008, 0x0010, 0x0800, 0x8000, 0x4000


class Inputs:
    """The interface. Every method returns True when Windows accepted all of the events."""

    def move(self, x: int, y: int) -> bool: raise NotImplementedError
    def click(self, x: int, y: int, button: str = "left", double: bool = False) -> bool: raise NotImplementedError
    def wheel(self, x: int, y: int, clicks: int) -> bool: raise NotImplementedError
    def type_chars(self, text: str) -> bool: raise NotImplementedError          # one batch of at most 5 characters
    def press(self, mods: tuple, key: str) -> bool: raise NotImplementedError   # a key or chord, key-ups always sent
    def release_all(self) -> None: raise NotImplementedError


class WinInputs(Inputs):
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("not available on this system")
        self._u = ctypes.WinDLL("user32", use_last_error=True)
        self._build_types()

    def _build_types(self) -> None:
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD), ("dwFlags", w.DWORD), ("time", w.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD), ("time", w.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", w.DWORD), ("u", _U)]

        self._MI, self._KI, self._IN = MOUSEINPUT, KEYBDINPUT, INPUT
        self._u.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self._u.SendInput.restype = w.UINT
        self._down: set[int] = set()

    def _send(self, items) -> bool:
        arr = (self._IN * len(items))(*items)
        return int(self._u.SendInput(len(items), arr, ctypes.sizeof(self._IN))) == len(items)

    def _key(self, vk: int = 0, scan: int = 0, flags: int = 0):
        i = self._IN(type=1)
        i.u.ki = self._KI(vk, scan, flags, 0, 0)
        return i

    def _mouse(self, dx: int, dy: int, data: int, flags: int):
        i = self._IN(type=0)
        i.u.mi = self._MI(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
        return i

    def _abs(self, x: int, y: int) -> tuple[int, int]:
        vx, vy = self._u.GetSystemMetrics(76), self._u.GetSystemMetrics(77)
        vw, vh = max(1, self._u.GetSystemMetrics(78)), max(1, self._u.GetSystemMetrics(79))
        return int((x - vx) * 65535 / max(1, vw - 1)), int((y - vy) * 65535 / max(1, vh - 1))

    def move(self, x: int, y: int) -> bool:
        ax, ay = self._abs(x, y)
        return self._send([self._mouse(ax, ay, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)])

    def click(self, x: int, y: int, button: str = "left", double: bool = False) -> bool:
        if not self.move(x, y):
            return False
        down, up = (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if button == "right" else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
        items = [self._mouse(0, 0, 0, down), self._mouse(0, 0, 0, up)] * (2 if double else 1)
        return self._send(items)

    def wheel(self, x: int, y: int, clicks: int) -> bool:
        return self.move(x, y) and self._send([self._mouse(0, 0, int(clicks) * 120, MOUSEEVENTF_WHEEL)])

    def type_chars(self, text: str) -> bool:
        items = []
        for ch in text:
            data = ch.encode("utf-16-le")
            for k in range(0, len(data), 2):
                code = data[k] | (data[k + 1] << 8)
                items.append(self._key(0, code, KEYEVENTF_UNICODE))
                items.append(self._key(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        return self._send(items) if items else True

    def press(self, mods: tuple, key: str) -> bool:
        vks = [_MOD_VK[m] for m in mods]
        main = _VK.get(key)
        if main is None:
            if len(key) != 1:
                return False
            scan = int(self._u.VkKeyScanW(ord(key))) & 0xFFFF
            if scan == 0xFFFF:
                return False
            main = scan & 0xFF
        ok = True
        try:
            for vk in vks:
                self._down.add(vk)
                ok = self._send([self._key(vk)]) and ok
            self._down.add(main)
            ok = self._send([self._key(main)]) and ok
        finally:
            ok = self._release_keys([main] + vks[::-1]) and ok
        return ok

    def _release_keys(self, vks) -> bool:
        ok = True
        for vk in vks:
            ok = self._send([self._key(vk, 0, KEYEVENTF_KEYUP)]) and ok
            self._down.discard(vk)
        return ok

    def release_all(self) -> None:
        try:
            self._release_keys(list(self._down) + [0x10, 0x11, 0x12])
        except Exception:  # noqa: BLE001
            pass
