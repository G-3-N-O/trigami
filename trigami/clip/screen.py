"""The screen picture for the overlay. It reuses the Eyes capturer (trigami/eyes/capture.py) and its GDI copy,
but at full resolution: Eyes shrinks to 1280 pixels wide, which is too coarse for a crop of small text.
Primary screen only, like Eyes. Nothing is kept; the frame lives in memory until the clip is sent or canceled."""

from __future__ import annotations

import sys

from ..eyes import capture
from ..eyes.capture import Grab


def make_capturer():
    """A capturer with `grab_full()`, `scan_windows()`; None when the system cannot capture."""
    if sys.platform != "win32":
        return None

    class FullScreenCapturer(capture.WindowsCapturer):
        def grab_full(self) -> Grab | None:
            with capture._dpi_aware():
                try:
                    sw, sh = capture._user32.GetSystemMetrics(0), capture._user32.GetSystemMetrics(1)
                    if sw <= 0 or sh <= 0:
                        return None
                    dc = capture._user32.GetDC(None)
                    try:
                        frame = self._stretch(dc, 0, 0, sw, sh, sw, sh)
                    finally:
                        capture._user32.ReleaseDC(None, dc)
                    return Grab(frame, (0, 0), 1.0)
                except OSError:
                    return None

    return FullScreenCapturer()
