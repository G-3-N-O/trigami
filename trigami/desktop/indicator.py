"""Desktop control: the always-on-top bar and the stop hotkey (design note section 6, rules D-V1 and D-V2).

`Indicator` is the interface the session uses; `WinIndicator` is the real one (a small topmost tool window on its own thread with its own
message loop, plus `RegisterHotKey`). The session polls `stop_requested()` between every two input events, so a stop never waits for a
window message to be noticed. `make_indicator` is the one factory; tests patch it.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes as w

HOTKEY_ID = 0x5444  # not the Pause key id Eyes holds (0x4559)
_VK = {"ctrl+alt+esc": 0x1B, "ctrl+alt+pause": 0x13, "ctrl+alt+f12": 0x7B}
LABEL = {"ctrl+alt+esc": "Ctrl+Alt+Esc", "ctrl+alt+pause": "Ctrl+Alt+Pause", "ctrl+alt+f12": "Ctrl+Alt+F12"}


class Indicator:
    """What the session needs from the bar."""

    def start(self) -> str: raise NotImplementedError     # "" on success, otherwise a plain-words reason
    def alive(self) -> bool: raise NotImplementedError    # the bar exists and is on top
    def stop_requested(self) -> bool: raise NotImplementedError
    def close(self) -> None: raise NotImplementedError


class WinIndicator(Indicator):
    def __init__(self, chord: str = "ctrl+alt+esc") -> None:
        self.chord = chord if chord in _VK else "ctrl+alt+esc"
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error = ""
        self._hwnd = 0
        self._tid = 0
        self._thread: threading.Thread | None = None
        self._closing = False

    def start(self) -> str:
        if sys.platform != "win32":
            return "Computer control is not available on this system yet."
        self._thread = threading.Thread(target=self._run, name="desktop-bar", daemon=True)
        self._thread.start()
        if not self._ready.wait(5.0):
            return "The control bar could not be shown, so nothing was done."
        return self._error

    def alive(self) -> bool:
        return bool(self._hwnd) and not self._closing and bool(self._thread and self._thread.is_alive())

    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def close(self) -> None:
        self._closing = True
        if self._tid and sys.platform == "win32":
            try:
                ctypes.WinDLL("user32").PostThreadMessageW(self._tid, 0x0012, 0, 0)  # WM_QUIT to this bar's own thread: ends its loop
            except Exception:  # noqa: BLE001
                pass
        if self._thread is not None:
            self._thread.join(2.0)

    # ---- the window thread ----------------------------------------------------------------------------------------------------------------
    def _run(self) -> None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        g = ctypes.WinDLL("gdi32")
        k = ctypes.WinDLL("kernel32")
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

        class WNDCLASS(ctypes.Structure):
            _fields_ = [("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE),
                        ("hIcon", w.HICON), ("hCursor", w.HANDLE), ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR)]

        class PAINT(ctypes.Structure):
            _fields_ = [("hdc", w.HDC), ("fErase", w.BOOL), ("rcPaint", w.RECT), ("fRestore", w.BOOL), ("fIncUpdate", w.BOOL), ("rgb", ctypes.c_byte * 32)]

        u.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.CreateWindowExW.restype = w.HWND
        u.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HANDLE, w.HINSTANCE, ctypes.c_void_p]
        u.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
        text = f"Trigami is controlling this computer.   Press {LABEL[self.chord]} to stop.   "
        width, height = 640, 34
        stop_btn = (width - 76, 5, width - 8, height - 5)
        me = self

        def proc(hwnd, msg, wp, lp):
            if msg == 0x0312:  # WM_HOTKEY
                me._stop.set()
                return 0
            if msg == 0x0202:  # WM_LBUTTONUP: the Stop button
                x, y = lp & 0xFFFF, (lp >> 16) & 0xFFFF
                if stop_btn[0] <= x <= stop_btn[2] and stop_btn[1] <= y <= stop_btn[3]:
                    me._stop.set()
                return 0
            if msg == 0x0113:  # WM_TIMER: stay on top, also over full-screen programs
                u.SetWindowPos(hwnd, w.HWND(-1), 0, 0, 0, 0, 0x0010 | 0x0001 | 0x0002 | 0x0040)  # NOACTIVATE|NOSIZE|NOMOVE|SHOWWINDOW
                return 0
            if msg == 0x000F:  # WM_PAINT
                ps = PAINT()
                hdc = u.BeginPaint(hwnd, ctypes.byref(ps))
                brush = g.CreateSolidBrush(0x00202090)  # BGR: a strong red
                u.FillRect(hdc, ctypes.byref(w.RECT(0, 0, width, height)), brush)
                g.DeleteObject(brush)
                g.SetBkMode(hdc, 1)
                g.SetTextColor(hdc, 0x00FFFFFF)
                u.DrawTextW(hdc, text, -1, ctypes.byref(w.RECT(10, 0, stop_btn[0] - 6, height)), 0x0004 | 0x0020 | 0x8000)  # VCENTER|SINGLELINE|NOPREFIX
                white = g.CreateSolidBrush(0x00FFFFFF)
                u.FillRect(hdc, ctypes.byref(w.RECT(*stop_btn)), white)
                g.DeleteObject(white)
                g.SetTextColor(hdc, 0x00202090)
                u.DrawTextW(hdc, "Stop", -1, ctypes.byref(w.RECT(*stop_btn)), 0x0001 | 0x0004 | 0x0020)
                u.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == 0x0010:  # WM_CLOSE
                u.DestroyWindow(hwnd)
                return 0
            if msg == 0x0002:  # WM_DESTROY
                u.PostQuitMessage(0)
                return 0
            return u.DefWindowProcW(hwnd, msg, wp, lp)

        cb = WNDPROC(proc)
        hinst = k.GetModuleHandleW(None)
        wc = WNDCLASS()
        wc.lpfnWndProc, wc.hInstance, wc.lpszClassName, wc.hCursor = cb, hinst, "TrigamiDesktopBar", u.LoadCursorW(None, 32512)
        u.RegisterClassW(ctypes.byref(wc))
        cx = u.GetSystemMetrics(0)
        hwnd = u.CreateWindowExW(0x00000008 | 0x00000080 | 0x08000000, "TrigamiDesktopBar", "Trigami desktop control", 0x80000000,  # TOPMOST|TOOLWINDOW|NOACTIVATE, WS_POPUP
                                 max(0, (cx - width) // 2), 0, width, height, None, None, hinst, None)
        if not hwnd:
            self._error = "The control bar could not be shown, so nothing was done."
            self._ready.set()
            return
        mods = 0x0001 | 0x0002 | 0x4000  # ALT | CONTROL | NOREPEAT
        if not u.RegisterHotKey(hwnd, HOTKEY_ID, mods, _VK[self.chord]):
            self._error = f"Windows would not let Trigami use {LABEL[self.chord]} as the stop key. Pick another stop key in Settings."
            u.DestroyWindow(hwnd)
            self._ready.set()
            return
        self._hwnd = int(hwnd)
        self._tid = int(k.GetCurrentThreadId())
        u.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        u.SetTimer(hwnd, 1, 1000, None)
        self._ready.set()
        msg = w.MSG()
        try:
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                u.UnregisterHotKey(hwnd, HOTKEY_ID)
                u.DestroyWindow(hwnd)
            except Exception:  # noqa: BLE001
                pass
            self._hwnd = 0
            self._tid = 0


def make_indicator(chord: str = "ctrl+alt+esc") -> Indicator | None:
    """The one factory for the real bar. Tests patch this."""
    if sys.platform != "win32":
        return None
    return WinIndicator(chord)
