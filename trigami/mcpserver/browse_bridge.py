"""The worker's side of "a worker task browses in the person's own browser" (build 51; see ui/worker_browse.py).

The worker program (`trigami serve-mcp`, started by Claude Code, Codex and the like) holds no browser. When the owner turned on
`browse_extension` in the worker settings, a worker task whose project is set to a paired browser gets a `browse` tool whose
calls are sent to the running Trigami app over loopback. The app does them under its own policy, with every question refused
(nobody is at a prompt for a worker task). Requests carry a MAC made with a key kept in the operating system's secret store, and
the answer's MAC is checked before it is used, exactly like the browser extension's calls. If the app is not running, the call
says so (it never starts a browser of its own).
"""

from __future__ import annotations

import http.client
import json
import secrets
import threading
from pathlib import Path

from .. import extbridge

TIMEOUT_S = 200.0  # the app waits up to 150 s for the browser, plus the page work around it
NOT_RUNNING = ("error: Trigami's window is not open, so the person's browser is not available to this task. "
               "Ask the person to open Trigami (and to keep it open) and try again.")


class RemoteBrowse:
    def __init__(self, home, project_id: str, job_id: str, *, port: int | None = None) -> None:
        self.home, self.project, self.job = Path(home), project_id, job_id
        self._port = port
        self._challenges: list[str] = []
        self._lock = threading.Lock()
        self.read = False  # a page was read in the person's browser during this task

    def _find_port(self) -> int:
        if self._port:
            return self._port
        from ..ui.lock import pid_alive, read_lock
        held = read_lock(self.home)
        if not held or not pid_alive(held.get("pid", 0)):
            return 0
        return int(held.get("port") or 0)

    def _post(self, port: int, path: str, obj: dict, signed: bool = True) -> tuple[int, dict, bool]:
        key = extbridge.worker_key(self.home)
        if key is None:
            return 0, {"error": "the worker's browser key is missing (turn the browser switch off and on in Settings)"}, False
        body = json.dumps(obj).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        cn = secrets.token_hex(16)
        if signed:
            ch = self._challenges.pop() if self._challenges else self._hello(port)
            headers.update({"X-Trigami-Device": extbridge.WORKER_DEVICE, "X-Trigami-Challenge": ch, "X-Trigami-Nonce": cn,
                            "X-Trigami-Mac": extbridge.request_mac(key, extbridge.WORKER_DEVICE, ch, cn, "POST", path, body)})
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=TIMEOUT_S)
        try:
            conn.request("POST", path, body, headers)
            r = conn.getresponse()
            data = r.read(2_000_000)
            theirs = r.getheader("X-Trigami-Mac") or ""
            valid = bool(theirs) and theirs == extbridge.response_mac(key, extbridge.WORKER_DEVICE, cn, r.status, data)
            try:
                parsed = json.loads(data.decode("utf-8")) if data else {}
            except ValueError:
                parsed = {}
            if valid and isinstance(parsed, dict) and isinstance(parsed.get("next_challenge"), str):
                self._challenges.append(parsed["next_challenge"])
            return r.status, parsed if isinstance(parsed, dict) else {}, valid
        finally:
            conn.close()

    def _hello(self, port: int) -> str:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request("POST", "/api/ext/hello", json.dumps({"device": extbridge.WORKER_DEVICE}), {"Content-Type": "application/json"})
            return str(json.loads(conn.getresponse().read()).get("challenge", ""))
        finally:
            conn.close()

    def call(self, args: dict) -> str:
        """The `browse` tool for a worker task. Returns the page text, or a sentence starting with 'error:'."""
        with self._lock:
            port = self._find_port()
            if not port:
                return NOT_RUNNING
            try:
                st, data, valid = self._post(port, "/api/ext/worker", {"op": "browse", "project": self.project, "job": self.job, "args": args})
                if st == 401 and isinstance(data.get("challenge"), str):   # a stale challenge (the app restarted): once more
                    self._challenges = [data["challenge"]]
                    st, data, valid = self._post(port, "/api/ext/worker", {"op": "browse", "project": self.project, "job": self.job, "args": args})
            except (OSError, http.client.HTTPException):
                return NOT_RUNNING
        if st == 0:  # no key here: the owner has not switched this on
            return "error: " + str(data.get("error") or "worker browsing is not switched on")
        if not valid:
            return "error: the answer did not come from your Trigami app, so it was not used."
        if st != 200:
            return "error: " + str(data.get("error") or f"Trigami answered {st}")
        if data.get("ext_read"):
            self.read = True
        return str(data.get("text", ""))

    def close(self) -> None:
        try:
            port = self._find_port()
            if port:
                self._post(port, "/api/ext/worker", {"op": "close", "job": self.job})
        except Exception:
            pass
