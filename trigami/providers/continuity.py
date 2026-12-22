"""Ephemeral same-model continuation. No fields on transcripts, turns or log events.

The reasoning a local model wrote is kept in memory for one run, beside the history, and goes back only to the same model on the
same engine, so the engine can reuse its prompt cache. It never reaches a hosted model, another model, a log or an error message."""
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar

from ..redact import scrub_registered
from .base import ProviderError

FIELDS = ("reasoning_content", "reasoning")
PER_REPLY = 65536
TOTAL = 262144
_current = ContextVar("active_agent_request", default=None)
# An engine's error can quote the request or the reply. While reasoning is in play only these fixed phrases of it are kept: the ones
# the agent and the provider act on, plus the common causes a person needs to see.
_KNOWN_ERRORS = re.compile(
    r"(?i)the model produced output that does not match the expected peg-[a-z0-9]+ format|roles must alternate|must (?:start|begin) with a user"
    r"|malformed tool call|failed to parse tool call|failed to parse grammar|json.?schema|response.?format|image input|multimodal"
    r"|exceeds? the available context size|context length|out of memory|engine stopped|loading model|model not found")


class Refused(ProviderError):
    """The server answered 400 or 422 to a request that carried reasoning. The run has stopped sending it; ask again without."""


def private(body):
    return any(key in m for m in body["messages"] for key in FIELDS)


def safe_error(text):
    """An error body holding only the known phrases found in `text`, after the engine's status when another computer passed it on."""
    said = "; ".join(dict.fromkeys(m.group(0) for m in _KNOWN_ERRORS.finditer(text or "")))
    status = re.search(r"returned HTTP \d{3}\b", text or "")
    said = ": ".join(p for p in (status and status.group(0), said) if p)
    return json.dumps({"error": said}) if said else ""


def refuse():
    run = _current.get()
    if run is not None:
        run.clear()
        run.off = True
    raise Refused("the model server did not accept the request")


class Pieces:
    """Bound streamed data before joining. An incomplete field isn't a usable prefix."""

    def __init__(self):
        self.parts = []
        self.key = None
        self.size = 0
        self.invalid = False

    def add(self, obj):
        if self.invalid:
            return
        for key in FIELDS:
            value = obj.get(key)
            if value is None or value == "":
                continue
            if isinstance(value, str) and self.key in (None, key) and len(value) <= PER_REPLY:
                try:
                    self.size += len(value.encode())
                except UnicodeError:
                    self.invalid = True
                    return
                if self.size <= PER_REPLY:
                    self.key = key
                    self.parts.append(value)
                    continue
            self.invalid = True
            self.parts.clear()
            return


class Run:
    def __init__(self):
        self.off = False
        self.clear()

    def clear(self):
        self.owner = self.reported = self.pending = self.payload = None
        self.saved = {}
        self.size = 0

    @contextmanager
    def call(self, payload):
        self.payload = payload
        self.pending = None
        self.used = False
        token = _current.set(self)
        try:
            yield
        finally:
            _current.reset(token)
            self.payload = None
            if not self.used:
                self.clear()

    def attach(self, turn, message):
        pair, self.pending = self.pending, None
        if pair and pair[0] is turn and message.get("role") == "assistant":
            parts = pair[1]
            if self.size + parts.size <= TOTAL:
                self.saved[id(message)] = (message, parts.key, "".join(parts.parts), parts.size)
                self.size += parts.size

    def estimate(self, messages):
        """Tokens the kept reasoning adds. It is prose, so four bytes to a token, not the three used for JSON and code."""
        if not self.saved:
            return 0
        return sum(10 + (self.saved[id(m)][3] + 3) // 4 for m in messages if id(m) in self.saved)


def prepare(provider, wire):
    run = _current.get()
    if run is None:
        return
    from ..memory_db import cloud_proxy_name
    from ..tuning import is_hosted, is_local_host
    entry = provider.entry
    owner = (provider, entry.name, entry.model, entry.base_url, entry.pair)
    if run.owner != owner:
        payload = run.payload
        run.clear()
        run.payload = payload
    run.used = True
    if (run.off or is_hosted(entry) or cloud_proxy_name(entry)
            or not (getattr(provider, "entry_pair", "") or is_local_host(entry.base_url))):
        run.clear()
        return
    run.owner = owner
    if not run.saved or not run.payload or len(wire) != len(run.payload):
        return
    for original, msg in zip(run.payload, wire):
        saved = run.saved.get(id(original))
        if saved and original == msg and msg.get("role") == "assistant":
            _, key, value, _ = saved
            if scrub_registered(value) == value:
                msg[key] = value


def receiving():
    run = _current.get()
    return run is not None and run.owner is not None


def remember(turn, data, parts=None):
    run = _current.get()
    if not receiving() or turn.finish_reason or len(data["choices"]) != 1:
        return turn
    reported = data.get("model")
    if isinstance(reported, str) and reported:
        if run.reported and run.reported != reported:
            run.clear()
            return turn
        run.reported = reported
    if parts is None:
        parts = Pieces()
        parts.add(data["choices"][0]["message"])
    if parts.key and not parts.invalid:
        run.pending = (turn, parts)
    return turn
