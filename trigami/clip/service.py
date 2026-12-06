"""The Clip service: the hotkey, the region picker, the question box and the hand-over to the current chat.

Off by default (<config home>/clip.json). The screen is read only at the moment the hotkey fires (or when the
user asks for the last clipboard picture); nothing is kept here. The picture and the question go to the one
`deliver(png_bytes, question)` callable the app supplies, which routes them to the current chat's model."""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..eyes import config as eyes_config
from ..eyes.privacy import DenyList
from . import clipboard, config, imaging, overlay
from .hotkeys import ClipKey

DEFAULT_QUESTION = "Please look at this picture and tell me what matters in it."


def availability(have_overlay: bool = False) -> tuple[bool, str]:
    """(available, plain reason when not). `have_overlay`: the caller supplies its own windows."""
    if sys.platform != "win32":
        return False, ("The Clip shortcut works on Windows only for now. On Mac and Linux, add a picture to the "
                       "chat with the attach button or by pasting it.")
    if not have_overlay and not overlay.tk_available():
        return False, "This copy of Trigami was built without the small picture windows (tkinter), so Clip is off."
    return True, ""


@dataclass
class ClipHooks:
    deliver: Callable[[bytes, str], Any]          # (png bytes, question); the app saves it and starts the run
    home: Path                                    # the config home (clip.json lives here)
    notify: Callable[[str], None] | None = None   # tell the user something short, in plain words
    capturer: Any = None                          # has grab_full() and scan_windows(); default: the real screen
    overlay: Any = None                           # has select_region(frame), ask_question(default), stop()
    key_factory: Callable[[Callable[[], None]], Any] | None = None   # makes an object with start(hotkey), stop()
    read_clipboard: Callable[[], bytes] | None = None                # returns a PNG or raises ClipboardError
    run_async: Callable[[Callable[[], None]], Any] | None = None     # runs the flow off the caller's thread


def _intersects(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class ClipService:
    def __init__(self, hooks: ClipHooks) -> None:
        self.h = hooks
        self._lock = threading.Lock()
        self._busy = threading.Lock()
        self._key: Any = None
        self._registered = False
        self._message = ""
        self._last = ""

    # ---- state ----
    def _available(self) -> tuple[bool, str]:
        return availability(self.h.overlay is not None)

    def status(self) -> dict:
        ok, why = self._available()
        cfg = config.load(self.h.home)
        msg = why or self._message
        return {"available": ok, "enabled": bool(cfg.enabled and ok), "hotkey": cfg.hotkey,
                "registered": self._registered, "message": msg, "last": self._last}

    def _say(self, text: str) -> None:
        self._message = text
        if text and self.h.notify:
            try:
                self.h.notify(text)
            except Exception:
                pass

    # ---- on and off ----
    def start(self) -> dict:
        """Register the shortcut when Clip is enabled and available. Safe to call again."""
        with self._lock:
            self._unregister()
            ok, why = self._available()
            cfg = config.load(self.h.home)
            if not ok or not cfg.enabled:
                self._message = why
                return self.status()
            factory = self.h.key_factory or ClipKey
            key = factory(self._on_hotkey)
            registered, reason = key.start(cfg.hotkey)
            self._key, self._registered = (key if registered else None), bool(registered)
            self._message = "" if registered else (reason or "The shortcut could not be registered.")
        return self.status()

    def _unregister(self) -> None:
        if self._key is not None:
            try:
                self._key.stop()
            except Exception:
                pass
        self._key, self._registered = None, False

    def stop(self) -> None:
        with self._lock:
            self._unregister()
        if self.h.overlay is not None:
            try:
                self.h.overlay.stop()
            except Exception:
                pass

    def configure(self, enabled: bool | None = None, hotkey: str | None = None) -> dict:
        """Change the saved settings and apply them. Raises ValueError with a plain sentence for a bad shortcut."""
        cfg = config.load(self.h.home)
        if hotkey is not None:
            cfg.hotkey = hotkey
        if enabled is not None:
            cfg.enabled = bool(enabled)
        config.save(self.h.home, cfg)
        return self.start()

    # ---- the flows ----
    def _overlay(self):
        if self.h.overlay is None:
            self.h.overlay = overlay.TkOverlay()
        return self.h.overlay

    def _capturer(self):
        if self.h.capturer is None:
            from . import screen
            self.h.capturer = screen.make_capturer()
        return self.h.capturer

    def _spawn(self, fn: Callable[[], None]) -> None:
        if self.h.run_async is not None:
            self.h.run_async(fn)
        else:
            threading.Thread(target=fn, name="clip-flow", daemon=True).start()

    def _on_hotkey(self) -> None:
        self._spawn(self.capture_flow)

    def capture_flow(self) -> None:
        """Hotkey pressed: freeze the screen, pick a region, ask, deliver. One at a time."""
        if not self._busy.acquire(blocking=False):
            return
        try:
            ok, why = self._available()
            cap = self._capturer() if ok else None
            if not ok or cap is None:
                self._say(why or "This computer's screen could not be read.")
                return
            deny = DenyList(eyes_config.load(self.h.home).extra_deny)
            try:
                private = [w for w in cap.scan_windows() if deny.match(w)] if hasattr(cap, "scan_windows") else []
            except Exception:
                private = []
            grab = cap.grab_full()
            if grab is None:
                self._say("The screen could not be read just now.")
                return
            ui = self._overlay()
            rect = ui.select_region(grab.frame)
            if rect is None:
                return
            sx = 1.0 / grab.scale if grab.scale else 1.0
            on_screen = (int(rect[0] * sx) + grab.origin[0], int(rect[1] * sx) + grab.origin[1],
                         int(rect[2] * sx) + grab.origin[0], int(rect[3] * sx) + grab.origin[1])
            for w in private:
                if _intersects(on_screen, w.rect):
                    self._say("That part of the screen shows a private window, so I did not send it. "
                              "Pick a part without it.")
                    return
            question = ui.ask_question("")
            if question is None:
                return
            png = imaging.to_png(imaging.crop(grab.frame, rect))
            self._deliver(png, question)
        except Exception as e:
            self._say(f"Clip could not finish: {e}")
        finally:
            self._busy.release()  # the frame goes out of scope with this call; nothing is kept

    def _deliver(self, png: bytes, question: str) -> None:
        self.h.deliver(png, question.strip() or DEFAULT_QUESTION)
        self._last = "sent"
        self._message = ""

    def send_last_clipboard(self, question: str | None = None) -> dict:
        """Send the last picture on the clipboard (a Snipping Tool clip). With `question` None the question box
        opens and the answer is delivered from a worker thread; the reply says so. Returns {ok, message}."""
        ok, why = self._available()
        if not ok:
            return {"ok": False, "message": why}
        try:
            png = (self.h.read_clipboard or clipboard.read_image)()
        except clipboard.ClipboardError as e:
            return {"ok": False, "message": str(e)}
        if question is not None:
            self._deliver(png, question)
            return {"ok": True, "message": "Sent the clipboard picture to the chat."}

        def flow() -> None:
            if not self._busy.acquire(blocking=False):
                return
            try:
                q = self._overlay().ask_question("")
                if q is not None:
                    self._deliver(png, q)
            except Exception as e:
                self._say(f"Clip could not finish: {e}")
            finally:
                self._busy.release()

        self._spawn(flow)
        return {"ok": True, "message": "Type your question in the small window that opened."}
