"""Server-sent events: a broadcaster with a replay ring buffer and bounded per-client queues."""

from __future__ import annotations

import json
import queue
import threading
from collections import deque

RING_SIZE = 500
CLIENT_QUEUE_SIZE = 256
KEEPALIVE_S = 15.0

# Build 86 (item 241 b): the run in progress, kept so a page that opens mid-run can show the task, the step groups and the notices.
BACKLOG_MAX_EVENTS = 1200
BACKLOG_MAX_BYTES = 1_500_000
BACKLOG_CLIP = 4000            # a long string inside one event (a command's output) is cut to this many characters
BACKLOG_KINDS = ("run_start", "agent", "notice")
BACKLOG_SKIP_AGENT = frozenset({"files_live", "step", "limit_raised", "context_pct", "timing", "run_timing", "cache", "health", "progress"})


def format_event(event_id: int | None, kind: str, payload: str) -> bytes:
    """One SSE frame. `payload` is already one line of JSON (no raw newlines)."""
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {kind}\ndata: {payload}\n\n".encode("utf-8")


class Client:
    def __init__(self) -> None:
        self.queue: queue.Queue = queue.Queue(maxsize=CLIENT_QUEUE_SIZE)
        self.dropped = False


class Broadcaster:
    """Publish events from any thread; each connected client drains its own queue.

    Ids are monotonic per server launch. A client that falls behind (its queue is full) is
    dropped; the browser reconnects with Last-Event-ID and the ring buffer fills the gap.
    """

    def __init__(self, ring_size: int = RING_SIZE) -> None:
        self._lock = threading.Lock()
        self._next_id = 1
        self._ring: deque = deque(maxlen=ring_size)  # (id, kind, json text)
        self._clients: set[Client] = set()
        self._backlog: list[tuple[str, str, str]] = []   # (kind, json text, agent kind) of the run in progress, oldest first
        self._backlog_bytes = 0
        self._backlog_run = ""  # current segment, even when the first entry belongs to an earlier attempt
        self._resume_from: str | None = None        # keep the history only until this follow-up starts or fails

    @property
    def last_id(self) -> int:
        with self._lock:
            return self._next_id - 1

    def publish(self, kind: str, data: dict) -> int:
        # ensure_ascii keeps U+2028 and friends out of the stream; json.dumps never emits raw newlines.
        text = json.dumps(data, ensure_ascii=True, default=str)
        try:  # build 69 (B5, M4): a backstop; a registered secret (a saved login's password) never reaches a client, in any spelling
            from .. import redact
            text = redact.scrub_registered(text)
        except Exception:
            pass
        with self._lock:
            event_id = self._next_id
            self._next_id += 1
            self._ring.append((event_id, kind, text))
            self._note_backlog(kind, data, text)
            frame = format_event(event_id, kind, text)
            for client in list(self._clients):
                try:
                    client.queue.put_nowait(frame)
                except queue.Full:
                    client.dropped = True
                    self._clients.discard(client)
        return event_id

    @staticmethod
    def _clip_event(data: dict, text: str) -> str:
        """A copy of the event with any long string inside `data` cut short (a tool's whole output is not needed to rebuild the chat)."""
        try:
            data = json.loads(text)  # build 86 review: clip the scrubbed text, so a secret cut in half is already gone
            inner = data.get("data")
            if not isinstance(inner, dict):
                return text
            cut = {k: (v[:BACKLOG_CLIP] + "..." if isinstance(v, str) and len(v) > BACKLOG_CLIP else v) for k, v in inner.items()}
            if cut == inner:
                return text
            out = json.dumps({**data, "data": cut}, ensure_ascii=True, default=str)
            try:   # the clipped copy is built from the raw payload: scrub it the same way publish() does
                from .. import redact
                out = redact.scrub_registered(out)
            except Exception:
                pass
            return out
        except Exception:
            return text

    def _note_backlog(self, kind: str, data: dict, text: str) -> None:
        """Called with the lock held. Keeps what a late-joining page needs; bounded in count and bytes (the oldest go first)."""
        run = str(data.get("run") or "") if isinstance(data, dict) else ""
        if kind in ("agent", "run_end") and run and self._backlog_run and run != self._backlog_run:
            return
        if kind == "resume_failed":
            if self._resume_from is None or (run and self._resume_from and run != self._resume_from):
                return
            self._resume_from = None
            self._backlog_run = ""
            self._backlog, self._backlog_bytes = [], 0
            return
        if kind == "run_end":
            if isinstance(data, dict) and data.get("pending_resume"):
                self._resume_from = run
            else:
                self._resume_from = None
                self._backlog_run = ""
                self._backlog, self._backlog_bytes = [], 0
            return
        if kind not in BACKLOG_KINDS or not isinstance(data, dict):
            return
        if kind == "run_start":
            self._backlog_run = run
            # A fresh user task can start during the delay before an automatic follow-up.
            # Older event producers omit resume_from and rely on pending_resume alone.
            if self._resume_from is None or ("resume_from" in data and data["resume_from"] != self._resume_from):
                self._backlog, self._backlog_bytes = [], 0
            self._resume_from = None
        ak = ""
        if kind == "agent":
            ak = str(data.get("kind") or "")
            if ak in BACKLOG_SKIP_AGENT:
                return
            if ak == "plan":   # only the newest plan matters
                for i in range(len(self._backlog) - 1, -1, -1):
                    if self._backlog[i][2] == "plan":
                        self._backlog_bytes -= len(self._backlog[i][1])
                        del self._backlog[i]
                        break
            text = self._clip_event(data, text)
        self._backlog.append((kind, text, ak))
        self._backlog_bytes += len(text)
        while (len(self._backlog) > BACKLOG_MAX_EVENTS or self._backlog_bytes > BACKLOG_MAX_BYTES) and len(self._backlog) > 2:
            drop = 1 if self._backlog[0][0] == "run_start" else 0   # keep the task's own line
            self._backlog_bytes -= len(self._backlog[drop][1])
            del self._backlog[drop]

    def backlog_locked(self) -> list[dict]:
        """The run in progress as [{t: event type, d: payload}], for a page that opens mid-run. Call from a snapshot (lock already held)."""
        out = []
        for k, t, _ak in self._backlog:
            try:
                out.append({"t": k, "d": json.loads(t)})
            except ValueError:
                continue
        return out

    def backlog(self) -> list[dict]:
        with self._lock:
            return self.backlog_locked()

    def subscribe(self, last_event_id: int | None = None) -> tuple[Client, list[bytes], int]:
        """Register a client. Returns (client, replayed frames, id to put on the hello event)."""
        client, replay, newest, _snap = self.subscribe_with_snapshot(last_event_id, None)
        return client, replay, newest

    def subscribe_with_snapshot(self, last_event_id: int | None, snapshot):
        """Like subscribe, plus `snapshot()` called while the broadcaster lock is held, so the
        snapshot, the replay and the live queue partition the events exactly: everything
        published before this call is in the snapshot or the replay, everything after goes to
        the client's queue. `snapshot` must not publish."""
        client = Client()
        with self._lock:
            replay = []
            if last_event_id is not None:
                replay = [format_event(i, k, t) for i, k, t in self._ring if i > last_event_id]
            snap = snapshot() if snapshot is not None else None
            self._clients.add(client)
            return client, replay, self._next_id - 1, snap

    def unsubscribe(self, client: Client) -> None:
        with self._lock:
            self._clients.discard(client)

    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)
