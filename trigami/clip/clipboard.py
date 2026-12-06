"""Reading a picture from the Windows clipboard (what the Snipping Tool leaves there). Read only: it never writes
or clears the clipboard. ctypes only. `read_image` returns a PNG (shrunk to the size limit) or raises
ClipboardError with a plain sentence."""

from __future__ import annotations

import sys
import time

from . import imaging

CF_DIB, CF_DIBV5 = 8, 17
MAX_BYTES = 200 * 1024 * 1024


class ClipboardError(Exception):
    pass


def _read_formats() -> tuple[bytes | None, bytes | None]:
    """(packed DIB bytes or None, PNG bytes or None) from the clipboard."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
    kernel32.GlobalSize.restype = ctypes.c_size_t

    for _ in range(10):  # another program may hold the clipboard for a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise ClipboardError("The clipboard is busy. Try again in a moment.")
    try:
        def grab(fmt: int) -> bytes | None:
            if not user32.IsClipboardFormatAvailable(fmt):
                return None
            handle = user32.GetClipboardData(fmt)
            if not handle:
                return None
            size = kernel32.GlobalSize(handle)
            if size <= 0 or size > MAX_BYTES:
                return None
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.string_at(ptr, size)
            finally:
                kernel32.GlobalUnlock(handle)

        dib = grab(CF_DIB) or grab(CF_DIBV5)
        png = grab(user32.RegisterClipboardFormatW("PNG"))
        return dib, png
    finally:
        user32.CloseClipboard()


def png_from_formats(dib: bytes | None, png: bytes | None, max_side: int = imaging.MAX_SIDE) -> bytes:
    """Prefer the bitmap (it can be shrunk); fall back to the clipboard's own PNG as it is."""
    problem = ""
    if dib:
        try:
            return imaging.to_png(imaging.parse_dib(dib), max_side)
        except ValueError as e:
            problem = str(e)
    if png and imaging.is_png(png):
        return png
    raise ClipboardError(("I could not use the picture on the clipboard: " + problem + ".") if problem
                         else "There is no picture on the clipboard. Take a clip with the Snipping Tool first.")


def read_image(max_side: int = imaging.MAX_SIDE) -> bytes:
    if sys.platform != "win32":
        raise ClipboardError("Reading the clipboard picture works on Windows only for now.")
    dib, png = _read_formats()
    return png_from_formats(dib, png, max_side)
