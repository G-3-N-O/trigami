"""Screen and window capture (ARCHITECTURE 1.28). The interface is `Capturer`; tests pass a fake. The Windows
implementation uses ctypes and GDI only (no extra package, so it works in the single-exe build, 1.10). It looks:
it reads window titles and process names, copies pixels and finds password edit boxes. It sends no input of any
kind (a test scans this package for the calls that would)."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Protocol

from .frames import Frame, Rect
from .privacy import WindowInfo

MAX_WIDTH = 1280


@dataclass(frozen=True)
class Target:
    kind: str  # "screen" or "window"
    hwnd: int = 0


@dataclass
class Grab:
    frame: Frame
    origin: tuple[int, int] = (0, 0)  # screen pixels of the frame's top-left corner
    scale: float = 1.0                # frame pixels per screen pixel


class Capturer(Protocol):
    def windows(self) -> list[WindowInfo]: ...          # visible, titled top-level windows (for the picker)
    def scan_windows(self) -> list[WindowInfo]: ...     # every visible, not minimized top-level window (privacy check)
    def foreground(self) -> WindowInfo | None: ...
    def grab(self, target: Target) -> Grab | None: ...
    def password_rects(self, grab: Grab, target: Target) -> list[Rect]: ...   # in frame pixels
    def window_rects(self, grab: Grab, pid: int) -> list[Rect]: ...           # a process's windows, in frame pixels


def availability() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "Eyes is not available on this system yet. It works on Windows for now."
    return True, ""


def make_capturer() -> Capturer | None:
    ok, _why = availability()
    return WindowsCapturer() if ok else None


def scaled(w: int, h: int, max_w: int = MAX_WIDTH) -> tuple[int, int]:
    if w <= max_w:
        return w, h
    return max_w, max(1, round(h * max_w / w))


def to_frame_rects(rects: list[tuple[int, int, int, int]], origin: tuple[int, int], scale: float) -> list[Rect]:
    ox, oy = origin
    return [(int((l - ox) * scale), int((t - oy) * scale), int((r - ox) * scale) + 1, int((b - oy) * scale) + 1)
            for l, t, r, b in rects]


if sys.platform == "win32":
    import contextlib
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        _dwm = ctypes.WinDLL("dwmapi")
    except OSError:  # pragma: no cover
        _dwm = None

    SRCCOPY, CAPTUREBLT, HALFTONE = 0x00CC0020, 0x40000000, 4
    PW_RENDERFULLCONTENT = 2
    ES_PASSWORD = 0x0020
    GWL_STYLE = -16
    DWMWA_CLOAKED = 14
    WS_EX_TOOLWINDOW, GWL_EXSTYLE = 0x80, -20

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    for _fn, _res, _args in (
        (_user32.GetDC, wintypes.HDC, [wintypes.HWND]),
        (_user32.ReleaseDC, ctypes.c_int, [wintypes.HWND, wintypes.HDC]),
        (_user32.GetWindowRect, wintypes.BOOL, [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]),
        (_user32.PrintWindow, wintypes.BOOL, [wintypes.HWND, wintypes.HDC, wintypes.UINT]),
        (_user32.IsWindowVisible, wintypes.BOOL, [wintypes.HWND]),
        (_user32.IsIconic, wintypes.BOOL, [wintypes.HWND]),
        (_user32.IsWindow, wintypes.BOOL, [wintypes.HWND]),
        (_user32.GetForegroundWindow, wintypes.HWND, []),
        (_user32.GetWindowTextW, ctypes.c_int, [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]),
        (_user32.GetClassNameW, ctypes.c_int, [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]),
        (_user32.GetWindowThreadProcessId, wintypes.DWORD, [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]),
        (_user32.GetWindowLongW, wintypes.LONG, [wintypes.HWND, ctypes.c_int]),
        (_user32.EnumWindows, wintypes.BOOL, [_WNDENUMPROC, wintypes.LPARAM]),
        (_user32.EnumChildWindows, wintypes.BOOL, [wintypes.HWND, _WNDENUMPROC, wintypes.LPARAM]),
        (_gdi32.CreateCompatibleDC, wintypes.HDC, [wintypes.HDC]),
        (_gdi32.CreateCompatibleBitmap, wintypes.HBITMAP, [wintypes.HDC, ctypes.c_int, ctypes.c_int]),
        (_gdi32.SelectObject, wintypes.HGDIOBJ, [wintypes.HDC, wintypes.HGDIOBJ]),
        (_gdi32.DeleteObject, wintypes.BOOL, [wintypes.HGDIOBJ]),
        (_gdi32.DeleteDC, wintypes.BOOL, [wintypes.HDC]),
        (_gdi32.SetStretchBltMode, ctypes.c_int, [wintypes.HDC, ctypes.c_int]),
        (_gdi32.StretchBlt, wintypes.BOOL, [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            wintypes.DWORD]),
        (_gdi32.GetDIBits, ctypes.c_int, [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                          ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT]),
        (_kernel32.OpenProcess, wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
        (_kernel32.CloseHandle, wintypes.BOOL, [wintypes.HANDLE]),
        (_kernel32.QueryFullProcessImageNameW, wintypes.BOOL, [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                               ctypes.POINTER(wintypes.DWORD)]),
    ):
        _fn.restype, _fn.argtypes = _res, _args

    @contextlib.contextmanager
    def _dpi_aware():
        """Per-monitor DPI awareness for the calling thread, so rectangles and pixels are the real ones."""
        old = None
        try:
            fn = _user32.SetThreadDpiAwarenessContext
            fn.restype, fn.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
            old = fn(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            pass
        try:
            yield
        finally:
            if old:
                try:
                    _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))
                except OSError:
                    pass

    def _text(fn, hwnd) -> str:
        buf = ctypes.create_unicode_buffer(512)
        fn(hwnd, buf, 512)
        return buf.value

    def _process_name(pid: int) -> str:
        h = _kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
            return ""
        finally:
            _kernel32.CloseHandle(h)

    def _cloaked(hwnd) -> bool:
        if _dwm is None:
            return False
        val = wintypes.DWORD(0)
        if _dwm.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(val), 4) == 0:
            return bool(val.value)
        return False

    def _info(hwnd) -> WindowInfo:
        r = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return WindowInfo(hwnd=int(hwnd or 0), title=_text(_user32.GetWindowTextW, hwnd),
                          process=_process_name(pid.value), pid=int(pid.value),
                          rect=(r.left, r.top, r.right, r.bottom), minimized=bool(_user32.IsIconic(hwnd)))

    def _read_bitmap(hdc, hbmp, w: int, h: int) -> Frame:
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth, bi.bmiHeader.biHeight = w, -h  # negative: top-down rows
        bi.bmiHeader.biPlanes, bi.bmiHeader.biBitCount = 1, 32
        buf = (ctypes.c_ubyte * (w * h * 4))()
        got = _gdi32.GetDIBits(hdc, hbmp, 0, h, buf, ctypes.byref(bi), 0)
        if got != h:
            raise OSError("could not read the picture")
        return Frame(w, h, bytearray(buf))

    class WindowsCapturer:
        """GDI capture. A frame is the whole primary screen or one window, scaled by the system to at most
        MAX_WIDTH pixels wide (the halftone mode keeps text readable)."""

        def windows(self) -> list[WindowInfo]:
            out: list[WindowInfo] = []
            with _dpi_aware():
                def cb(hwnd, _lp):
                    try:
                        if not _user32.IsWindowVisible(hwnd) or _cloaked(hwnd):
                            return True
                        if _user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                            return True
                        info = _info(hwnd)
                        if not info.title.strip():
                            return True
                        l, t, r, b = info.rect
                        if r - l < 40 or b - t < 30:
                            return True
                        out.append(info)
                    except Exception:
                        pass
                    return True
                _user32.EnumWindows(_WNDENUMPROC(cb), 0)
            return out

        def scan_windows(self) -> list[WindowInfo]:
            """Every visible, uncloaked, not minimized top-level window, titled or not, tool windows included, so a
            password-manager popup or an autofill overlay is seen by the deny list even when the picker hides it."""
            out: list[WindowInfo] = []
            with _dpi_aware():
                def cb(hwnd, _lp):
                    try:
                        if _user32.IsWindowVisible(hwnd) and not _user32.IsIconic(hwnd) and not _cloaked(hwnd):
                            info = _info(hwnd)
                            if info.rect[2] > info.rect[0] and info.rect[3] > info.rect[1]:
                                out.append(info)
                    except Exception:
                        pass
                    return True
                _user32.EnumWindows(_WNDENUMPROC(cb), 0)
            return out

        def foreground(self) -> WindowInfo | None:
            with _dpi_aware():
                hwnd = _user32.GetForegroundWindow()
                return _info(hwnd) if hwnd else None

        def grab(self, target: Target) -> Grab | None:
            with _dpi_aware():
                try:
                    if target.kind == "window":
                        return self._grab_window(target.hwnd)
                    return self._grab_screen()
                except OSError:  # no desktop to read (locked screen, a service session): no frame
                    return None

        def _grab_screen(self) -> Grab | None:
            sw, sh = _user32.GetSystemMetrics(0), _user32.GetSystemMetrics(1)
            if sw <= 0 or sh <= 0:
                return None
            screen = _user32.GetDC(None)
            try:
                tw, th = scaled(sw, sh)
                frame = self._stretch(screen, 0, 0, sw, sh, tw, th)
            finally:
                _user32.ReleaseDC(None, screen)
            return Grab(frame, (0, 0), tw / sw)

        def _stretch(self, src_dc, sx, sy, sw, sh, tw, th) -> Frame:
            mem = _gdi32.CreateCompatibleDC(src_dc)
            bmp = _gdi32.CreateCompatibleBitmap(src_dc, tw, th)
            old = _gdi32.SelectObject(mem, bmp)
            try:
                _gdi32.SetStretchBltMode(mem, HALFTONE)
                if not _gdi32.StretchBlt(mem, 0, 0, tw, th, src_dc, sx, sy, sw, sh, SRCCOPY | CAPTUREBLT):
                    raise OSError("could not copy the screen")
                return _read_bitmap(mem, bmp, tw, th)
            finally:
                _gdi32.SelectObject(mem, old)
                _gdi32.DeleteObject(bmp)
                _gdi32.DeleteDC(mem)

        def _grab_window(self, hwnd: int) -> Grab | None:
            if not hwnd or not _user32.IsWindow(hwnd) or _user32.IsIconic(hwnd):
                return None
            r = wintypes.RECT()
            if not _user32.GetWindowRect(hwnd, ctypes.byref(r)):
                return None
            w, h = r.right - r.left, r.bottom - r.top
            if w < 16 or h < 16:
                return None
            screen = _user32.GetDC(None)
            try:
                full = _gdi32.CreateCompatibleDC(screen)
                bmp = _gdi32.CreateCompatibleBitmap(screen, w, h)
                old = _gdi32.SelectObject(full, bmp)
                try:
                    if not _user32.PrintWindow(hwnd, full, PW_RENDERFULLCONTENT):
                        return None
                    tw, th = scaled(w, h)
                    if (tw, th) == (w, h):
                        frame = _read_bitmap(full, bmp, w, h)
                    else:
                        frame = self._stretch(full, 0, 0, w, h, tw, th)
                finally:
                    _gdi32.SelectObject(full, old)
                    _gdi32.DeleteObject(bmp)
                    _gdi32.DeleteDC(full)
            finally:
                _user32.ReleaseDC(None, screen)
            return Grab(frame, (r.left, r.top), tw / w)

        def password_rects(self, grab: Grab, target: Target) -> list[Rect]:
            """Win32 edit controls with ES_PASSWORD in the captured window(s), in frame pixels."""
            found: list[tuple[int, int, int, int]] = []
            with _dpi_aware():
                def child(hwnd, _lp):
                    try:
                        if _text(_user32.GetClassNameW, hwnd).lower().startswith("edit") and \
                                _user32.GetWindowLongW(hwnd, GWL_STYLE) & ES_PASSWORD and _user32.IsWindowVisible(hwnd):
                            r = wintypes.RECT()
                            _user32.GetWindowRect(hwnd, ctypes.byref(r))
                            found.append((r.left, r.top, r.right, r.bottom))
                    except Exception:
                        pass
                    return True

                def top(hwnd, _lp):
                    try:
                        if _user32.IsWindowVisible(hwnd) and not _user32.IsIconic(hwnd):
                            _user32.EnumChildWindows(hwnd, _WNDENUMPROC(child), 0)
                    except Exception:
                        pass
                    return True

                if target.kind == "window":
                    _user32.EnumChildWindows(target.hwnd, _WNDENUMPROC(child), 0)
                else:
                    _user32.EnumWindows(_WNDENUMPROC(top), 0)
            return to_frame_rects(found, grab.origin, grab.scale)

        def window_rects(self, grab: Grab, pid: int) -> list[Rect]:
            rects = [w.rect for w in self.windows() if w.pid == pid and not w.minimized]
            return to_frame_rects(rects, grab.origin, grab.scale)
