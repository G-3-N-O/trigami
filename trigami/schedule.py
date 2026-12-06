"""Scheduled and recurring tasks (build 69, package B1; Hermes gap item 1).

A schedule is a task the person wrote down plus a time rule. While Trigami is running, a small timer thread starts the task the same way
a typed task starts (same runner, same approvals, same Braveheart as the person has set at that moment), in a NEW chat, with the run
origin "schedule". Nothing here is a Windows Task Scheduler entry, a service or an account: schedules only run while Trigami is open.

The owner's rules (the owner, "option 2") and where each one lives:
  1. OFF until turned on at this computer's own screen: `Settings.on` (default False); the route that sets it is local-only and
     needs `understood: true`. A schedule that exists while the switch is off never runs.
  2. A scheduled run is exactly like a typed task, Braveheart included when Braveheart is on. This module changes no safety
     setting and never touches guard, policy, projectrule, overrides or protect.
  3. With Braveheart off the run uses the normal approval broker: a card nobody answers within the broker's timeout is "no".
  4. A schedule-started run cannot create, change or delete schedules (`Store._check_writer`), and the model cannot add one at all
     unless the separate switch `model_may_add` is on; even then `propose()` makes it paused and marked "model".
  5. One switch, "Pause all schedules" (`Settings.paused`).
  6. BRAVEHEART_WARNING is shown on the turn-on screen while Braveheart is on.
  7. The hard-deny set and the protected settings folder apply as for any run. All state sits in gui.json (a protected file) under
     the key "schedules", so a run cannot write it even under Braveheart.

The clock is local time (naive datetimes), because "every Monday 9:00" means the person's own wall clock.
"""

from __future__ import annotations

import re
import threading
import uuid
from datetime import datetime, timedelta

KEY = "schedules"
MAX_SCHEDULES = 50
MAX_NAME = 80
MAX_TASK = 20_000
TICK_S = 20.0
START_DELAY_S = 45.0  # after launch the app settles first; a missed run then goes once, never several

BRAVEHEART_WARNING = "Tasks started this way run with Braveheart's allow-all setting, like tasks you type."
NOT_RUNNING_NOTE = "Schedules only run while Trigami is running. If it is closed at the time, the task runs once the next time Trigami opens."
KINDS = ("once", "every_hours", "daily", "weekdays", "weekly")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class ScheduleError(Exception):
    """A problem in plain words for the person."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


# ---- the time rule ------------------------------------------------------------------------------------------------------
def _hhmm(value) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value or ""))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ScheduleError("Write the time like 9:00 or 17:30 (24-hour).")
    return int(m.group(1)), int(m.group(2))


def clean_when(when) -> dict:
    """The structured rule, checked: {"kind": once|every_hours|daily|weekdays|weekly, ...}."""
    if not isinstance(when, dict) or when.get("kind") not in KINDS:
        raise ScheduleError("Choose when the task runs: once, every few hours, daily, on weekdays or weekly.")
    kind = when["kind"]
    if kind == "once":
        try:
            at = datetime.fromisoformat(str(when.get("at")))
        except ValueError:
            raise ScheduleError("Write the date and time like 2026-12-01 09:00.") from None
        return {"kind": "once", "at": at.replace(tzinfo=None, microsecond=0).isoformat(sep=" ")}
    if kind == "every_hours":
        h = when.get("hours")
        if isinstance(h, bool) or not isinstance(h, int) or not 1 <= h <= 168:
            raise ScheduleError("Every how many hours? Choose a whole number from 1 to 168.")
        return {"kind": "every_hours", "hours": h}
    hh, mm = _hhmm(when.get("time"))
    out = {"kind": kind, "time": f"{hh:02d}:{mm:02d}"}
    if kind == "weekly":
        d = when.get("day")
        if isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6:
            raise ScheduleError("Choose a day of the week.")
        out["day"] = d
    return out


def describe_when(when: dict) -> str:
    k = when.get("kind")
    if k == "once":
        return "Once, on " + str(when.get("at"))[:16]
    if k == "every_hours":
        n = int(when.get("hours") or 1)
        return "Every hour" if n == 1 else f"Every {n} hours"
    if k == "daily":
        return f"Every day at {when.get('time')}"
    if k == "weekdays":
        return f"Every weekday (Monday to Friday) at {when.get('time')}"
    if k == "weekly":
        return f"Every {DAYS[int(when.get('day', 0)) % 7]} at {when.get('time')}"
    return ""


_WORD_DAYS = {d.lower(): i for i, d in enumerate(DAYS)} | {d[:3].lower(): i for i, d in enumerate(DAYS)}


def parse_words(text: str) -> dict:
    """Plain words to a rule: "every Monday 9:00", "daily at 8:30", "weekdays at 7:15", "every 6 hours", "once at 2026-12-01 14:00"."""
    t = " ".join(str(text or "").lower().replace(",", " ").split())
    if not t:
        raise ScheduleError("Say when, for example: every Monday 9:00")
    m = re.fullmatch(r"(?:every|each) (\d{1,3}) hours?", t)
    if m:
        return clean_when({"kind": "every_hours", "hours": int(m.group(1))})
    if t in ("hourly", "every hour"):
        return clean_when({"kind": "every_hours", "hours": 1})
    m = re.fullmatch(r"(?:once )?(?:on |at )?(\d{4}-\d{2}-\d{2})[ t]+(?:at )?(\d{1,2}:\d{2})", t)
    if m:
        hh, mm = _hhmm(m.group(2))
        return clean_when({"kind": "once", "at": f"{m.group(1)} {hh:02d}:{mm:02d}"})
    m = re.fullmatch(r"(?:every day|daily|every night|every morning)(?: at)? (\d{1,2}:\d{2})", t)
    if m:
        return clean_when({"kind": "daily", "time": m.group(1)})
    m = re.fullmatch(r"(?:every )?(?:weekdays?|week days?)(?: at)? (\d{1,2}:\d{2})", t)
    if m:
        return clean_when({"kind": "weekdays", "time": m.group(1)})
    m = re.fullmatch(r"(?:every |each )?([a-z]+?)s?(?: at)? (\d{1,2}:\d{2})", t)
    if m and (m.group(1) in _WORD_DAYS):
        return clean_when({"kind": "weekly", "day": _WORD_DAYS[m.group(1)], "time": m.group(2)})
    raise ScheduleError("I could not read that. Try: every Monday 9:00, daily at 8:30, weekdays at 7:15 or every 6 hours.")


def _at(day: datetime, hhmm: str) -> datetime:
    hh, mm = (int(x) for x in hhmm.split(":"))
    return day.replace(hour=hh, minute=mm, second=0, microsecond=0)


def next_after(when: dict, after: datetime, *, include_equal: bool = False) -> datetime | None:
    """The first time the rule fires after `after` (never in the past of it). None for a "once" that is behind us."""
    k = when["kind"]
    if k == "once":
        at = datetime.fromisoformat(when["at"])
        return at if (at >= after if include_equal else at > after) else None
    if k == "every_hours":
        return after + timedelta(hours=int(when["hours"]))
    for i in range(0, 9):
        cand = _at(after + timedelta(days=i), when["time"])
        if cand <= after and not (include_equal and cand == after):
            continue
        wd = cand.weekday()
        if k == "weekdays" and wd >= 5:
            continue
        if k == "weekly" and wd != int(when["day"]):
            continue
        return cand
    return None


# ---- the store (gui.json, key "schedules") ------------------------------------------------------------------------------
def _stamp(dt: datetime | None) -> str:
    return dt.replace(microsecond=0).isoformat(sep=" ") if dt else ""


def _parse(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s)) if s else None
    except ValueError:
        return None


class Store:
    """All reads and writes of the schedule data. `guard` returns True while a schedule-started run is going (then every write is
    refused). `clock` returns the current local datetime."""

    def __init__(self, config, *, guard=lambda: False, clock=datetime.now, refuse=None) -> None:
        self.config = config
        self.guard = guard
        self.refuse = refuse  # called before every write; raises when the writer is a Telegram-started run
        self.clock = clock
        self._lock = threading.RLock()

    # -- raw
    def _load(self, strict: bool = False) -> dict:
        data = self.config.load(strict=strict).get(KEY)
        data = data if isinstance(data, dict) else {}
        items = [x for x in data.get("items", []) if isinstance(x, dict) and isinstance(x.get("id"), str)]
        return {"on": data.get("on") is True, "paused": data.get("paused") is True, "model_may_add": data.get("model_may_add") is True, "items": items}

    def _save(self, data: dict) -> None:
        self.config.set_value(KEY, data)

    def _check_writer(self) -> None:
        if self.refuse is not None:  # a task started from Telegram may not write schedules (ui/telegram_api.refuse_schedule)
            try:
                self.refuse()
            except Exception as exc:  # noqa: BLE001
                raise ScheduleError(getattr(exc, "message", None) or str(exc) or "That is not allowed from here.", 403) from None
        if self.guard():
            raise ScheduleError("A task that a schedule started cannot create, change or delete schedules.", 403)

    # -- reads
    def settings(self) -> dict:
        d = self._load()
        return {"on": d["on"], "paused": d["paused"], "model_may_add": d["model_may_add"]}

    def items(self) -> list[dict]:
        return self._load()["items"]

    def get(self, sid: str) -> dict:
        for it in self.items():
            if it["id"] == sid:
                return it
        raise ScheduleError("That schedule is not there any more.", 404)

    # -- switches (each one is a write)
    def set_switch(self, name: str, value: bool) -> dict:
        if name not in ("on", "paused", "model_may_add"):
            raise ScheduleError("Unknown switch.")
        with self._lock:
            self._check_writer()
            d = self._load(strict=True)
            d[name] = bool(value)
            if name == "on" and not value:
                d["model_may_add"] = False  # the model switch only means something while schedules are on
            self._save(d)
            return {k: d[k] for k in ("on", "paused", "model_may_add")}

    # -- items
    def _clean_fields(self, body: dict, base: dict | None = None) -> dict:
        out = dict(base or {})
        if "name" in body or base is None:
            name = " ".join(str(body.get("name") or "").split())
            if not name or len(name) > MAX_NAME:
                raise ScheduleError(f"Give the schedule a short name (up to {MAX_NAME} letters).")
            out["name"] = name
        if "task" in body or base is None:
            task = str(body.get("task") or "").strip()
            if not task or len(task) > MAX_TASK:
                raise ScheduleError("Write the task the way you would type it in a chat.")
            out["task"] = task
        if "project" in body or base is None:
            out["project"] = str(body.get("project") or "").strip()[:200]
        if "model" in body or base is None:
            out["model"] = str(body.get("model") or "").strip()[:100]
        if "when" in body or base is None:
            w = body.get("when")
            out["when"] = clean_when(parse_words(w) if isinstance(w, str) else w)
        return out

    def add(self, body: dict, *, by: str = "user") -> dict:
        with self._lock:
            self._check_writer()
            d = self._load(strict=True)
            if len(d["items"]) >= MAX_SCHEDULES:
                raise ScheduleError(f"There are already {MAX_SCHEDULES} schedules. Delete one first.", 409)
            it = self._clean_fields(body)
            now = self.clock()
            nxt = next_after(it["when"], now, include_equal=True)
            if nxt is None:
                raise ScheduleError("That time is already past. Pick a time in the future.")
            it.update(id=uuid.uuid4().hex[:10], by=by, paused=bool(body.get("paused")) or by == "model", created=_stamp(now),
                      next_run=_stamp(nxt), last_run="", last_result={})
            d["items"].append(it)
            self._save(d)
            return it

    def propose(self, body: dict) -> dict:
        """The one door for the model (a tool would call this): only when its own switch is on, and what it makes is paused and marked
        "model", so the person turns it on after reading it."""
        if not self._load()["model_may_add"] or not self._load()["on"]:
            raise ScheduleError("Trigami is not allowed to add schedules by itself. You can allow it under Settings > Schedules.", 403)
        return self.add(body, by="model")

    def update(self, sid: str, body: dict) -> dict:
        with self._lock:
            self._check_writer()
            d = self._load(strict=True)
            for it in d["items"]:
                if it["id"] != sid:
                    continue
                new = self._clean_fields(body, it)
                if "paused" in body:
                    new["paused"] = bool(body["paused"])
                if "when" in body or ("paused" in body and not body["paused"]):
                    nxt = next_after(new["when"], self.clock(), include_equal=True)
                    if nxt is None:
                        raise ScheduleError("That time is already past. Pick a time in the future.")
                    new["next_run"] = _stamp(nxt)
                it.clear()
                it.update(new)
                self._save(d)
                return it
            raise ScheduleError("That schedule is not there any more.", 404)

    def delete(self, sid: str) -> None:
        with self._lock:
            self._check_writer()
            d = self._load(strict=True)
            n = len(d["items"])
            d["items"] = [x for x in d["items"] if x["id"] != sid]
            if len(d["items"]) == n:
                raise ScheduleError("That schedule is not there any more.", 404)
            self._save(d)

    # -- the scheduler's own bookkeeping (not a person's change: allowed while a schedule run is going)
    def note(self, sid: str, **fields) -> None:
        with self._lock:
            d = self._load(strict=True)
            for it in d["items"]:
                if it["id"] == sid:
                    it.update(fields)
                    self._save(d)
                    return


# ---- the scheduler -------------------------------------------------------------------------------------------------------
class Busy(Exception):
    """The app cannot start a run right now (one is going): the schedule stays due and is tried again at the next tick."""


class Scheduler:
    """`tick(now)` is the whole logic and has no thread, so tests drive it with a fake clock. `start()` makes the one daemon thread."""

    def __init__(self, app, *, clock=datetime.now, starter=None) -> None:
        self.app = app
        self.clock = clock
        self.starter = starter or start_run
        self.store = Store(app.config, guard=self.run_is_active, clock=clock, refuse=self._refuse_telegram)
        self._starting = False
        self._busy = False
        self.active_run_id = ""
        self.run_ids: set[str] = set()  # every run id this chain of scheduled runs has had, resumes included
        self._chain = False             # a scheduled task (or its automatic resume) is still going
        self._watch: dict | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

    # -- guard 4
    def _refuse_telegram(self) -> None:
        from .ui.telegram_api import refuse_schedule
        refuse_schedule(self.app)

    def run_is_active(self) -> bool:
        """True while the run that a schedule started is still going, its automatic resumes included (each resume has a new run id,
        and between two runs `pending_resume` is set), and for the moment it is starting."""
        if self._starting:
            return True
        return self._chain_live()

    def _chain_live(self) -> bool:
        """Keeps `run_ids` and `_chain` true to what the app is doing. The runner remembers who asked for the last start, so a
        task the person types after the chain ended is never taken for a scheduled one."""
        app = self.app
        rid = getattr(app, "run_id", None)
        pending = bool(getattr(app, "pending_resume", False))
        if rid is None and not pending:
            self._chain = False
            self.run_ids.clear()
            return False
        if rid is not None and rid == self.active_run_id:
            return True
        if not self._chain:
            return False
        if rid is not None and (rid in self.run_ids or rid == self.active_run_id):
            return True
        origin = getattr(getattr(app, "runner", None), "_last_origin", None)
        if isinstance(origin, str) and origin != "schedule":
            self._chain = False
            self.run_ids.clear()
            return False
        if rid is not None:
            self.run_ids.add(rid)  # an automatic resume of the scheduled task
        return True

    # -- life
    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="trigami-schedule", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(2.0)

    def _loop(self) -> None:
        if self._stop.wait(START_DELAY_S):
            return
        while not self._stop.is_set():
            try:
                self.tick(self.clock())
            except Exception:  # noqa: BLE001  (a timer must never stop the app)
                pass
            self._stop.wait(TICK_S)

    # -- one step
    def tick(self, now: datetime) -> str | None:
        """Finish the watched run if it ended; then start at most one due schedule. Returns the id that was started, or None."""
        self._finish_watch(now)
        if getattr(self.app, "update_launching", False):
            return None  # build 83: an update is being launched; nothing new starts (due schedules wait, none is dropped)
        s = self.store.settings()
        if not s["on"] or s["paused"] or self._watch is not None:
            return None
        due = [it for it in self.store.items() if self._due(it, now)]
        due.sort(key=lambda it: it.get("next_run", ""))
        for it in due:
            if self._launch(it, now):
                return it["id"]
            if self._busy:
                return None  # the app is busy: every due schedule waits, none is dropped
        return None

    @staticmethod
    def _due(it: dict, now: datetime) -> bool:
        nxt = _parse(it.get("next_run"))
        return bool(nxt) and not it.get("paused") and nxt <= now

    def run_now(self, sid: str) -> str:
        """"Run now" from the screen: the same start, same switches (off or paused all means nothing runs)."""
        s = self.store.settings()
        if not s["on"]:
            raise ScheduleError("Schedules are turned off. Turn them on first.", 409)
        if s["paused"]:
            raise ScheduleError("All schedules are paused. Resume them first.", 409)
        it = self.store.get(sid)
        if self._watch is not None:
            raise ScheduleError("A scheduled task is already running. Try again when it is done.", 409)
        self._busy = False
        if not self._launch(it, self.clock(), manual=True):
            raise ScheduleError("Trigami is busy with a task right now. Try again when it is done." if self._busy
                                else (self.store.get(sid).get("last_result") or {}).get("text", "It could not start."), 409)
        return sid

    def _launch(self, it: dict, now: datetime, manual: bool = False) -> bool:
        self._busy = False
        with self._lock:
            self._starting = True
            try:
                run_id, chat_id = self.starter(self.app, it)
            except Busy:
                self._busy = True
                return False
            except Exception as exc:  # noqa: BLE001
                words = getattr(exc, "message", None) or str(exc) or "It could not start."
                self._advance(it, now, {"status": "not_started", "text": "Did not start: " + str(words)[:300], "at": _stamp(now)}, manual)
                return False
            finally:
                self._starting = False
            self.active_run_id = run_id
            self.run_ids = {run_id}
            self._chain = True
            self._watch = {"id": it["id"], "run": run_id, "chat": chat_id}
            self._advance(it, now, {"status": "running", "text": "Running now.", "at": _stamp(now), "run": run_id, "chat": chat_id}, manual)
            return True

    def _advance(self, it: dict, now: datetime, result: dict, manual: bool) -> None:
        """Missed runs never stack: the next time is computed from NOW, so any number of missed times is one run."""
        fields = {"last_result": result, "last_run": _stamp(now)}
        if not manual or _parse(it.get("next_run")) is None or _parse(it["next_run"]) <= now:
            nxt = next_after(it["when"], now)
            fields["next_run"] = _stamp(nxt)
            if nxt is None:
                fields["paused"] = True  # a "once" that has happened is finished
        self.store.note(it["id"], **fields)

    def _finish_watch(self, now: datetime) -> None:
        w = self._watch
        if w is None:
            return
        if getattr(self.app, "run_id", None) == w["run"]:
            return
        if self._chain_live():
            return  # the task carries on in a resume: it is the same scheduled task
        self._watch = None
        self.active_run_id = ""
        status, text = "done", "Finished."
        try:
            rec = self.app.chats.get(w["chat"]) if w.get("chat") else None
            turn = ((rec or {}).get("turns") or [{}])[-1]
            st = str(turn.get("status") or "")
            final = " ".join(str(turn.get("final") or "").split())[:240]
            if st in ("canceled", "stopped"):
                status, text = "stopped", "Stopped before it finished."
            elif st and st != "done":
                status, text = st, f"Ended with status: {st}. " + final
            else:
                text = ("Finished. " + final).strip()
        except Exception:  # noqa: BLE001
            pass
        self.store.note(w["id"], last_result={"status": status, "text": text, "at": _stamp(now), "run": w["run"], "chat": w.get("chat", "")})


def scheduler(app) -> Scheduler:
    with app.lock:
        s = getattr(app, "_scheduler", None)
        if s is None:
            s = app._scheduler = Scheduler(app)
        return s


def start_scheduler(app) -> None:
    """Called once at launch (ui/launch.py). Starts the timer thread; it does nothing until the person turns schedules on."""
    scheduler(app).start()


# ---- starting a run (the app side) --------------------------------------------------------------------------------------
def start_run(app, it: dict) -> tuple[str, str]:
    """Start one schedule's task through the runner's normal start, in a NEW chat, with origin "schedule". Returns (run id, chat id).
    Raises Busy when a run is going, ScheduleError, or the runner's own error."""
    from .ui import api as _api, mainmodel as _mm, models_api as _models
    from .ui.store import ApiError
    runner = app.runner
    if app.run_id is not None or runner.job_active or getattr(app, "pending_resume", False):
        raise Busy()  # a run between two automatic resumes still owns the chat
    prev_project = _current_project_name(app)
    try:
        _api._use_named_project(app, it.get("project") or None)
    except ApiError as exc:
        raise ScheduleError(exc.message) from None
    try:
        return _start_in_project(app, it, runner, _mm, _models)
    except BaseException:
        _switch_back(app, _api, prev_project, it.get("project") or None)  # a refused run leaves the person in the project they were in
        raise


def _current_project_name(app):
    """The project the app is in now (None when unknown or when it cannot be named)."""
    try:
        return app.projects.active_id()
    except Exception:
        return None


def _switch_back(app, _api, prev, target) -> None:
    if prev is None or prev == target:
        return
    try:
        _api._use_named_project(app, prev)
    except Exception:
        pass


def _start_in_project(app, it: dict, runner, _mm, _models) -> tuple[str, str]:
    from .ui.store import ApiError
    _mm.sync_saved(app)  # the model is chosen AFTER the project is in place: a chat's pinned backup model is never used by a schedule
    reg, _err, _path = app.registry()
    barred = _mm.fallback_names(app.config, reg)
    want = it.get("model") or ""
    if want and (want not in reg or want in barred):
        raise ScheduleError(f"The model \"{want}\" is not available or is only a backup model. Pick another for this schedule.")
    model = want or _models.model_for_run(app, None)
    if model and model in barred:
        raise ScheduleError("The model that would run this is only a backup model. Pick a main model for this schedule or under Models.")
    if not model and (not app.model or app.model in barred):
        raise ScheduleError("No main model is chosen. Pick one under Models.")
    seen: dict = {}

    def pre_start() -> str:
        was = app.chats.record
        app.chats.reset()
        seen["prev"] = (was, "", [])
        app.chats.begin(it["task"])
        rec = app.chats.record
        seen["chat"] = rec["id"] if rec else ""
        return ""

    try:
        run_id = runner.start(it["task"], model or None, None, None, stream=True, context="", pre_start=pre_start, origin="schedule")
    except ApiError as exc:
        if "prev" in seen and isinstance(seen["prev"], tuple):
            app.chats.restore(seen["prev"])
        if exc.status == 409:
            raise Busy() from None
        raise ScheduleError(exc.message) from None
    return run_id, seen.get("chat", "")


REMOTE_TASK_CHARS = 60


def _short_for_remote(text: object) -> str:
    """A phone or other device sees only the first words of a task, with secrets scrubbed (the full text stays on this computer's screen)."""
    from . import redact
    full = " ".join(str(text or "").split())
    raw = full[:REMOTE_TASK_CHARS + 2048]  # cut first: the scrub is slow on long input
    out = redact.scrub(raw)
    if len(full) > len(raw):
        out = out[:-512]  # a secret split by the cut may be half-scrubbed: drop the tail it could be in
    return out[:REMOTE_TASK_CHARS] + ("..." if len(full) > REMOTE_TASK_CHARS else "")


def view(app, *, full_text: bool = True) -> dict:
    """What the screen shows. `full_text=False` (a caller that is not this computer's own screen): task text is shortened and scrubbed."""
    sch = scheduler(app)
    s = sch.store.settings()
    rows = []
    for it in sch.store.items():
        row = {k: it.get(k) for k in ("id", "name", "task", "project", "model", "when", "paused", "by", "next_run", "last_run", "last_result")}
        row["when_text"] = describe_when(it.get("when") or {})
        if not full_text:
            row["task"] = _short_for_remote(row["task"])
            lr = row.get("last_result")
            if isinstance(lr, dict) and lr.get("text"):
                row["last_result"] = {**lr, "text": _short_for_remote(lr["text"])}
        rows.append(row)
    return {"settings": s, "items": rows, "braveheart": bool(getattr(app, "braveheart", False)),
            "braveheart_warning": BRAVEHEART_WARNING if getattr(app, "braveheart", False) else "",
            "warning_text": BRAVEHEART_WARNING, "not_running_note": NOT_RUNNING_NOTE, "days": list(DAYS),
            "run_active": sch.run_is_active(), "max": MAX_SCHEDULES, "now": _stamp(sch.clock())}


__all__ = ["Store", "Scheduler", "ScheduleError", "Busy", "parse_words", "next_after", "describe_when", "clean_when", "scheduler",
           "start_scheduler", "view", "BRAVEHEART_WARNING", "NOT_RUNNING_NOTE"]
