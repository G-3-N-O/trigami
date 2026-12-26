"""The terminal view's engine, with no screen code in it.

The TUI is another front end for the same harness the GUI drives, not a second harness. This
module builds the GUI's `GuiApp` (runner, confirm broker, settings, registry) and talks to it
in process: runs go through `Runner`, approvals through `ConfirmBroker`, and every setting
change goes through the same `api.dispatch` handlers the GUI's HTTP routes use, so the
validation is identical. No server is started and no port is opened.

Events come back through `TuiBus`, which stands in for the GUI's SSE broadcaster. It calls a
sink function directly on the thread that published, so a full queue can never drop an
approval request.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import __version__, brand
from ..cli import clean
from ..history import HistoryStore, add_turn, branch, call_path, new_record
from ..ui.api import Raw, Request, dispatch
from ..ui.broker import ConflictError
from ..ui.chats import notes_of
from ..ui.state import GuiApp, check_phrase
from ..ui.store import ApiError


class TuiError(Exception):
    """A problem to show the user in one line."""


class TuiBus:
    """Drop-in for the GUI's Broadcaster: only `publish` is used by the shared code."""

    def __init__(self, handler: Callable[[str, dict], None]) -> None:
        self._handler = handler
        self._n = 0
        self._lock = threading.Lock()

    def publish(self, kind: str, data: dict) -> int:
        with self._lock:
            self._n += 1
            n = self._n
        self._handler(kind, data)
        return n


@dataclass(frozen=True)
class Command:
    name: str
    usage: str
    summary: str
    advanced: bool = False  # listed under /advanced detail rather than the short list


COMMANDS: tuple[Command, ...] = (
    Command("help", "/help [topic]", "Open help, or one topic"),
    Command("settings", "/settings", "Open Settings"),
    Command("extensions", "/extensions [on|off|theme NAME]", "Extra tools and colors: list them, turn one on for this project (you see what it asks for first)"),
    Command("license", "/license [activate KEY|trial|check|buy|renew|deactivate]", "Your plan (Free, Pro, Business): status, enter a key, start the trial"),
    Command("memory", "/memory [clear project|global]", "Show what the assistant remembers across chats (saved notes); clear one file"),
    Command("remember", "/remember [project:] TEXT", "Save a note to Memory yourself (every project, or just this one with project:). Never sent to the model"),
    Command("wisdom", "/wisdom TEXT  or  /wisdom PROBLEM -> FIX", "Teach the assistant a lesson yourself; it is used at once. Never sent to the model"),
    Command("skill", "/skill NAME  or  /skill (editor)", "Read a skill (scrollable), or with no name open an editor to write one: first line name: description, the steps below it. Never sent to the model"),
    Command("machines", "/machines", "Other computers the model may reach over SSH: add, test, turn on"),
    Command("braveheart", "/braveheart on|off", "Turn off every rule, prompt and the OS sandbox (off restores your settings)"),
    Command("private", "/private on|off", "Private mode: a fallback hand-off sends only a short scrubbed question, after you approve the exact text"),
    Command("sandbox", "/sandbox on|off|network block|allow|setup|remove", "Turn the OS sandbox on or off; network block or allow sets whether sandboxed commands get a network (setup/remove: the Windows block, asks for administrator approval once)"),
    Command("model", "/model [name]", "Show the models, or switch to one"),
    Command("reasoning", "/reasoning [level]", "Show or set this model's reasoning level: low, medium, high or default"),
    Command("advanced", "/advanced", "Show or hide the activity panel and details"),
    Command("sessions", "/sessions", "List saved conversations"),
    Command("resume", "/resume N", "Continue saved conversation N"),
    Command("branch", "/branch N [turn]", "Start a new conversation from the first TURN turns of N"),
    Command("new", "/new", "Start a fresh conversation"),
    Command("folder", "/folder PATH", "Pick the project folder"),
    Command("cancel", "/cancel", "Stop the running task"),
    Command("usage", "/usage [details] [day|week|month]", "Work done locally, tokens and dollars saved (estimates)", True),
    Command("rig", "/rig", "My rig: your model, engine and harness, and this PC (/rig score: the Rig Score)"),
    Command("setup", "/setup [rescan|N|register N|confirm]", "Find a model and engine for this PC (nothing is downloaded)"),
    Command("eyes", "/eyes", "Eyes (the screen helper) is in the app window", True),
    Command("about", "/about", "Version and build"),
    Command("clear", "/clear", "Clear the screen (the conversation is kept)"),
    Command("quit", "/quit", "Leave Trigami"),
)


def parse_command(text: str) -> tuple[str, str] | None:
    """('name', 'argument text') for a line that starts with /, else None."""
    t = text.strip()
    if not t.startswith("/") or t.startswith("//"):
        return None
    name, _sep, rest = t[1:].partition(" ")
    return name.lower(), rest.strip()


def skill_page(x: dict, skill_md: str = "") -> str:
    """The readable page for /skill NAME: name, status and source, description, a note when it has scripts, the file list and the
    SKILL.md text. Plain text; every line is passed through `clean` so nothing in a skill can drive the terminal."""
    lines = [str(x.get("name") or ""), f"Status: {x.get('status') or '?'}    Source: {x.get('source') or '?'}", "",
             "Description", str(x.get("description") or "(none)"), ""]
    if x.get("has_code"):
        lines += ["Contains scripts or commands: Trigami never runs them. Approve it only on the web Wisdom screen, Skills tab, after reading them.", ""]
    files = [f for f in (x.get("files") or []) if isinstance(f, dict)]
    lines.append(f"Files ({len(files)})")
    lines += [f"  {f.get('path')}" + (f"  ({f.get('size')} bytes)" if f.get("size") else "") + ("  [script]" if f.get("is_code") else "")
              for f in files[:80]]
    lines += ["", "SKILL.md", "-" * 40, skill_md.strip("\n") or "(empty)"]
    return clean("\n".join(lines))


def skill_paste_line(text: str) -> str:
    """A multi-line paste into the one-line prompt, kept as one line with the line breaks written as backslash-n (the form /skill
    reads), so a pasted skill needs no typed \\n."""
    parts = [p.rstrip() for p in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while parts and not parts[0].strip():
        parts.pop(0)
    while parts and not parts[-1].strip():
        parts.pop()
    return "\\n".join(parts)


def find_command(name: str) -> Command | None:
    exact = [c for c in COMMANDS if c.name == name]
    if exact:
        return exact[0]
    prefix = [c for c in COMMANDS if c.name.startswith(name)]
    return prefix[0] if len(prefix) == 1 else None


def summarize_call(name: str, args: object) -> str:
    """One short line for a tool call (no file contents)."""
    if not isinstance(args, dict):
        return ""
    for key in ("command", "path", "url"):
        if isinstance(args.get(key), str):
            return " ".join(args[key].split())[:90]
    if name == "plan":
        return str(args.get("action", ""))
    return ""


def finish_check_line(d: object) -> str:
    """Build 74: the one line a finish_check event prints (the same words as the browser's activity feed, ui/static/activity.js).
    The list of requirements without proof is already in the final answer, so only the summary goes in the chat."""
    d = d if isinstance(d, dict) else {}
    if str(d.get("status") or "") == "skipped":
        why = " ".join(str(d.get("skipped") or "").split())[:160]
        return "Finish check skipped" + (": " + why if why else "")
    try:
        total = int(d.get("total") or 0)
        nv = int(d.get("not_verified") or 0)
        have = int(d["with_evidence"]) if d.get("with_evidence") is not None else max(0, total - nv)
    except (TypeError, ValueError):
        return "Finish check: no requirements were listed."
    if total <= 0:
        return "Finish check: no requirements were listed."
    if nv > 0:
        return f"Finish check: {have} of {total} requirements have evidence; {nv} not verified"
    return "Finish check: the 1 requirement has evidence." if total == 1 else f"Finish check: all {total} requirements have evidence."


def safety_lines(policy: dict) -> list[str]:
    """The effective policy as plain lines for the Safety tab (read only)."""
    s = policy.get("settings", {})
    names = {"safe": "Safe (asks before anything risky)", "trusted-machine": "Trusted machine (asks far less)"}
    out = [f"Safety level: {names.get(s.get('profile'), s.get('profile'))}"]
    for key, label in (("shell", "Shell commands"), ("web", "Web requests"), ("web_methods", "Web POST and other methods"),
                       ("local_network", "Local network"), ("escalation", "Hand stuck tasks to a stronger model")):
        value = s.get(key)
        out.append(f"{label}: {('on' if value else 'off') if isinstance(value, bool) else value}")
    out.append(f"Ask before commands that change folders: {'on' if s.get('ask_on_folder_change') else 'off'}")
    levels = {"off": "off (asks once per session, then look only)", "look": "look only", "full": "full"}
    out.append(f"Web browsing: {levels.get(s.get('browse_level', 'off'), s.get('browse_level'))}, page cap {s.get('browse_page_cap', 30)}")
    st = policy.get("sandbox_status") or {}
    sb = s.get("sandbox", "on")
    out.append("OS sandbox: " + sb + ("" if sb == "off" or st.get("available", True) else " (" + str(st.get("reason", "not available here")) + ")"))
    if sb == "on":
        net = st.get("network") or {}
        out.append("Sandbox network: " + s.get("sandbox_network", "block") + (" (blocked)" if net.get("blocked") else " (" + str(net.get("note", "")) + ")"))
    auto = [t for t, on in (s.get("auto_allow") or {}).items() if on]
    out.append("Runs without asking: " + (", ".join(auto) if auto else "nothing"))
    roots = policy.get("roots") or []
    out.append("Folders it may use:")
    for r in roots[:8]:
        out.append(f"  {r.get('mode', '?'):>2}  {r.get('path', '')}")
    out.append(f"Policy file: {policy.get('path', '')}")
    return [clean(x) for x in out]


class Backend:
    """GuiApp plus saved conversations, ready for a screen to drive."""

    def __init__(self, *, home: Path | str | None = None, models_arg: str | None = None, model: str | None = None,
                 workspace: str | Path | None = None, trust_env: bool = True) -> None:
        self.sink: Callable[[str, dict], None] | None = None
        self.bus = TuiBus(self._on_bus)
        self.app = GuiApp(home=Path(home) if home else None, models_arg=models_arg, model=model,
                          workspace=workspace, trust_env=trust_env, bus=self.bus)
        self.history = HistoryStore(self.app.home)
        self.record: dict | None = None  # the conversation being added to
        self._task = ""
        self._tools: list[str] = []
        self._paths: list[str] = []
        self._lock = threading.Lock()

    # ---- the GUI's handlers, in process --------------------------------------------------
    def api(self, method: str, path: str, body: object = None, query: dict | None = None):
        try:
            res = dispatch(self.app, Request(method, path, query or {}, body))
        except ApiError as exc:
            raise TuiError(exc.message) from None
        return res if isinstance(res, Raw) else res[1]

    def snapshot(self) -> dict:
        return self.app.snapshot()

    # ---- runs -------------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self.app.run_id is not None

    def start_run(self, task: str) -> str:
        with self._lock:
            if self.record is None:
                self.record = new_record(self.app.model or "", str(self.app.workspace))
            context = ""
            if self.record["turns"]:
                from ..history import context_for
                context = context_for(self.record)
            self._task, self._tools, self._paths = task, [], []
        pics: list[str] = []
        model = None
        try:
            from .. import attachments
            from ..ui import models_api
            pics = attachments.from_text(self.app.workspace, task)  # a picture path typed in the message
            model = models_api.model_for_run(self.app, None)
            need = models_api.check_run_pictures(self.app, model, pics)
            if need is not None:
                rec = need["recommended"]
                raise TuiError(need["message"] + f" Try {rec['name']}: {rec['how']}")
            if pics:
                task = task.rstrip() + "".join(f"\n[picture: {p}]" for p in pics)
                self._task = task
        except TuiError:
            raise
        except Exception:
            pics = []  # a picture that cannot be read must never stop the message
        try:
            self.app.runner.chat_record = lambda: self.record  # the runner checks this chat's turns for a screen read
            return self.app.runner.start(task, model, stream=True, context=context, attachments=pics, origin="ui")  # typed at this computer
        except ApiError as exc:
            raise TuiError(exc.message) from None

    def cancel(self) -> bool:
        return self.app.runner.cancel()

    def answer(self, confirm_id: str, approved: bool, choice: str | None = None) -> bool:
        """Resolve a pending approval. False when it was already resolved."""
        try:
            self.app.broker.answer(confirm_id, bool(approved), choice=choice)
            return True
        except (ConflictError, KeyError):
            return False

    def set_braveheart(self, on: bool) -> None:
        """Braveheart on or off for this process. The caller has shown the warning. Never saved."""
        self.app.set_braveheart(bool(on))

    def braveheart(self, phrase: str) -> bool:
        """Turn braveheart on for this process, only for the exact typed phrase. Never saved."""
        if not check_phrase(phrase):
            return False
        self.app.set_braveheart(True)
        return True

    def shutdown(self) -> None:
        """Window closed: pending approvals resolve as deny and the run is canceled."""
        self.app.shutdown()

    # ---- events -----------------------------------------------------------------------------------
    def _on_bus(self, kind: str, data: dict) -> None:
        if kind == "agent" and data.get("kind") == "tool":
            name = str((data.get("data") or {}).get("name", ""))
            if name and name != "plan":
                self._tools.append(name)
                self._paths.append(call_path((data.get("data") or {}).get("args")))  # build 76 (item 167)
        elif kind == "run_end":
            self._record_turn(data)
        sink = self.sink
        if sink is not None:
            sink(kind, data)

    def _record_turn(self, summary: dict) -> None:
        with self._lock:
            rec = self.record
            if rec is None or not self._task:
                return
            add_turn(rec, self._task, str(summary.get("final", "")), str(summary.get("status", "")),
                     int(summary.get("steps") or 0), self._tools, None, summary.get("card"), "", str(summary.get("run") or ""),
                     summary.get("used_memory") is True, summary.get("desktop_read") is True, self._paths, notes=notes_of(self.app, summary))
            rec["model"] = self.app.model or rec["model"]
            self._task = ""
            try:  # build 64: the Memory chat index (task and answer, redacted); Private mode indexes nothing. Before the save.
                from ..memory_db import index_last_turn
                settings = self.app.settings_for(Path(rec["workspace"]) if rec.get("workspace") else None)
                index_last_turn(self.app.home, rec, private=settings is None or bool(settings.private_mode))
            except Exception:
                pass
            self.history.save(rec)

    # ---- conversations -------------------------------------------------------------------------------
    def new_conversation(self) -> None:
        with self._lock:
            self.record = None

    def sessions(self) -> list[dict]:
        return self.history.list()

    def resume(self, sid: str) -> dict:
        rec = self.history.load(sid)
        if rec is None:
            raise TuiError("that conversation is missing or damaged")
        with self._lock:
            self.record = rec
        return rec

    def branch_from(self, sid: str, upto: int | None = None) -> dict:
        rec = self.history.load(sid)
        if rec is None:
            raise TuiError("that conversation is missing or damaged")
        out = branch(rec, len(rec["turns"]) if upto is None else upto)
        with self._lock:
            self.record = out
        return out

    # ---- help -----------------------------------------------------------------------------------------
    def help_topics(self) -> list[dict]:
        topics = self.api("GET", "/api/help")
        return sorted(topics, key=lambda t: t.get("order", 100))

    def help_page(self, slug: str) -> str:
        res = self.api("GET", f"/api/help/{slug}")
        return res.data.decode("utf-8", "replace") if isinstance(res, Raw) else ""

    def find_topic(self, query: str) -> dict | None:
        q = query.strip().lower()
        if not q:
            return None
        topics = self.help_topics()
        for t in topics:
            if q in (t["slug"], t["title"].lower()):
                return t
        for t in topics:
            if t["slug"].startswith(q) or q in t["title"].lower() or q in t["slug"]:
                return t
        return None

    # ---- small views -------------------------------------------------------------------------------------
    def about_lines(self) -> list[str]:
        about = self.api("GET", "/api/about")
        return [*about["lines"], f"Python {about['python']} on {about['platform']}"]

    @staticmethod
    def version_text() -> str:
        return f"{brand.PRODUCT_NAME} {__version__} (build {brand.BUILD})"
