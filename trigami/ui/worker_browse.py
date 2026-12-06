"""A worker task browsing through the person's own browser (build 51; the owner's decision 3).

A worker run (another AI tool calling `trigami serve-mcp`) happens in a separate program, which cannot reach the browser
extension. With the worker setting `browse_extension` on (off by default; turned on only from the PC's own window with
`confirmed: true`), the worker sends each `browse` call here, to the app, over loopback, signed with a key of its own that
lives in the operating system's secret store. The APP then does the call: it builds a toolbox and a policy for the project
(with the worker's rules), and runs the call through the same Executor and the same policy checks as a run in the window.

* The app, not the request, decides which browser: the project's own browser setting (`ext:<id>`). A project that is not set to
  a paired browser gets an error. The worker setting `projects` (an allow list) and `allow_browse` apply here too.
* Nobody is at a prompt for a worker task, so every question fails closed: a locked card, a password, a post or send, an
  exfiltration check, anything the policy would ASK about, is refused and the worker is told. The only calls that go through
  are the ones the window would also let through without asking.
* The answer says whether a page was read in the person's browser (`ext_read`), so the worker's own policy refuses its other
  ways out (fetch_url, web_search, shell, tool servers) for the rest of that task.
* Stop works as for a run in the window: the app-side browser holds the hub's stop counter from when the task's first call
  made it, and the session ends when the task does (or after ten idle minutes).
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from .. import extbridge, licensing
from ..cli import clean

JOB_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
IDLE_S = 600.0
MAX_SESSIONS = 8
WORKER_TOOLS_HINT = "A worker task cannot answer a question, so a step that needs one is refused."


class _NoOpenChat:
    """The app as a worker run sees it: the same app, but no chat is open. The saved-login context takes its chat id from the open chat, and a
    worker's notice must not be filed under whatever chat the person happens to have open."""

    def __init__(self, app):
        self._app = app
        self.chats = type("_NoChats", (), {"record": None})()

    def __getattr__(self, name):
        return getattr(self._app, name)


def _declined(tool, args, reason):
    return False


class _Session:
    def __init__(self, executor, toolbox, policy) -> None:
        self.executor, self.toolbox, self.policy = executor, toolbox, policy
        self.last = time.monotonic()
        self.lock = threading.Lock()  # one call at a time per task
        self.ended = threading.Event()  # build 77: set when the task ends or is closed; the saved-login vault reads it as "canceled"


class Service:
    def __init__(self, app) -> None:
        self.app = app
        self._lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}

    # ---- sessions ----
    def _sweep(self) -> None:
        now = time.monotonic()
        for k in [k for k, s in self._sessions.items() if now - s.last > IDLE_S]:
            self._close(self._sessions.pop(k))

    @staticmethod
    def _close(sess: _Session) -> None:
        sess.ended.set()
        try:
            sess.toolbox.browser.close()
        except Exception:
            pass

    def close(self, job: str) -> None:
        with self._lock:
            sess = self._sessions.pop(job, None)
        if sess is not None:
            self._close(sess)

    def _make(self, job: str, proj: dict, dev: str, eff) -> _Session:
        from ..audit import AuditLog
        from ..config import audit_log_path
        from ..executor import Executor
        from ..policy import Policy
        from ..tools import Toolbox
        ws = Path(proj["path"])
        toolbox = Toolbox(ws, sandbox_home=Path(self.app.home) / "worker-browse", trust_env=False)
        policy = Policy(ws, settings=eff)
        policy.browse_worker = "allow"  # a worker's rules: anything that would ask is refused instead
        b = toolbox.browser
        b.engine, b.page_cap = eff.browse_engine, eff.browse_page_cap
        b.profile_choice = extbridge.CHOICE_PREFIX + dev
        b.forced_own = False
        b.ext_hub = extbridge.current_hub()
        b.level_fn = policy.browse_level
        b.full_tools = eff.browse_level == "full" and licensing.allows("browse_full")
        toolbox.specs["browse"] = b._browse_spec()
        policy.browse_probe = b.probe
        policy.ext_read_hosts = b.ext_read_hosts
        audit = AuditLog(audit_log_path(self.app.home))
        audit.context.update({"via": "worker-browse", "job": job, "project": clean(proj.get("name", ""))[:60]})
        sess = _Session(Executor(policy, toolbox, _declined, audit=audit), toolbox, policy)
        # Build 77 (W8): the saved-login vault sees this task as a worker run (origin "mcp" -> kind "worker"), under the task's own id,
        # exactly as a run in the window gets its context (session.login_context_for). A worker fills only when the owner turned on
        # "Use saved logins when nobody is watching" and the login is set to "Use without asking, even when nobody is watching"; every
        # other login is refused with `needs_ok` and one notice (never a card). Without this line the kind would be "unknown".
        # The chat id is empty: login_context_for would take it from whatever chat is open in the app, which has nothing to do with this
        # task (a worker's notice must not be filed under it, and no "yes for this chat" can exist for a worker).
        from ..session import login_context_for
        b.vault_ctx = login_context_for(_NoOpenChat(self.app), "worker-" + job, "mcp", False, sess.ended.is_set)
        return sess

    # ---- the call ----
    def handle(self, body: dict) -> tuple[int, dict]:
        from ..mcpserver import settings as wsettings
        from .ext_api import blocked_reason, hub
        try:
            cur = wsettings.load(self.app.home)
        except wsettings.WorkerSettingsError:
            return 503, {"error": "the worker settings could not be read"}
        if not (cur.enabled and cur.allow_browse and cur.browse_extension):
            return 403, {"error": "Browsing through the person's own browser is not switched on for worker tasks (Settings > Connections > Use Trigami as a worker)."}
        job = str(body.get("job") or "")
        if not JOB_RE.fullmatch(job):
            return 400, {"error": "bad task id"}
        op = body.get("op")
        if op == "close":
            self.close(job)
            return 200, {"ok": True}
        if op != "browse":
            return 400, {"error": "unknown operation"}
        why = blocked_reason()
        if why:
            return 403, {"error": why}
        h = hub(self.app)
        proj = self.app.projects.get(str(body.get("project") or ""))
        if proj is None:
            return 404, {"error": "no such project"}
        if cur.projects and proj["id"] not in cur.projects:
            return 403, {"error": "the worker settings do not include this project"}
        dev = extbridge.choice_id(proj.get("browser_profile"))
        if not dev:
            return 409, {"error": "This project's browser is not set to My browser (extension) in the app."}
        args = body.get("args")
        if not isinstance(args, dict):
            return 400, {"error": "args must be an object"}
        if not h.enabled():
            return 409, {"error": "Browser extensions are switched off in Trigami (Settings > Connections)."}
        sites = tuple(cur.browse_extension_sites)
        if not sites:
            return 403, {"error": "No sites are allowed for worker tasks yet. The owner adds them under Settings > Connections > Use Trigami as a worker."}
        with self._lock:
            self._sweep()
            sess = self._sessions.get(job)
            if sess is None:
                if len(self._sessions) >= MAX_SESSIONS:
                    return 429, {"error": "too many tasks are browsing at once"}
                try:
                    from ..session import effective_settings
                    sess = self._make(job, proj, dev, effective_settings(Path(proj["path"]), self.app.home))
                except Exception as exc:
                    return 500, {"error": "the browser could not be set up (" + type(exc).__name__ + ")"}
                self._sessions[job] = sess
        with sess.lock:
            sess.last = time.monotonic()
            # A separate allow list for worker tasks (empty = none): every site this call would look at or go to must be on it.
            info = sess.toolbox.browser.probe(args)
            site = str(info.get("site") or "")
            need = {h for h in (str(info.get("target_host") or ""),) if h}
            if site and site != "this page" and args.get("action") not in ("open", "link", "search"):
                need.add(site)
            for h in sorted(need):
                if not site_listed(h, sites):
                    return 403, {"error": f"{h} is not on the list of sites worker tasks may use (Settings > Connections > Use Trigami as a worker)."}
            res = sess.executor.run("browse", args)
            end_host = _site_of(sess.toolbox.browser)
            if end_host and not site_listed(end_host, sites):   # a redirect or a back step landed somewhere else: nothing from it is returned
                return 403, {"error": f"The page ended up on {end_host}, which is not on the list of sites worker tasks may use, so nothing from it was returned."}
        text = res.text
        if res.status in ("declined", "denied"):
            text = (text + " " if text else "") + WORKER_TOOLS_HINT
        from ..policy import OUTSIDE_SUFFIX  # launch 2.0 (T3, B8): only pages read in the person's own browser count here
        own = {h for h in sess.toolbox.browser.ext_read_hosts if not str(h).endswith(OUTSIDE_SUFFIX)}
        return 200, {"status": res.status, "text": text, "ext_read": bool(own), "hosts": sorted(own)[:20]}


def site_listed(host: str, sites) -> bool:
    """An entry is one exact host, or `*.domain` (the domain and every subdomain)."""
    h = str(host or "").lower()
    return bool(h) and any(h == e or (e.startswith("*.") and (h == e[2:] or h.endswith(e[1:]))) for e in sites)


def _site_of(browser) -> str:
    from urllib.parse import urlsplit
    try:
        return (urlsplit(browser._page.url).hostname or "").lower()
    except Exception:
        return ""


def service(app) -> Service:
    with app.lock:
        s = getattr(app, "_worker_browse", None)
        if s is None:
            s = Service(app)
            app._worker_browse = s
        return s
