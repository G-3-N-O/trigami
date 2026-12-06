"""The camera session (build 46): Eyes with a webcam or the phone's camera.

Privacy rules, all enforced here and in `ui/models_api.py`, none of them a setting:
  * Off at every start. The switch lives in memory only; nothing about it is written to disk.
  * It is turned on by a person, from a signed-in page (the browser then asks for the camera itself). No tool, no
    model, no Braveheart and no run can turn it on: there is no code path from the agent to `start`.
  * Frames are used for one answer and thrown away. Nothing is saved unless the user presses Save, and Save is a
    separate request that stores one picture the user is looking at.
  * Frames only go to a model that runs on this computer or its own network (never the cloud).
  * Every screen shows a red "Camera on" bar with a Stop button while it is on (state in `GET /api/state`).
"""

from __future__ import annotations

import threading
import time

SOURCES = ("webcam", "phone")
MODES = ("snapshot", "live")
MIN_EVERY_S, MAX_EVERY_S, DEFAULT_EVERY_S = 3, 600, 10
MAX_LIVE_SECONDS = 3 * 3600  # a live session ends by itself after three hours; turn it on again if you still need it

SNAPSHOT_Q = "Describe what the camera sees in two or three plain sentences. Quote any text you can read."
LIVE_Q = ("Look at this camera picture. Say in at most two sentences what changed or what needs attention. "
          "If nothing is worth saying, reply with exactly NOTHING.")


class CameraError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class CameraSession:
    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.on = False
        self.source = ""
        self.mode = "snapshot"
        self.every_s = DEFAULT_EVERY_S
        self.frames = 0
        self.since = 0.0

    def start(self, source: object, mode: object, every_s: object = None) -> dict:
        if source not in SOURCES:
            raise CameraError(400, "source must be webcam or phone")
        if mode not in MODES:
            raise CameraError(400, "mode must be snapshot or live")
        every = DEFAULT_EVERY_S if every_s is None else every_s
        if isinstance(every, bool) or not isinstance(every, int) or not MIN_EVERY_S <= every <= MAX_EVERY_S:
            raise CameraError(400, f"every_s must be a whole number from {MIN_EVERY_S} to {MAX_EVERY_S}")
        with self._lock:
            self.on, self.source, self.mode, self.every_s = True, source, mode, every
            self.frames, self.since = 0, self._clock()
        return self.view()

    def stop(self) -> dict:
        with self._lock:
            self.on = False
            self.source = ""
        return self.view()

    def expire(self) -> bool:
        """Switch off a session that has run too long. True when it did."""
        with self._lock:
            if self.on and self._clock() - self.since > MAX_LIVE_SECONDS:
                self.on, self.source = False, ""
                return True
        return False

    def count(self) -> None:
        with self._lock:
            self.frames += 1

    def view(self) -> dict:
        with self._lock:
            return {"on": self.on, "source": self.source, "mode": self.mode, "every_s": self.every_s,
                    "frames": self.frames, "since": self.since if self.on else 0}
