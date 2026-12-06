"""The Eyes watcher (ARCHITECTURE 1.28): poll, check privacy, detect change, settle, rate limit, ask the model.

`Eyes.tick()` is one step and is what the tests drive, with a fake capturer, a fake clock and a stub `ask`. The
thread only calls tick() on a timer. Nothing is written to disk here except the opt-in recording, and a frame is
never given to anything but `ask` (and the recording folder when the user opted in)."""

from __future__ import annotations

import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .capture import Capturer, Grab, Target
from .detect import is_significant
from .frames import blank, png_bytes, signature
from .privacy import DenyList, WindowInfo

MODES = ("coach", "watch")
MIN_POLL = 0.5
MAX_SUGGESTIONS = 50
MAX_RECORDINGS = 200
_OWN_TITLE = re.compile(r"^trigami\b", re.I)


@dataclass
class Settings:
    poll_s: float = MIN_POLL      # looks at the screen at most twice a second
    settle_s: float = 1.5         # a change must hold still this long to count as a moment
    min_gap_s: float = 20.0       # least time between two frames sent to the model
    max_per_min: int = 4          # most frames sent in any 60 seconds
    cloud_cap: int = 60           # most frames to a cloud model per start

    def __post_init__(self) -> None:
        self.poll_s = max(MIN_POLL, float(self.poll_s))
        self.max_per_min = max(1, int(self.max_per_min))


class EyesError(Exception):
    """A plain-words reason Eyes cannot start."""


class Eyes:
    def __init__(self, *, capturer: Capturer, ask: Callable[[bytes, str, list[str]], str],
                 deny: DenyList | None = None, settings: Settings | None = None,
                 clock: Callable[[], float] = time.monotonic, publish: Callable[[str, dict], None] | None = None,
                 audit: Callable[[str, dict], None] | None = None, cloud: bool = False,
                 cloud_allowed: Callable[[], bool] = lambda: False, model: str = "",
                 busy_chat: Callable[[], bool] = lambda: False, record_dir: Path | None = None,
                 run_async: bool = True, own_pid: int | None = None) -> None:
        self.capturer, self.ask = capturer, ask
        self.deny = deny or DenyList()
        self.s = settings or Settings()
        self.clock = clock
        self._publish, self._audit = publish, audit
        self.cloud, self.cloud_allowed, self.model = cloud, cloud_allowed, model
        self.busy_chat = busy_chat
        self.record_dir = record_dir
        self.run_async = run_async
        self.own_pid = os.getpid() if own_pid is None else own_pid
        self.lock = threading.RLock()
        self.on = False
        self.paused = False
        self.mode = "coach"
        self.target = Target("screen")
        self.keep_recording = False
        self.status = "Off"
        self.suggestions: deque[dict] = deque(maxlen=MAX_SUGGESTIONS)
        self.frames_sent = 0
        self.cloud_sent = 0
        self.in_flight = False
        self._gen = 0
        self._sends: list[float] = []
        self._last_sig = None
        self._last_sent_sig = None
        self._changed_at: float | None = None
        self._pending = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._recorded = 0

    # ---- events ---------------------------------------------------------------------------------
    def _emit(self, kind: str, data: dict | None = None) -> None:
        if self._publish is not None:
            try:
                self._publish(kind, data or {})
            except Exception:
                pass

    def _log(self, kind: str, data: dict) -> None:
        if self._audit is not None:
            try:
                self._audit(kind, data)
            except Exception:
                pass

    def _set_status(self, text: str) -> None:
        if text != self.status:
            self.status = text
            self._emit("eyes", {"event": "status"})

    def view(self) -> dict:
        """The state for the panel. No frame and no window title is in it."""
        with self.lock:
            return {"on": self.on, "paused": self.paused, "mode": self.mode, "target": self.target.kind,
                    "status": self.status, "frames_sent": self.frames_sent, "in_flight": self.in_flight,
                    "keep_recording": self.keep_recording, "cloud": self.cloud, "model": self.model,
                    "suggestions": list(self.suggestions)}

    # ---- start and stop -------------------------------------------------------------------------
    def start(self, mode: str, target: Target, *, keep_recording: bool = False, thread: bool = True) -> None:
        if mode not in MODES:
            raise EyesError("mode must be coach or watch")
        if target.kind not in ("screen", "window"):
            raise EyesError("pick a window or the whole screen")
        with self.lock:
            if self.on:
                raise EyesError("Eyes is already on")
            self.on, self.paused, self.mode, self.target = True, False, mode, target
            self.keep_recording = bool(keep_recording) and self.record_dir is not None
            self._reset_watch()
            self.frames_sent = self.cloud_sent = 0
            self._sends.clear()
            self._stop.clear()
            self._set_status("Looking")
        self._log("eyes_on", {"mode": mode, "target": target.kind, "model": self.model, "cloud": self.cloud,
                              "recording": self.keep_recording})
        self._emit("eyes", {"event": "on"})
        if thread:
            self._thread = threading.Thread(target=self._loop, name="eyes", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self.lock:
            if not self.on:
                return
            self.on, self.paused = False, False
            self._gen += 1  # an answer still on its way is thrown away
            self._stop.set()
            sent = self.frames_sent
            self._reset_watch()
            self.status = "Off"
        self._log("eyes_off", {"frames_sent": sent, "model": self.model, "cloud": self.cloud})
        self._emit("eyes", {"event": "off"})
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(2.0)

    def set_paused(self, paused: bool) -> None:
        with self.lock:
            if not self.on or self.paused == paused:
                return
            self.paused = paused
            if paused:
                self._gen += 1
                self._reset_watch()
            self.status = "Paused" if paused else "Looking"
        self._emit("eyes", {"event": "pause" if paused else "resume"})

    def toggle_pause(self) -> None:
        self.set_paused(not self.paused)

    def _reset_watch(self) -> None:
        self._last_sig = self._last_sent_sig = self._changed_at = None
        self._pending = False

    def _loop(self) -> None:
        while not self._stop.wait(self.s.poll_s):
            try:
                self.tick()
            except Exception:
                self._set_status("Something went wrong while looking; still trying")

    # ---- one step ---------------------------------------------------------------------------------
    def _is_own(self, w: WindowInfo | None) -> bool:
        return bool(w) and (w.pid == self.own_pid or bool(_OWN_TITLE.match(w.title or "")))

    def _check_private(self, fg: WindowInfo | None) -> str:
        wins = self.capturer.scan_windows()
        if self.target.kind == "window":
            chosen = next((w for w in wins if w.hwnd == self.target.hwnd), None)
            if chosen is None:
                return "gone"
            check = [chosen] + ([fg] if fg else [])
        else:
            check = [w for w in wins if not w.minimized] + ([fg] if fg else [])
        return "private" if self.deny.first_private(check) else ""

    def tick(self) -> str:
        """One look. Returns a short code (used by the tests): off, paused, chat, own, private, gone, noframe, idle,
        settling, same, wait, rate, busy, cloud, sent."""
        with self.lock:
            if not self.on:
                return "off"
            if self.paused:
                return "paused"
            mode, target = self.mode, self.target
        now = self.clock()
        fg = self.capturer.foreground()
        if mode == "coach" and self.busy_chat():
            self._set_status("Waiting for your chat run to finish")
            return "chat"
        if mode == "coach" and self._is_own(fg):
            self._reset_watch()
            self._set_status("You are in Trigami, so there is nothing to look at")
            return "own"
        problem = self._check_private(fg)
        if problem == "private":
            self._reset_watch()
            self._set_status("Paused: a private window is open")
            return "private"
        if problem == "gone":
            self._reset_watch()
            self._set_status("The window you chose is not open")
            return "gone"
        grab = self.capturer.grab(target)
        if grab is None:
            self._set_status("Cannot see that window right now (it may be minimized)")
            return "noframe"
        sig = signature(grab.frame)
        return self._moment(grab, sig, now)

    def _moment(self, grab: Grab, sig, now: float) -> str:
        if self._last_sig is None:
            self._last_sig, self._changed_at, self._pending = sig, now, True
        elif is_significant(self._last_sig, sig):
            self._last_sig, self._changed_at, self._pending = sig, now, True
        if not self._pending:
            self._set_status("Looking")
            return "idle"
        if now - (now if self._changed_at is None else self._changed_at) < self.s.settle_s:
            self._set_status("Looking")
            return "settling"
        if self._last_sent_sig is not None and not is_significant(self._last_sent_sig, sig):
            self._pending = False
            self._set_status("Looking")
            return "same"
        with self.lock:
            self._sends = [t for t in self._sends if now - t < 60.0]
            if self._sends and now - self._sends[-1] < self.s.min_gap_s:
                return "wait"
            if len(self._sends) >= self.s.max_per_min:
                return "rate"
            if self.in_flight:
                return "busy"
            if self.cloud and (not self.cloud_allowed() or self.cloud_sent >= self.s.cloud_cap):
                self._set_status("Not sending: the cloud limit or permission for this model is used up")
                return "cloud"
            self.in_flight = True
            self._sends.append(now)
            self.frames_sent += 1
            self.cloud_sent += 1 if self.cloud else 0
            gen = self._gen
        self._pending = False
        self._last_sent_sig = sig
        png = self._prepare(grab)
        self._set_status("Thinking about what it sees")
        if self.run_async:
            threading.Thread(target=self._answer, args=(png, gen), name="eyes-ask", daemon=True).start()
        else:
            self._answer(png, gen)
        return "sent"

    def _prepare(self, grab: Grab) -> bytes:
        """Black out password boxes (and Trigami's own windows in whole-screen mode), then make the PNG."""
        rects = list(self.capturer.password_rects(grab, self.target))
        if self.target.kind == "screen":
            rects += self.capturer.window_rects(grab, self.own_pid)
        png = png_bytes(blank(grab.frame, rects))
        if self.keep_recording and self.record_dir is not None:
            self._record(png)
        return png

    def _record(self, png: bytes) -> None:
        d = Path(self.record_dir)
        d.mkdir(parents=True, exist_ok=True)
        self._recorded += 1
        (d / f"{time.strftime('%Y%m%d-%H%M%S')}-{self._recorded:04d}.png").write_bytes(png)
        files = sorted(d.glob("*.png"))
        for old in files[:-MAX_RECORDINGS]:
            try:
                old.unlink()
            except OSError:
                pass

    def _answer(self, png: bytes, gen: int) -> None:
        recent = [s["text"] for s in list(self.suggestions)[-3:]]
        text, error = "", ""
        try:
            text = self.ask(png, self.mode, recent)
        except Exception as exc:
            error = str(exc)[:200] or type(exc).__name__
        with self.lock:
            self.in_flight = False
            if gen != self._gen or not self.on or self.paused:
                return  # stopped or paused while the model was thinking: the answer is thrown away
            if error:
                self.status = "The model did not answer: " + error
                note = None
            else:
                self.status = "Looking"
                note = None
                if text:
                    note = {"text": text, "at": time.strftime("%H:%M:%S"), "mode": self.mode}
                    self.suggestions.append(note)
        self._emit("eyes", {"event": "suggestion", "suggestion": note} if note else {"event": "status"})

    def delete_recordings(self) -> int:
        n = 0
        if self.record_dir is not None and Path(self.record_dir).is_dir():
            for f in Path(self.record_dir).glob("*.png"):
                try:
                    f.unlink()
                    n += 1
                except OSError:
                    pass
        return n
