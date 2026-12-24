"""Shared provider types."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..textclip import clip as _clip


# 2.1.4: the engine (llama.cpp) wrote a whole reply, could not read it as its chat format and threw it away: nothing in it ran.
FORMAT_ERROR = re.compile(r"(?:returned HTTP 500|reported an error in the stream): The model produced output that does not match "
                          r"the expected peg-[a-z0-9]+ format$")
# What the errors of a model engine that is not there say: stopped, refused, no reply, a dropped connection.
ENGINE_DOWN = re.compile(r"(?i)(engine stopped|HTTP 503|could not connect to|did not accept the connection|sent no reply|"
                         r"connection to .{1,80} dropped|the stream from .{1,80} was interrupted)")


def rejected_tool_call(text: str) -> bool:
    """True when a provider error says the model server failed to read a tool call in the reply."""
    low = text.lower()
    return "malformed tool call" in low or "failed to parse tool call" in low


def reply_unread(text: str) -> bool:
    """Build 121: a provider error that says the model server could not read the model's own reply, in any of its wordings."""
    return bool(FORMAT_ERROR.search(text)) or rejected_tool_call(text) or "failed to parse input at pos" in text.lower()


_tool_needed: ContextVar[bool] = ContextVar("tool_needed", default=False)


@contextmanager
def tool_needed(on: bool = True):
    """2.1.4: calls made inside ask the server for a tool call and nothing else ("tool_choice": "required"), where it has that option."""
    token = _tool_needed.set(on)
    try:
        yield
    finally:
        _tool_needed.reset(token)


def needs_tool() -> bool:
    return _tool_needed.get()


class ProviderError(Exception):
    """A model endpoint failed. Never contains headers or API keys."""
    said = ""  # build 121: the server's own message at greater length (see server_said), for the audit log only


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Set when the model's native arguments were not valid JSON.
    parse_error: str = ""


@dataclass
class AssistantTurn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    # Provider-reported size of the request that produced this turn, in tokens.
    # None when the endpoint reports no usage.
    prompt_tokens: int | None = None
    # What the server said about speed and caching, normalized (see make_timings).
    # None when it reported nothing. Informational only: nothing decides policy from it.
    timings: dict | None = None
    # The registry name of the model that answered, set when a fallback wrapper is in use ("" otherwise).
    model: str = ""
    # "length" when the reply was cut off at the token limit (the server said so); "" otherwise or when unknown.
    finish_reason: str = ""


def token_count(value: object) -> int | None:
    """A usage number, or None when it is missing or not a non-negative integer."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _num(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 and value == value \
            and value != float("inf"):
        return float(value)
    return None


def make_timings(*, prompt_n: object = None, prefill_ms: object = None, cached_n: object = None,
                 completion_n: object = None, decode_ms: object = None, load_ms: object = None) -> dict | None:
    """Normalized server timings. Keys appear only when the server reported them:
    prompt_tokens (evaluated this call), prefill_ms, cached_tokens (reused from the
    server's prompt cache), completion_tokens, decode_ms, load_ms. None when empty."""
    raw = {"prompt_tokens": prompt_n, "prefill_ms": prefill_ms, "cached_tokens": cached_n,
           "completion_tokens": completion_n, "decode_ms": decode_ms, "load_ms": load_ms}
    out = {k: v for k, v in ((k, _num(v)) for k, v in raw.items()) if v is not None}
    return out or None


class Provider(Protocol):
    def chat(self, messages: list[dict], tools: list[dict] | None, *,
             temperature: float | None = None, schema: dict | None = None) -> AssistantTurn: ...


def clip(text: str, limit: int = 300) -> str:
    return _clip(text, limit, strip=True)


def gist(text: str, limit: int = 420) -> str:
    """A long message cut down in the middle, so both its first words and its last sentence survive. An engine
    often puts the cause at the very end (a chat-template error ends with the rule that was broken)."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = limit * 1 // 3
    return text[:head].rstrip() + " ... " + text[-(limit - head - 5):].lstrip()


def redact(text: str, secret: str) -> str:
    """Remove every occurrence of `secret` (an API key) from `text`."""
    if secret and len(secret) >= 4:
        text = text.replace(secret, "[redacted]")
    return text


# llama.cpp puts the model's whole reply, thinking included, behind this phrase. The reply is not shown.
_QUOTED_REPLY = re.compile(r"(?is)(failed to parse input at pos \d+).*")


def error_text(body: str) -> str:
    """The human message inside an error reply body. OpenAI-style servers send {"error": {"message": ...}};
    Ollama sends {"error": "..."}; some send {"detail": ...} or {"message": ...}. Anything else is the raw text."""
    return _QUOTED_REPLY.sub(r"\1", _error_text(body))


SAID_CHARS = 2_000


def server_said(body: str, key: str) -> str:
    """Build 121: the start of a server's message for the log, a little over SAID_CHARS so that the scrubber sees a secret at the cut whole.
    A reply it quotes stays out here too, because it can hold thinking; its size is kept."""
    text = _QUOTED_REPLY.sub(lambda m: f"{m[1]} ({len(m[0]) - len(m[1])} characters of the reply left out)", _error_text(body))
    return redact(text, key)[:SAID_CHARS + 256]


def _error_text(body: str) -> str:
    raw = (body or "").strip()
    try:
        data = json.loads(raw)
    except ValueError:
        return raw
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("detail") or err.get("error")
        else:
            msg = err
        msg = msg or data.get("message") or data.get("detail")
        if isinstance(msg, str) and msg.strip():
            return msg
        if isinstance(msg, (list, dict)):
            return json.dumps(msg)[:600]
    return raw


# A server whose chat template insists on strict user/assistant alternation rejects the request with this.
_ROLE_ORDER = re.compile(r"(?i)(roles? must alternate|alternat\w* (user|between)|conversation roles|"
                         r"must (start|begin) with a user|role order)")
_TEMPLATE_HINT = (" (the engine's chat template says roles must alternate; "
                  "Trigami sends the messages in a stricter order when it sees this)")


def is_role_order_error(text: str) -> bool:
    """True when an error message says the conversation roles were in an order the model's template refuses."""
    return bool(_ROLE_ORDER.search(text or ""))


def http_error(name: str, status: int, body: str, key: str) -> ProviderError:
    """Build the error for a non-200 reply. Auth failures never echo the body. The server's own message is
    shown (JSON unwrapped, the middle of a very long one left out) so the user sees why, not just the code."""
    if status in (401, 403):
        return ProviderError(f"{name} returned HTTP {status} (authentication failed; check the API key)")
    full = redact(error_text(body), key)
    msg = gist(full)
    hint = _TEMPLATE_HINT if is_role_order_error(full) else ""  # judged on the whole text: the cut may drop the phrase
    err = ProviderError(f"{name} returned HTTP {status}" + (f": {msg}" if msg else "") + hint)
    err.said = server_said(body, key)
    return err


def transport_message(name: str, exc: BaseException, timeout: float | None = None) -> str:
    """Plain words for a request that never got an answer (no server message exists)."""
    import httpx
    secs = f" within {timeout:g} s" if timeout else ""
    if isinstance(exc, httpx.ConnectTimeout):
        return f"{name} did not accept the connection{secs}. Is the server running at that address?"
    if isinstance(exc, httpx.TimeoutException):
        return (f"{name} sent no reply{secs}. The model may be too slow for this request: a prompt that does not fit "
                "in graphics memory spills into system memory and can take minutes. Try a smaller context window, "
                "a smaller model, or raise the timeout on the model.")
    if isinstance(exc, httpx.ConnectError):
        return f"could not connect to {name}. Is the server running, and is the address right?"
    if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)):
        return f"the connection to {name} dropped in the middle of the request. The server may have crashed or run out of memory; check its log."
    return f"request to {name} failed: {type(exc).__name__}"
