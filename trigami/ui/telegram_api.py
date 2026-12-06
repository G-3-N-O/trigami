"""Start tasks from Telegram (build 69, package B2; Hermes gap item 2).

A plug-in module (loaded by the route loader in api.py). The paired Telegram chat can start a task the same way the owner types
one in the page. The owner's ruling: a task started this way behaves exactly like one typed, Braveheart included when Braveheart is
on. That is how a run is started, not a Braveheart rule change.

Guards (all required):
  1. Off until turned on at this computer's own screen. The switch route is local-only (no `remote_ok`, strict name, so the
     home-network switch never unlocks it) and the saved switch is bound to the paired chat id: forgetting the phone, a new bot, a new
     pairing or turning phone approvals off all turn it off again.
  2. Only the one paired private chat (message chat id AND sender id) starts anything. Every other message is ignored and logged as
     one fixed-word audit line (no content, no reply), at most one line a minute.
  3. With Braveheart off the run follows the normal safety settings: the approval card goes to the chat as today, and a question
     nobody answers in time counts as "no" (the broker's timeout is always a deny).
  4. A run started from Telegram reports `run_origin(app) == "telegram"`. The schedule module must call `refuse_schedule(app)` (or
     test `run_origin`) before it creates, changes or deletes a schedule and refuse when it says "telegram". The origin is set before
     the run starts and stays until the whole task, resumes included, has ended.
  6. The turn-on screen says, when Braveheart is on: BRAVEHEART_WARNING.
  7. Nothing here touches the hard-deny set or the protected settings folder: the run is started by `api.start_queued`, which
     is the function a waiting message uses, so every gate of a typed task applies.

Messages sent to the chat are plain text, scrubbed with redact.scrub, cleaned of invisible characters and cut to one message.

  GET  /api/telegram/intake    {available, enabled, braveheart, warning, per_hour, max_chars, reason}
  POST /api/telegram/intake    {enabled: bool}      the switch (this computer's own screen only)
"""

from __future__ import annotations

import threading
import time
from collections import deque

from ..cli import clean
from .store import ApiError

CFG_KEY = "telegram_intake"
MAX_INCOMING_CHARS = 2000   # a longer message is refused, not cut
MAX_TASKS_PER_HOUR = 10     # tasks started from the phone in a sliding hour
FINAL_CHARS = 1500          # the final answer is shortened to this
STRANGER_AUDIT_EVERY_S = 60.0
WATCH_MAX_S = 12 * 3600.0
BRAVEHEART_WARNING = "Tasks started this way run with Braveheart's allow-all setting, like tasks you type."

HELP = ("Trigami commands\n"
        "Just write a task and I start it in the current project.\n"
        "/new <task>  start the task in a fresh chat\n"
        "/status  what is happening now\n"
        "/stop  stop the task that is running\n"
        "/projects  list your projects\n"
        "/use <name>  switch project (only while nothing runs)")


def safe_text(text: object) -> str:
    """What may be sent to the chat: secrets scrubbed, invisible characters shown, one message long."""
    from .. import redact
    from .phone import MAX_TEXT, phone_clean
    full = str(text)
    out = redact.scrub(full[:MAX_TEXT * 2])  # cut first: the scrub is slow on long input
    if len(full) > MAX_TEXT * 2:
        out = out[:-512]  # a secret split by the cut may be half-scrubbed: drop the tail it could be in
    return phone_clean(out)[:MAX_TEXT]


def run_origin(app) -> str:
    """"telegram" while a run, or a resume of it, was started from Telegram; "" otherwise. The schedule module asks this."""
    try:
        bridge = getattr(app, "_phone", None)
        return "telegram" if bridge is not None and bridge.intake.origin_active() else ""
    except Exception:
        return ""


def refuse_schedule(app) -> None:
    """For the schedule module: call before creating, changing or deleting a schedule. Raises 403 for a Telegram-started run."""
    if run_origin(app) == "telegram":
        raise ApiError(403, "A task started from Telegram cannot create, change or delete schedules. Do that in the Trigami window on your computer.")


def refuse_switch(app) -> None:
    """For the switch route: the Telegram switch cannot be turned on or off while a Telegram-started run, or its resume, is active."""
    try:
        from ..schedule import scheduler
        scheduled = scheduler(app).run_is_active()
    except Exception:
        scheduled = True  # fail closed: when the scheduler cannot be asked, assume a scheduled task is running
    if scheduled:
        raise ApiError(403, "A scheduled task is running. Turn the Telegram switch on or off when it has finished.")
    if run_origin(app) == "telegram":
        raise ApiError(403, "A task started from Telegram cannot turn the Telegram switch on or off. Do that in the Trigami window on your computer.")


class TelegramIntake:
    def __init__(self, bridge) -> None:
        self.b = bridge
        self.app = bridge.app
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._times: deque = deque()          # monotonic times of started tasks
        self._starting = False
        self._origin = False
        self._start_lock = threading.Lock()
        self._last_stranger = -1e9
        self._strangers = 0
        self._watcher: threading.Thread | None = None

    # ---- the switch ---------------------------------------------------------------------------------------
    def _cfg(self) -> dict:
        v = self.app.config.load().get(CFG_KEY)
        return v if isinstance(v, dict) else {}

    def enabled(self) -> bool:
        cfg = self._cfg()
        chat = self.b._chat_id()
        return bool(cfg.get("enabled")) and chat is not None and cfg.get("chat") == chat and not isinstance(cfg.get("chat"), bool)

    def turn_on(self) -> None:
        from .phone import PhoneError
        chat = self.b._chat_id()
        if chat is None or not self.b._token():
            raise PhoneError("Connect your phone first (Settings > Phone and alerts), then come back here.")
        if not self.b.active():
            raise PhoneError("Turn on \"Send approval questions to my phone\" first. Questions that need your OK go to your phone, and a "
                             "question nobody answers counts as no.")
        self.b.reset_offset()  # anything said before the switch went on is skipped, never run as a task
        self.app.config.update(CFG_KEY, {"enabled": True, "chat": chat})
        self.b._ensure_threads()

    def turn_off(self) -> None:
        if self._cfg().get("enabled") or self._cfg().get("chat") is not None:
            self.app.config.update(CFG_KEY, {"enabled": False, "chat": None})

    def view(self) -> dict:
        paired, active = self.b._chat_id() is not None, self.b.active()
        why = "" if active else ("Connect your phone and turn on approval questions first." if not paired
                                 else "Turn on \"Send approval questions to my phone\" first.")
        return {"available": active, "reason": why, "enabled": self.b.intake_on(),
                "braveheart": bool(getattr(self.app, "braveheart", False)), "warning": BRAVEHEART_WARNING,
                "per_hour": MAX_TASKS_PER_HOUR, "max_chars": MAX_INCOMING_CHARS}

    def shutdown(self) -> None:
        """The listener stopped: end any task watcher. A fresh event serves the next start."""
        with self._lock:
            old, self._stop = self._stop, threading.Event()
        old.set()

    # ---- strangers --------------------------------------------------------------------------------------
    def stranger(self) -> None:
        """A message or tap from any chat but the paired one: no reply, one audit line a minute (a flood cannot fill the log)."""
        with self._lock:
            self._strangers += 1
            now = time.monotonic()
            if now - self._last_stranger < STRANGER_AUDIT_EVERY_S:
                return
            self._last_stranger = now
        self.audit("telegram_ignored", "deny", "a message from a chat that is not the paired one was ignored")

    def audit(self, what: str, verdict: str, reason: str) -> None:
        from ..audit import AuditLog
        from ..config import audit_log_path
        try:
            AuditLog(audit_log_path(self.app.home)).record(what, {}, verdict=verdict, auto_allowed=False, confirmed=True, reason=reason)
        except Exception:
            pass

    # ---- origin ---------------------------------------------------------------------------------------
    def origin_active(self) -> bool:
        with self._lock:
            if self._starting:
                return True
            if not self._origin:
                return False
            if getattr(getattr(self.app, "runner", None), "_last_origin", "telegram") != "telegram":
                self._origin = False  # the runner's last start came from somewhere else (a queued typed task): not a Telegram run
                return False
            if self.app.run_id is None and not getattr(self.app, "pending_resume", False):
                self._origin = False
                return False
            return True

    # ---- one message from the paired chat ------------------------------------------------------------------
    def reply(self, text: str) -> None:
        self.b.intake_reply(text)

    def handle(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if len(text) > MAX_INCOMING_CHARS:
            self.reply(f"That message is too long ({len(text)} characters). The most I take is {MAX_INCOMING_CHARS}. Please shorten it.")
            return
        if text.startswith("/"):
            word, _, rest = text.partition(" ")
            cmd = word.split("@", 1)[0].lower()
            self._command(cmd, rest.strip())
            return
        if self.app.run_id is not None or getattr(self.app, "pending_resume", False):
            try:  # a task works: plain text is a hint to it (as before intake existed)
                self.app.runner.send_hint(text)
                self.reply("Sent to the model as a hint.")
            except Exception:
                self.reply("A task is working right now. Send /stop to stop it, or wait for the answer.")
            return
        self._begin(text, fresh_chat=False)

    def _command(self, cmd: str, rest: str) -> None:
        if cmd == "/status":
            self.reply(self._status_text())
        elif cmd == "/projects":
            self.reply(self._projects_text())
        elif cmd == "/stop":
            self._spawn(self._do_stop)
        elif cmd == "/use":
            self._spawn(lambda: self._do_use(rest))
        elif cmd == "/new":
            if not rest:
                self.reply("Write the task after /new, for example: /new tidy the notes folder")
            else:
                self._begin(rest, fresh_chat=True)
        else:  # /help, /start and anything else (/job, /compact...) is never a task
            self.reply(HELP)

    def _spawn(self, fn) -> None:
        t = threading.Thread(target=self._safely, args=(fn,), name="trigami-telegram-intake", daemon=True)
        t.start()

    def _safely(self, fn) -> None:
        try:
            fn()
        except ApiError as exc:
            self.reply(exc.message)
        except Exception:
            self.reply("That did not work. Try again at the computer.")

    # ---- the commands ---------------------------------------------------------------------------------
    def _status_text(self) -> str:
        proj = self.app.projects.active()
        name = clean(proj["name"]) if proj else "(none)"
        if self.app.run_id is not None:
            return f"A task is working in {name}." + (" Braveheart is on." if getattr(self.app, "braveheart", False) else "")
        if getattr(self.app, "pending_resume", False):
            return f"A task is about to carry on in {name}."
        return f"Nothing is running. Current project: {name}."

    def _projects_text(self) -> str:
        active = self.app.projects.active_id()
        rows = [("* " if p.get("id") == active else "- ") + clean(str(p.get("name", ""))) for p in self.app.projects.all()[:25]]
        return "Projects (* is current)\n" + ("\n".join(rows) if rows else "none yet") + "\nSwitch with /use <name>."

    def _do_stop(self) -> None:
        if self.app.run_id is None and not getattr(self.app, "pending_resume", False):
            self.reply("Nothing is running.")
            return
        from . import api
        api.post_cancel(self.app, None)
        self.reply("Stopped.")

    def _do_use(self, name: str) -> None:
        if not name:
            self.reply("Write the project name after /use. /projects lists them.")
            return
        if self.app.run_id is not None:
            self.reply("A task is working. Send /stop first, then switch.")
            return
        from . import api
        api._use_named_project(self.app, name)
        proj = self.app.projects.active()
        self.reply("Now using " + clean(proj["name"] if proj else name) + ".")

    # ---- starting a task ---------------------------------------------------------------------------------
    def _begin(self, task: str, *, fresh_chat: bool) -> None:
        now = time.monotonic()
        with self._lock:
            while self._times and now - self._times[0] > 3600.0:
                self._times.popleft()
            if len(self._times) >= MAX_TASKS_PER_HOUR:
                self.audit("telegram_rate_limited", "deny", "too many tasks started from Telegram this hour")
                self.reply(f"That is {MAX_TASKS_PER_HOUR} tasks in the last hour, the most I start from here. Try again later or use the computer.")
                return
            if self._starting:
                self.reply("I am still starting the last task. Try again in a moment.")
                return
            self._times.append(now)
        self._spawn(lambda: self._start(task, fresh_chat))

    def _start(self, task: str, fresh_chat: bool) -> None:
        from . import api
        app = self.app
        if not self._start_lock.acquire(blocking=False):
            self.reply("I am still starting the last task. Try again in a moment.")
            return
        started = False
        try:
            with self._lock:
                self._starting = True   # set BEFORE the run exists: its first tool call must already see the origin
            try:
                if app.run_id is not None or getattr(app, "pending_resume", False):
                    self.reply("A task is working right now. Send /stop to stop it, or wait for the answer.")
                    return
                app.runner.wait_if_stopping()
                if fresh_chat:
                    api.post_chat_new(app, None)
                api._mainmodel.sync_saved(app)
                run_id = api.start_queued(app, {"task": task}, origin="telegram")
                started = True
            except ApiError as exc:
                self.reply(exc.message)
                return
            finally:
                with self._lock:
                    self._starting = False
                    if started:
                        self._origin = True
            self.audit("telegram_task_started", "allow", "a task was started from the paired Telegram chat")
            proj = app.projects.active()
            words = f"Started in {clean(proj['name']) if proj else 'the current project'}."
            if getattr(app, "braveheart", False):
                words += " Braveheart is on: " + BRAVEHEART_WARNING
            self.reply(words + " I will send the answer here when it is done.")
            self._watch(run_id)
        finally:
            self._start_lock.release()

    # ---- the answer ---------------------------------------------------------------------------------------
    def _watch(self, first_run: str) -> None:
        t = threading.Thread(target=self._watch_main, args=(first_run,), name="trigami-telegram-watch", daemon=True)
        with self._lock:
            self._watcher = t
        t.start()

    def _watch_main(self, first_run: str) -> None:
        app = self.app
        stop = self._stop
        seen = {first_run}
        end = time.monotonic() + WATCH_MAX_S
        while not stop.is_set() and time.monotonic() < end:
            rid = app.run_id
            if rid is not None:
                if getattr(app.runner, "run_origins", {}).get(rid) == "telegram":
                    seen.add(rid)  # only a run Telegram asked for (an automatic resume keeps it); a queued screen run is never adopted
            elif not getattr(app, "pending_resume", False):
                break
            stop.wait(0.5)
        else:
            return
        with self._lock:
            self._origin = False
        last = getattr(app, "last_run", None)
        if isinstance(last, dict) and last.get("run") in seen and last.get("origin") == "telegram":
            self.reply(self.final_text(last))

    def final_text(self, summary: dict) -> str:
        from .runner import run_end_words
        status, final, steps = str(summary.get("status", "")), str(summary.get("final", "")).strip(), int(summary.get("steps") or 0)
        words = run_end_words(status, steps, final)
        screen = summary.get("desktop_read") is True  # a screen-read run sends its status and the link only, never the answer
        body = words if not (status == "done" and final) or screen else "Done.\n\n" + final
        if len(body) > FINAL_CHARS:
            body = body[:FINAL_CHARS].rstrip() + "\n[shortened]"
        link = self._link()
        return body + (f"\n\nOpen in Trigami: {link}" if link else "")

    def _link(self) -> str:
        try:
            from ..notify.notifier import known_address, link_for
            base = known_address(self.app)
            if not base:
                return ""
            rec = self.app.chats.record
            return base + link_for(rec["id"] if rec else "")
        except Exception:
            return ""


# ---- routes ---------------------------------------------------------------------------------------------
def _bridge(app):
    from .phone_api import bridge
    return bridge(app)


def get_intake(app, req):
    return 200, _bridge(app).intake.view()


def post_intake(app, req):
    from .phone import PhoneError
    b = req.body if isinstance(req.body, dict) else {}
    if not isinstance(b.get("enabled"), bool):
        raise ApiError(400, "enabled must be true or false")
    if b["enabled"]:  # turning it ON lets messages from outside the home network start tasks: this computer's own screen only (STRICT_ALWAYS)
        from . import localaccess
        localaccess.require_local(app, localaccess.strict("telegram", "intake_on"), {"path": req.path})
    refuse_switch(app)
    br = _bridge(app)
    try:
        if b["enabled"]:
            br.intake.turn_on()
        else:
            br.intake.turn_off()
    except PhoneError as exc:
        raise ApiError(400, clean(exc)) from None
    br.intake.audit("telegram_intake_on" if b["enabled"] else "telegram_intake_off", "allow", "changed at this computer's own screen")
    app.bus.publish("settings_changed", {"section": "phone"})
    return 200, br.intake.view()


ROUTES = [
    ("GET", r"/api/telegram/intake", get_intake),
    ("POST", r"/api/telegram/intake", post_intake),
]
