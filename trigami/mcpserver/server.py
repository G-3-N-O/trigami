"""The MCP server itself: newline-delimited JSON-RPC 2.0 on stdin and stdout, standard library only.

stdout belongs to the protocol. Everything else (logs, warnings, a stray print from any library)
goes to stderr, and nothing in here ever reads a terminal. The server starts only because a client
launched `trigami serve-mcp`; it opens no port.
"""

from __future__ import annotations

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import __version__, brand
from .engine import WorkerEngine, WorkerError
from . import settings as wsettings

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_LINE_BYTES = 4_000_000
DEFAULT_WAIT_S = 45  # under the 60 s tool timeout Codex uses unless the user raises it
MAX_WAIT_S = 14400  # the schema ceiling (240 minutes, the most max_minutes allows); the owner's max_minutes cuts it down per call
WAIT_SLACK_S = 30  # so a task stopped by its own time limit still returns its result in the same call

SAFETY_NOTE = ("Trigami runs the task under its OWN saved safety settings (sandbox, folders, shell and web rules, "
               "approvals). This tool has no argument that can change them, and a step that needs the user's "
               "approval is refused and reported back, never approved.")

_DETAIL = {"type": "boolean", "description": "true returns the full record (every changed file, full approval "
           "records, activity, the whole answer) instead of the short digest. Default false."}

_TASK_PROPS = {
    "task": {"type": "string", "description": "A bounded job in plain language, for example 'write unit tests for "
             "parser.py' or 'summarize the errors in logs/app.log'. Give file paths relative to the project."},
    "project": {"type": "string", "description": "Name of a project already set up in Trigami (see list_projects). "
                "Optional; the default project is used when omitted. A folder path is not accepted."},
    "model": {"type": "string", "description": "Name of a model from list_models. Optional."},
    "max_steps": {"type": "integer", "minimum": 1, "description": "Upper limit on model steps. Trigami's owner sets a cap."},
}


def _tool(name: str, description: str, props: dict, required: tuple[str, ...] = (), *, read_only: bool = False) -> dict:
    return {
        "name": name, "description": description,
        "inputSchema": {"type": "object", "properties": props, "required": list(required), "additionalProperties": False},
        "annotations": {"readOnlyHint": read_only, "openWorldHint": False},
    }


TOOLS = [
    _tool("run_task",
          "Hand a bounded task to Trigami, which runs it on the user's local model and returns a short digest: the "
          "outcome, the files it changed, any test result, refused steps and the start of the final answer. Good for "
          "mechanical work: tests, summaries, log triage, small refactors. Set wait_seconds to the task's expected "
          "length; one call usually returns the finished result. If it takes longer you get a task_id back; wait "
          "again with task_status. " + SAFETY_NOTE,
          {**_TASK_PROPS, "wait_seconds": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_S,
                                           "description": f"How long to wait for the result (default {DEFAULT_WAIT_S}). "
                                           "Set it to the task's expected length; it is capped at the owner's time "
                                           "limit for a task. The client's tool timeout must be longer."},
           "detail": _DETAIL},
          ("task",)),
    _tool("start_task", "Start a task and return a task_id at once; check it with task_status. Same arguments and "
          "same safety rules as run_task. " + SAFETY_NOTE, _TASK_PROPS, ("task",)),
    _tool("task_status",
          "State of a task started in this session. Returns the short digest when it is finished (detail: true for "
          "everything). Set wait_seconds to the time you expect it to need; one call usually returns the finished result.",
          {"task_id": {"type": "string"},
           "wait_seconds": {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_S,
                            "description": "How long to wait. Capped at the owner's time limit for a task."},
           "detail": _DETAIL},
          ("task_id",), read_only=True),
    _tool("start_job",
          "Hand Trigami a LONG goal (a small app, a feature across several files). Trigami's planner cuts it into "
          "milestones; each one is built by the local model, checked by the harness (a plan step is done only when "
          "the work shows it, a reviewer reads the diff, and the milestone's own test command must pass) and saved "
          "as a git commit; a failed milestone is rolled back and retried. Returns a job_id at once; the job runs in "
          "the background for as long as it needs, within its caps. Needs git in the project folder (Trigami makes the "
          "repository if there is none). Check it with job_status; stop it with cancel_task. " + SAFETY_NOTE,
          {"goal": {"type": "string", "description": "The whole goal in plain language: what to build, in which "
                    "folder-relative files or language, how it should behave. Up to 20,000 characters."},
           "project": _TASK_PROPS["project"], "model": _TASK_PROPS["model"],
           "planner": {"type": "string", "enum": ["local", "signin", "api"],
                       "description": "Who plans the milestones. local: the job's own model (the default, nothing leaves "
                       "the computer). signin: the owner's Claude sign-in. api: the owner's Claude API key. signin and api "
                       "work only when the owner allowed cloud models for workers; otherwise the job's own model plans. "
                       "Optional; it wins over the owner's setting."}},
          ("goal",)),
    _tool("job_status",
          "State of a job started with start_job: its state (planning, running, done, failed, stopped), the milestone "
          "table (title, state, tries, commit), what it has spent against its caps, and the digest of the last "
          "milestone that passed. Without job_id it reports the latest job of this session, or the job file of the "
          "project when a project is given.",
          {"job_id": {"type": "string", "description": "The id start_job returned. Optional."},
           "project": _TASK_PROPS["project"]},
          (), read_only=True),
    _tool("cancel_task", "Ask a running task or job to stop (pass the task_id or the job_id). A stopped job keeps its "
          "finished milestones; the owner can resume it.", {"task_id": {"type": "string"}}, ("task_id",)),
    _tool("list_projects", "List the Trigami projects a task can use. Folders cannot be named directly.", {}, read_only=True),
    _tool("list_models", "List the models a task can use.", {}, read_only=True),
]
TOOL_NAMES = {t["name"] for t in TOOLS}


class McpServer:
    def __init__(self, home: Path, *, caller: str, models_arg: str | None, out, inherited_depth: int | None = None,
                 trust_env: bool = True) -> None:
        self.home = Path(home)
        self.caller = caller
        self.models_arg = models_arg
        self.trust_env = trust_env
        self.inherited_depth = inherited_depth
        self._out = out
        self._write_lock = threading.Lock()
        self.client_name = ""
        self.engine: WorkerEngine | None = None
        self._pending: dict[object, threading.Event] = {}  # request id -> set when the client cancels it
        self._pending_lock = threading.Lock()

    # ---- wire ---------------------------------------------------------------------------------------------
    def _send(self, obj: dict) -> None:
        data = (json.dumps(obj, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")
        with self._write_lock:
            try:
                self._out.write(data)
                self._out.flush()
            except (OSError, ValueError):
                pass

    def _reply(self, rid, result: dict) -> None:
        self._send({"jsonrpc": "2.0", "id": rid, "result": result})

    def _error(self, rid, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})

    # ---- loop --------------------------------------------------------------------------------------------------
    def serve(self, stdin) -> int:
        pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="trigami-mcp")
        try:
            while True:
                line = stdin.readline(MAX_LINE_BYTES + 1)
                if not line:
                    break
                if len(line) > MAX_LINE_BYTES:
                    self._error(None, -32600, "message too large")
                    while line and not line.endswith(b"\n"):
                        line = stdin.readline(MAX_LINE_BYTES)
                    continue
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line.decode("utf-8", "replace"))
                except (ValueError, RecursionError):
                    self._error(None, -32700, "parse error")
                    continue
                try:
                    self._dispatch(msg, pool)
                except Exception:  # one bad message must never end the server
                    self._error(None, -32603, "internal error")
        finally:
            if self.engine is not None:
                self.engine.shutdown()
            pool.shutdown(wait=False, cancel_futures=True)
        return 0

    def _dispatch(self, msg: object, pool: ThreadPoolExecutor) -> None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            self._error(None, -32600, "invalid request")
            return
        method, rid, params = msg.get("method"), msg.get("id"), msg.get("params")
        has_id = "id" in msg
        if has_id and (isinstance(rid, bool) or not isinstance(rid, (str, int))):
            self._error(None, -32600, "id must be a string or a number")
            return
        if not isinstance(method, str):
            return  # a response to something we never asked: ignore
        if not isinstance(params, dict):
            params = {}
        if method == "initialize":
            self._initialize(rid, params)
        elif method == "ping":
            if has_id:
                self._reply(rid, {})
        elif method == "notifications/cancelled":
            wanted = params.get("requestId")
            with self._pending_lock:
                ev = self._pending.get(wanted) if isinstance(wanted, (str, int)) and not isinstance(wanted, bool) else None
            if ev is not None:
                ev.set()
        elif method == "tools/list":
            if has_id:
                self._reply(rid, {"tools": TOOLS})
        elif method == "tools/call":
            if has_id:
                pool.submit(self._call, rid, params)
        elif has_id:
            self._error(rid, -32601, f"method not found: {method[:60]}")

    def _initialize(self, rid, params: dict) -> None:
        info = params.get("clientInfo")
        if isinstance(info, dict) and isinstance(info.get("name"), str):
            self.client_name = info["name"][:80]
        asked = params.get("protocolVersion")
        version = asked if asked in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        self._reply(rid, {
            "protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "trigami", "title": brand.PRODUCT_NAME, "version": __version__},
            "instructions": ("Trigami runs bounded tasks on the user's local model. " + SAFETY_NOTE),
        })

    # ---- tools -------------------------------------------------------------------------------------------------------
    def _call(self, rid, params: dict) -> None:
        name, args = params.get("name"), params.get("arguments")
        cancel = threading.Event()
        with self._pending_lock:
            self._pending[rid] = cancel
        try:
            try:
                result, is_error = self._run_tool(name, {} if args is None else args, cancel), False
            except WorkerError as exc:
                result, is_error = exc.as_dict(), True
                self._audit_refusal(name, exc)
            except Exception:
                result, is_error = {"error": "internal", "message": "Trigami's worker server hit an unexpected error."}, True
            self._reply(rid, {"content": [{"type": "text", "text": json.dumps(result, separators=(",", ":"))}], "isError": is_error})
        finally:
            with self._pending_lock:
                self._pending.pop(rid, None)

    def _audit_refusal(self, tool: object, exc: WorkerError) -> None:
        """Refused calls leave a trace too, so a caller that probes is visible."""
        try:
            from ..audit import AuditLog
            from ..config import audit_log_path
            log = AuditLog(audit_log_path(self.home), {"via": "mcp", "caller": self.caller, "client": self.client_name})
            log.record("worker_refused", {"tool": str(tool)[:40], "code": exc.code}, verdict="deny",
                       auto_allowed=False, reason=exc.message[:200])
        except Exception:
            pass

    def _gate(self) -> None:
        """The owner's switches, read fresh on every call so turning the worker off takes effect at once."""
        try:
            s = wsettings.load(self.home)
        except wsettings.WorkerSettingsError as exc:
            raise WorkerError("settings", f"Trigami's worker settings file is damaged: {exc}") from None
        if not s.enabled:
            raise WorkerError("off", "Trigami's worker is turned off. The owner can turn it on in the Trigami app "
                                     "(Settings > Connections > Use Trigami as a worker) or with `trigami worker enable`.")
        if not s.serves(self.caller):
            raise WorkerError("caller_not_allowed", f"Trigami's owner has not allowed the caller '{self.caller}'. "
                                                    "They can add it in Settings > Connections > Use Trigami as a worker.")

    def _engine(self) -> WorkerEngine:
        if self.engine is None:
            self.engine = WorkerEngine(self.home, caller=self.caller, client=self.client_name,
                                       models_arg=self.models_arg, trust_env=self.trust_env,
                                       inherited_depth=self.inherited_depth)
        return self.engine

    def _run_tool(self, name: object, args: object, cancel: threading.Event) -> dict:
        if name not in TOOL_NAMES:
            raise WorkerError("unknown_tool", "No such tool.")
        if not isinstance(args, dict):
            raise WorkerError("bad_input", "arguments must be an object")
        schema = next(t for t in TOOLS if t["name"] == name)["inputSchema"]["properties"]
        extra = sorted(set(args) - set(schema))
        if extra:  # an unknown argument is refused loudly, so nothing can be passed that is silently ignored
            raise WorkerError("bad_input", f"Unknown argument(s) {[str(k)[:40] for k in extra]}. This tool has no "
                                           "argument that changes Trigami's safety settings or folders.")
        self._gate()
        eng = self._engine()
        if name == "list_projects":
            return eng.list_projects()
        if name == "list_models":
            return eng.list_models()
        if name == "cancel_task":
            return eng.cancel(args.get("task_id"))
        if name == "start_job":
            return eng.start_job(args.get("goal"), args.get("project"), args.get("model"), args.get("planner"))
        if name == "job_status":
            return eng.job_status(args.get("job_id"), args.get("project"))
        if name == "task_status":
            job = eng.get(args.get("task_id"))
            self._wait(job, args.get("wait_seconds", 0), cancel, cancel_job=False)
            return job.status_dict(self._detail(args))
        job = eng.start(args.get("task"), args.get("project"), args.get("model"), args.get("max_steps"))
        if name == "start_task":
            return job.status_dict()
        self._wait(job, args.get("wait_seconds", DEFAULT_WAIT_S), cancel, cancel_job=True)
        return job.status_dict(self._detail(args))

    @staticmethod
    def _detail(args: dict) -> bool:
        detail = args.get("detail", False)
        if not isinstance(detail, bool):
            raise WorkerError("bad_input", "detail must be true or false")
        return detail

    def wait_ceiling(self) -> int:
        """The longest one call may wait: the owner's time limit for a task (read now, so a change takes effect at
        once) plus a little, so a task that hits its own limit still returns in the same call."""
        try:
            return min(MAX_WAIT_S, wsettings.load(self.home).max_minutes * 60 + WAIT_SLACK_S)
        except wsettings.WorkerSettingsError:
            return MAX_WAIT_S

    def _wait(self, job, seconds: object, cancel: threading.Event, *, cancel_job: bool) -> None:
        if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
            raise WorkerError("bad_input", "wait_seconds must be a whole number of seconds")
        remaining = min(seconds, self.wait_ceiling())
        while remaining > 0 and not job.done.is_set():
            if cancel.is_set():  # the client gave up on this call (the user pressed stop)
                if cancel_job:
                    job.cancel()
                return
            step = min(0.25, remaining)
            job.done.wait(step)
            remaining -= step


def run_stdio(home: Path, *, caller: str, models_arg: str | None) -> int:
    """Entry point for `trigami serve-mcp`. Returns an exit code."""
    from .. import nested
    inherited = nested.depth()
    if inherited >= 1:
        print("trigami serve-mcp: " + nested.refusal_text(), file=sys.stderr)
        return 3
    nested.mark_this_process()  # every child this server starts (a fallback CLI) sees it is one hop deep
    out = sys.stdout.buffer
    sys.stdout = sys.stderr  # a stray print can never corrupt the protocol stream
    server = McpServer(home, caller=caller, models_arg=models_arg, out=out, inherited_depth=inherited)
    return server.serve(sys.stdin.buffer)
