"""Saved chats for the GUI: the same records the terminal view saves (`trigami.history`).

The GUI's `POST /api/run` starts a turn here (`begin`) and the run's end saves it (`finish`).
A run started any other way (the terminal view calls the runner directly and keeps its own
record) leaves nothing pending, so `finish` does nothing for it and a turn is never saved twice."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from ..history import MAX_CALL_PATH, MAX_CALLS, HistoryStore, add_turn, context_for, new_record
from .projects import norm_path
from .store import ApiError

MAX_TITLE = 120
MARKER_NAME = "run_in_flight.json"
INTERRUPTED_NOTE = "The previous run was interrupted when Trigami restarted."


def needs_you(rec: dict) -> bool:
    """Build 44: the latest turn ended "Finished, needs you" (its run card has steps for the person)."""
    turns = rec.get("turns") or []
    return bool(turns) and (turns[-1].get("card") or {}).get("state") == "needs_you"


def summary_row(rec: dict, working: bool = False) -> dict:
    """`working`: a run is going in this chat right now. The last SAVED turn is the one before it, so its "needs you" card
    is old news: the list says Working until the run ends and its own card is saved (build 61)."""
    return {"id": rec["id"], "title": rec["title"] or "Untitled chat", "updated": rec["updated"],
            "turns": len(rec["turns"]), "model": rec["model"], "needs_you": needs_you(rec) and not working,
            "working": bool(working), "unread": bool(rec.get("unread"))}


def is_working(app, rec: dict) -> bool:
    """A run is active and it belongs to this chat (the chat new tasks are added to)."""
    cur = getattr(getattr(app, "chats", None), "record", None)
    return getattr(app, "run_id", None) is not None and bool(cur) and cur.get("id") == rec.get("id")


def notes_of(app, summary: dict) -> str:
    """Build 125: what the run that just ended learned, when it did not finish (Runner._leave_notes)."""
    run, notes = getattr(app, "run_notes", None) or ("", "")
    return notes if run and run == summary.get("run") else ""


class ChatBook:
    def __init__(self, app) -> None:
        self.app = app
        self.store = HistoryStore(app.home)
        self.record: dict | None = None  # the chat new tasks are added to
        self._task = ""  # the task of the run in flight, set by begin()
        self._tools: list[str] = []
        self._paths: list[str] = []  # build 76 (item 167): the path of each call in `_tools` ("" when it has none)
        self._lock = threading.Lock()

    # ---- runs ---------------------------------------------------------------------------------
    def context(self) -> str:
        with self._lock:
            return context_for(self.record) if self.record and self.record["turns"] else ""

    # ---- the "run in flight" marker (build 43) ---------------------------------------------------------
    # A turn is saved only when its run ends. If the process stops first (a restart, a crash, a closed window) the
    # task would vanish without a trace, so begin() leaves a small marker file and finish() removes it. The next
    # start finds a leftover marker and records the interruption in the chat.
    def _marker(self) -> Path:
        return Path(self.app.home) / MARKER_NAME

    def _write_marker(self, task: str, rec: dict | None) -> None:
        try:
            self._marker().write_text(json.dumps({"task": task[:2000], "chat": rec["id"] if rec else "",
                                                  "model": (rec or {}).get("model") or self.app.model or "",
                                                  "workspace": (rec or {}).get("workspace") or str(self.app.workspace)}),
                                      encoding="utf-8")
        except OSError:
            pass  # a convenience; never stop a run for it

    def _clear_marker(self) -> None:
        try:
            self._marker().unlink()
        except OSError:
            pass

    def recover_interrupted(self) -> bool:
        """Called once at start: when the last process stopped in the middle of a run, add a turn saying so to its
        chat. True when a note was recorded."""
        try:
            data = json.loads(self._marker().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        self._clear_marker()
        if not isinstance(data, dict) or not isinstance(data.get("task"), str) or not data["task"].strip():
            return False
        rec = self.store.load(data["chat"]) if isinstance(data.get("chat"), str) and data["chat"] else None
        if rec is None:
            rec = new_record(str(data.get("model") or ""), str(data.get("workspace") or ""))
        add_turn(rec, data["task"], INTERRUPTED_NOTE, "interrupted", 0, [])
        self.store.save(rec)
        self.app.last_run = {"status": "interrupted", "final": INTERRUPTED_NOTE, "steps": 0}
        return True

    def begin(self, task: str) -> tuple:
        """Remember the task of a run that is about to start. Returns what `restore` needs."""
        with self._lock:
            prev = (self.record, self._task, self._tools, self._paths)
            if self.record is None:
                self.record = new_record(self.app.model or "", str(self.app.workspace))
            self._task, self._tools, self._paths = task, [], []
            self._write_marker(task, self.record)
            return prev

    def restore(self, prev: tuple) -> None:
        """The run did not start: put things back."""
        with self._lock:
            self.record, self._task, self._tools, *rest = prev
            self._paths = rest[0] if rest else []
            self._clear_marker()

    def note_tool(self, name: str, path: str = "") -> None:
        if name and name != "plan":
            with self._lock:
                if self._task and len(self._tools) < MAX_CALLS:
                    self._tools.append(name[:40])
                    self._paths.append(path[:MAX_CALL_PATH] if isinstance(path, str) else "")

    def finish(self, summary: dict) -> bool:
        """Save the turn of the run that just ended. True when something was saved; the caller
        publishes the change (not here: this runs under the app lock)."""
        with self._lock:
            self._clear_marker()
            rec = self.record
            if rec is None or not self._task:
                return False
            add_turn(rec, self._task, str(summary.get("final", "")), str(summary.get("status", "")),
                     int(summary.get("steps") or 0), self._tools, summary.get("timing"), summary.get("card"),
                     str(summary.get("model") or ""), str(summary.get("run") or ""), summary.get("used_memory") is True,
                     summary.get("desktop_read") is True, self._paths, summary.get("files"), notes=notes_of(self.app, summary))
            rec["unread"] = str(summary.get("status", "")) != "canceled"  # build 44: cleared by mark_seen() when the chat is looked at
            rec["model"] = str(summary.get("model") or "") or self.app.model or rec["model"]  # the model that answered
            rec["workspace"] = rec["workspace"] or str(self.app.workspace)  # a chat keeps its own project
            self._task, self._tools, self._paths = "", [], []
            self._index(rec)  # before the save: the index's first open back-fills the saved sessions
            self.store.save(rec)
            return True

    def set_skill_draft(self, chat_id: str, run_id: str, data: dict) -> bool:
        """Build 66: the state of the skill draft pass for one run goes into its chat record (`skill_drafts[run_id]`), so a reload shows
        it. The open chat's record is updated in place; a turn that is not saved yet is saved by `finish`. True when a chat took it."""
        if not chat_id or not run_id:
            return False
        with self._lock:
            rec = self.record if self.record and self.record.get("id") == chat_id else self.store.load(chat_id)
            if rec is None:
                return False
            drafts = rec.setdefault("skill_drafts", {})
            drafts.pop(run_id, None)
            drafts[run_id] = dict(data)
            while len(drafts) > 50:
                drafts.pop(next(iter(drafts)))
            if rec.get("turns"):
                try:
                    self.store.save(rec)
                except Exception:
                    return False
            return True

    def _index(self, rec: dict) -> None:
        """Build 64: the finished turn goes into the Memory chat index (task and answer, redacted), never in Private mode."""
        try:
            from ..memory_db import index_last_turn
            settings = self.app.settings_for(Path(rec["workspace"]) if rec.get("workspace") else None)
            private = settings is None or bool(settings.private_mode)  # unknown settings: index nothing
            index_last_turn(self.app.home, rec, private=private)
        except Exception:
            pass  # the index is a convenience; it never stops a run

    # ---- the list --------------------------------------------------------------------------------------
    @property
    def current_id(self) -> str:
        rec = self.record
        return rec["id"] if rec and rec["turns"] else ""

    def for_folder(self, folder: str) -> list[dict]:
        want = norm_path(folder)
        return [r for r in self.store.list() if r["workspace"] and norm_path(r["workspace"]) == want]

    def reset(self) -> None:
        with self._lock:
            self.record = None
        self.app.private_skip = ""

    def get(self, sid: str) -> dict:
        rec = self.store.load(sid)
        if rec is None:
            raise ApiError(404, "that chat is missing or damaged")
        return rec

    def open(self, sid: str) -> dict:
        rec = self.get(sid)
        with self._lock:
            self.record = rec
        self.app.private_skip = ""
        return rec

    def mark_seen(self, sid: str) -> dict:
        """Build 44: the person looked at this chat; its unread dot goes away."""
        rec = self.get(sid)
        if rec.get("unread"):
            rec["unread"] = False
            self.store.save(rec)
        with self._lock:
            if self.record and self.record["id"] == sid:
                self.record["unread"] = False
        return rec

    def rename(self, sid: str, title: object) -> dict:
        if not isinstance(title, str) or not title.strip():
            raise ApiError(400, "the chat name cannot be empty")
        rec = self.get(sid)
        rec["title"] = " ".join(title.split())[:MAX_TITLE]
        self.store.save(rec)
        with self._lock:
            if self.record and self.record["id"] == sid:
                self.record["title"] = rec["title"]
        return rec

    def delete(self, sid: str) -> None:
        """Removes the saved record only. The project folder and its files are never touched."""
        with self._lock:
            if self.app.run_id is not None and self.record and self.record["id"] == sid:
                raise ApiError(409, "that chat is running. Wait for it to finish or cancel it first")
        self.get(sid)
        self.store.delete(sid)
        try:
            from ..memory_db import forget_chat
            forget_chat(self.app.home, sid)  # build 64: a deleted chat leaves the Memory index too
        except Exception:
            pass
        with self._lock:
            if self.record and self.record["id"] == sid:
                self.record = None

    def repoint(self, old: str, new: str) -> None:
        """A project's folder changed: its saved chats follow it."""
        for rec in self.for_folder(old):
            rec["workspace"] = str(Path(new))
            self.store.save(rec)
        with self._lock:
            if self.record and self.record["workspace"] and norm_path(self.record["workspace"]) == norm_path(old):
                self.record["workspace"] = str(Path(new))
