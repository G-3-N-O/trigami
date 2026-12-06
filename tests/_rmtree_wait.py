"""Temp-folder cleanup that waits for a browser (or any helper process) to let go of the folder.

On Windows a headless browser's helper processes can hold a profile folder open for a moment after the browser is closed, and
under load (many test processes at once) that moment grows, so TemporaryDirectory.cleanup() fails with WinError 32. Retry with a
bounded deadline; a folder that is still locked after that is a real problem and the error is raised."""
from __future__ import annotations

import time


def cleanup_wait(tmp, seconds: float = 30.0) -> None:
    """Like tmp.cleanup() for a tempfile.TemporaryDirectory, retrying on PermissionError / WinError 32 until the deadline."""
    end = time.monotonic() + seconds
    delay = 0.1
    while True:
        try:
            tmp.cleanup()
            return
        except OSError:  # PermissionError (a locked file) is an OSError
            if time.monotonic() >= end:
                raise
            time.sleep(delay)
            delay = min(delay * 1.5, 1.0)


def wait_exit(proc, seconds: float = 10.0) -> None:
    """Wait (bounded) for a subprocess.Popen-like object to exit; never raises."""
    end = time.monotonic() + seconds
    try:
        while proc is not None and proc.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
    except Exception:
        pass


__all__ = ["cleanup_wait", "wait_exit"]
