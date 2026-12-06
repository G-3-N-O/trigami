"""A small MCP client for the stdio transport, standard library only (ARCHITECTURE 1.25).

Messages are newline-delimited JSON-RPC 2.0. The client advertises NO capabilities (no
sampling, no roots, no elicitation), so a server can never ask the model or the user
anything; a request from the server is answered with "method not found". Everything the
server sends is untrusted: sizes are capped and nothing here decides permissions.
"""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading
import time
from pathlib import Path

from ..guard import IS_WINDOWS
from ..tools import system_exe, system_root

PROTOCOL_VERSION = "2025-06-18"
MAX_LINE_BYTES = 4_000_000  # one JSON-RPC message
MAX_TOOLS_PAGES = 30
STDERR_LOG_BYTES = 64_000  # kept per server; older output is dropped
MAX_QUEUED = 64  # messages waiting to be written to a server that is not reading


class McpError(Exception):
    """A problem talking to a server, worded for the person using the app."""


class McpTimeout(McpError):
    pass


class McpAuthRequired(McpError):
    """A remote server wants a browser sign-in (OAuth), which Trigami does not do yet."""


class _Job:
    """Windows job object with kill-on-close: when the harness exits, so does every server tree."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k = self.k32
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.CloseHandle.argtypes = [wintypes.HANDLE]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in
                        ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                         "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class EXT(ctypes.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self.handle = k.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError("CreateJobObject failed")
        info = EXT()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise OSError("SetInformationJobObject failed")

    def add(self, pid: int) -> bool:
        proc = self.k32.OpenProcess(0x1F0FFF, False, pid)  # PROCESS_ALL_ACCESS
        if not proc:
            return False
        try:
            return bool(self.k32.AssignProcessToJobObject(self.handle, proc))
        finally:
            self.k32.CloseHandle(proc)

    def close(self) -> None:
        h, self.handle = self.handle, None
        if h:
            self.k32.CloseHandle(h)  # kills every process still in the job


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill the server and everything it started."""
    try:
        if IS_WINDOWS:
            subprocess.run([system_exe("System32", "taskkill.exe"), "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                           env={"SystemRoot": system_root(), "NoDefaultCurrentDirectoryInExePath": "1"})
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.kill()
    except OSError:
        pass


class StdioClient:
    """One running server. Thread-safe: any thread may call `request`."""

    def __init__(self, name: str, argv: list[str], env: dict[str, str], cwd: str, stderr_path: Path | None = None,
                 redact=None):
        self.name = name
        self.redact = redact or (lambda t: t)  # hides secret values before anything is kept or shown
        self._tail = b""
        self.argv, self.env, self.cwd = argv, env, cwd
        self.stderr_path = stderr_path
        self.proc: subprocess.Popen | None = None
        self.server_info: dict = {}
        self._job: _Job | None = None
        self._next_id = 1
        self._lock = threading.Lock()  # ids and the waiting table only; never held while writing
        self._out: queue.Queue = queue.Queue(MAX_QUEUED)
        self._writer: threading.Thread | None = None
        self._waiting: dict[int, tuple[threading.Event, list]] = {}
        self._closed = False
        self._reader: threading.Thread | None = None
        self._err_thread: threading.Thread | None = None

    # ---- start / stop ----------------------------------------------------------------
    def start(self, timeout: float = 20.0) -> None:
        kwargs: dict = {}
        if IS_WINDOWS:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            self.proc = subprocess.Popen(
                self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=self.env, cwd=self.cwd, shell=False, **kwargs)
        except (OSError, ValueError) as exc:
            raise McpError(f"could not start the program ({type(exc).__name__})") from None
        if IS_WINDOWS:
            try:
                self._job = _Job()
                self._job.add(self.proc.pid)
            except Exception:
                self._job = None  # taskkill /T is the fallback
        self._reader = threading.Thread(target=self._read_loop, name=f"mcp-{self.name}", daemon=True)
        self._reader.start()
        self._writer = threading.Thread(target=self._write_loop, name=f"mcp-w-{self.name}", daemon=True)
        self._writer.start()
        self._err_thread = threading.Thread(target=self._drain_stderr, name=f"mcp-err-{self.name}", daemon=True)
        self._err_thread.start()
        try:
            result = self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "trigami", "version": "1"},
            }, timeout)
            if not isinstance(result, dict):
                raise McpError("the server's start-up reply was not understood")
            info = result.get("serverInfo")
            self.server_info = info if isinstance(info, dict) else {}
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except McpError as exc:
            why = self.why_stopped()
            self.close()
            if why:
                raise McpError(f"{why}") from None
            raise exc
        except BaseException:
            self.close()
            raise

    def why_stopped(self) -> str:
        """A plain reason when the program has already exited: its exit code and the last line it printed."""
        proc = self.proc
        if proc is None:
            return ""
        if proc.poll() is None:
            try:
                proc.wait(timeout=1.5)  # end of output can arrive a moment before the exit is reported
            except Exception:
                return ""
        time.sleep(0.15)  # let the stderr reader catch up with the last line
        line = self.stderr_tail_text(1)
        code = proc.returncode
        base = f"the program stopped right away (exit code {code})"
        return f"{base}: {line}" if line else base

    def stderr_tail_text(self, lines: int = 40, limit: int = 4000) -> str:
        """The last lines the server printed on stderr, secrets hidden."""
        text = self.redact(self._tail.decode("utf-8", "replace"))
        out = "\n".join(text.splitlines()[-lines:])
        return out[-limit:]

    def close(self) -> None:
        self._closed = True
        try:
            self._out.put_nowait(None)
        except queue.Full:
            pass
        proc = self.proc
        if self._job is not None:
            self._job.close()  # kills every process still in the job, grandchildren included
            self._job = None
        if proc is not None:
            try:
                proc.stdin.close()
            except Exception:
                pass
            kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            # The pipes are closed by the reader threads when they reach end of file: closing a
            # buffered pipe here would wait for a thread that is blocked reading it.
        with self._lock:
            waiting, self._waiting = list(self._waiting.values()), {}
        for ev, box in waiting:
            box.append(McpError("the server stopped"))
            ev.set()

    @property
    def alive(self) -> bool:
        return not self._closed and self.proc is not None and self.proc.poll() is None

    # ---- JSON-RPC ----------------------------------------------------------------------
    def _send(self, message: dict) -> None:
        """Queue a message. Never blocks: a server that stops reading must not hang the caller, so
        the write happens on its own thread and the caller's wait has a timeout."""
        data = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
        if self._closed:
            raise McpError("the server is not running")
        try:
            self._out.put_nowait(data)
        except queue.Full:
            raise McpError("the server is not reading its input") from None

    def _write_loop(self) -> None:
        while True:
            data = self._out.get()
            if data is None or self._closed:
                return
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except Exception:
                return

    def request(self, method: str, params: dict | None, timeout: float):
        ev = threading.Event()
        box: list = []
        with self._lock:
            if self._closed:
                raise McpError("the server is not running")
            rid = self._next_id
            self._next_id += 1
            self._waiting[rid] = (ev, box)
        msg: dict = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            self._send(msg)
            if not ev.wait(timeout):
                raise McpTimeout(f"the server did not answer within {int(timeout)} seconds")
        finally:
            with self._lock:
                self._waiting.pop(rid, None)
        out = box[0]
        if isinstance(out, Exception):
            raise out
        return out

    def _read_loop(self) -> None:
        out = self.proc.stdout
        try:
            while not self._closed:
                line = out.readline(MAX_LINE_BYTES + 1)
                if not line:
                    break
                if len(line) > MAX_LINE_BYTES:
                    break  # a message this large is not a tool server; stop reading and fail the calls
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue  # stray output on stdout
                if isinstance(msg, dict):
                    self._on_message(msg)
        except Exception:
            pass
        finally:
            with self._lock:
                waiting, self._waiting = list(self._waiting.values()), {}
            for ev, box in waiting:
                box.append(McpError("the server stopped"))
                ev.set()
            try:
                out.close()
            except Exception:
                pass
            if not self._closed:
                threading.Thread(target=self.close, daemon=True).start()  # an unreadable server is stopped

    def _on_message(self, msg: dict) -> None:
        if "method" in msg:
            if "id" in msg:  # a request from the server: we offer nothing
                try:
                    self._send({"jsonrpc": "2.0", "id": msg["id"],
                                "error": {"code": -32601, "message": "method not found"}})
                except McpError:
                    pass
            return  # notifications (list_changed, logging, progress) are ignored
        rid = msg.get("id")
        with self._lock:
            slot = self._waiting.get(rid) if isinstance(rid, int) else None
        if slot is None:
            return
        ev, box = slot
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {}
            box.append(McpError(f"the server reported an error (code {str(err.get('code', '?'))[:12]})"))
        else:
            box.append(msg.get("result"))
        ev.set()

    def _drain_stderr(self) -> None:
        """Keep stderr drained (a full pipe would stall the server) and keep the tail in a small file."""
        tail = b""
        last_write = 0.0
        try:
            for chunk in iter(lambda: self.proc.stderr.read1(4096), b""):
                tail = (tail + chunk)[-STDERR_LOG_BYTES:]
                self._tail = tail
                now = time.monotonic()
                if self.stderr_path is not None and now - last_write > 1.0:
                    last_write = now
                    self._save_tail(tail)
        except Exception:
            pass
        if self.stderr_path is not None and tail:
            self._save_tail(tail)
        try:
            self.proc.stderr.close()
        except Exception:
            pass

    def _save_tail(self, tail: bytes) -> None:
        try:
            self.stderr_path.parent.mkdir(parents=True, exist_ok=True)
            self.stderr_path.write_text(self.redact(tail.decode("utf-8", "replace")), encoding="utf-8")
        except OSError:
            pass

    # ---- the two calls we use -----------------------------------------------------------
    def list_tools(self, timeout: float) -> list[dict]:
        tools: list[dict] = []
        cursor = None
        for _ in range(MAX_TOOLS_PAGES):
            result = self.request("tools/list", {"cursor": cursor} if cursor else {}, timeout)
            if not isinstance(result, dict):
                raise McpError("the tool list was not understood")
            page = result.get("tools")
            if isinstance(page, list):
                tools.extend(t for t in page if isinstance(t, dict))
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict, timeout: float) -> dict:
        result = self.request("tools/call", {"name": name, "arguments": arguments}, timeout)
        if not isinstance(result, dict):
            raise McpError("the tool result was not understood")
        return result
