"""Anthropic Messages API adapter. Streams when the caller passes `on_delta`."""

from __future__ import annotations

import json
import re
import time

import httpx

from . import cancelctl
from .. import outcomes
from .base import AssistantTurn, ProviderError, ToolCall, http_error, make_timings, token_count
from .stream import DeltaFn, StreamCancel, StreamCanceled, StreamFallback, open_stream, run_stream

API_VERSION = "2023-06-01"

_BAD_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")


def safe_name(value: object, fallback: str = "invalid_tool") -> str:
    """A tool name or id the API will accept (1-64 chars of letters, digits, _ and -).

    Replayed model output may contain anything; an invalid name would make the
    API reject every later request in the conversation.
    """
    s = _BAD_NAME_CHARS.sub("_", value if isinstance(value, str) else "")[:64]
    return s or fallback


def _user_blocks(content: object) -> list[dict]:
    """A user message's content as Anthropic blocks. A string is one text block; a list of OpenAI-style parts
    (`text` and `image_url` with a `data:` URL) becomes text and `image` blocks. Anything else is dropped."""
    if not isinstance(content, list):
        return [{"type": "text", "text": content if isinstance(content, str) else ""}]
    blocks: list[dict] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            blocks.append({"type": "text", "text": part["text"]})
        elif part.get("type") == "image_url":
            url = (part.get("image_url") or {}).get("url", "")
            head, _, data = url.partition(",")
            if url.startswith("data:") and head.endswith(";base64") and data:
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": head[5:-7] or "image/png",
                                                           "data": data}})
    return blocks or [{"type": "text", "text": ""}]


def convert_messages(messages: list[dict]) -> tuple[str, list[dict]]:
    """Internal (OpenAI-style) messages -> (system, anthropic messages).

    Tool results become tool_result blocks inside user messages, and
    consecutive same-role messages are merged (the API requires alternation).
    """
    system_parts: list[str] = []
    out: list[dict] = []

    def push(role: str, blocks: list[dict]) -> None:
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in messages:
        role = m["role"]
        content = m.get("content") or ""
        if role == "system":
            system_parts.append(content)
        elif role == "user":
            push("user", _user_blocks(content))
        elif role == "assistant":
            blocks: list[dict] = []
            if content:
                blocks.append({"type": "text", "text": content})
            for tc in m.get("tool_calls") or []:
                fn = tc["function"]
                raw = fn.get("arguments", "{}")
                try:
                    args = json.loads(raw) if isinstance(raw, str) else raw
                except ValueError:
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                blocks.append({
                    "type": "tool_use", "id": safe_name(tc["id"], "call"),
                    "name": safe_name(fn.get("name")), "input": args,
                })
            if not blocks:
                blocks.append({"type": "text", "text": "(empty)"})
            push("assistant", blocks)
        elif role == "tool":
            block = {"type": "tool_result", "tool_use_id": safe_name(m["tool_call_id"], "call"),
                     "content": content}
            if m.get("is_error"):
                block["is_error"] = True
            push("user", [block])
    # tool_result blocks must come first in a user message.
    for m in out:
        if m["role"] == "user":
            m["content"].sort(key=lambda b: 0 if b["type"] == "tool_result" else 1)
    return "\n\n".join(system_parts), out


def _prompt_tokens(usage: object) -> int | None:
    """input_tokens, plus the cached parts when the API reports them separately."""
    if not isinstance(usage, dict):
        return None
    base = token_count(usage.get("input_tokens"))
    if base is None:
        return None
    return base + (token_count(usage.get("cache_read_input_tokens")) or 0) + (
        token_count(usage.get("cache_creation_input_tokens")) or 0)


def _parse(data: dict) -> AssistantTurn:
    blocks = data["content"]
    if not isinstance(blocks, list):
        raise TypeError("content must be a list")
    text, calls = [], []
    for b in blocks:
        if b.get("type") == "text":
            text.append(str(b.get("text", "")))
        elif b.get("type") == "tool_use":
            inp = b.get("input")
            calls.append(
                ToolCall(str(b.get("id") or f"call_{len(calls)}"), b.get("name", ""),
                         inp if isinstance(inp, dict) else {},
                         "" if isinstance(inp, dict) else "input must be an object")
            )
    usage = data.get("usage")
    cached = usage.get("cache_read_input_tokens") if isinstance(usage, dict) else None
    done = usage.get("output_tokens") if isinstance(usage, dict) else None  # for the usage dashboard (1.20)
    outcomes.note("reported", data.get("model"))
    return AssistantTurn(text="".join(text), tool_calls=calls, prompt_tokens=_prompt_tokens(usage),
                         timings=make_timings(cached_n=cached, completion_n=done),
                         finish_reason="length" if data.get("stop_reason") == "max_tokens" else "")


class _Assembler:
    """Builds the non-streaming reply shape from Messages API stream events.

    Text arrives as `text_delta`, tool input as `input_json_delta` pieces (`partial_json`)
    that only make a JSON object once the block is closed."""

    def __init__(self, on_delta: DeltaFn):
        self.on_delta = on_delta
        self.t0 = time.monotonic()  # build 82 (item 209): see the OpenAI-compatible assembler
        self.t_first: float | None = None
        self.t_last: float | None = None
        self.blocks: dict[int, dict] = {}
        self.usage: dict = {}
        self.delivered = False
        self.stop_reason = None
        self.stopped = False  # message_stop arrived: the reply ended on purpose
        self.text: list[str] = []

    def stamp(self, turn):
        """Put `ttft_ms`, `last_token_ms` and `end_ms` (from the call's start) on the turn's timings. Never raises."""
        try:
            if self.t_first is None or turn is None:
                return turn
            t = dict(turn.timings or {})
            marks = {"ttft_ms": self.t_first - self.t0, "end_ms": time.monotonic() - self.t0}
            if self.t_last is not None:
                marks["last_token_ms"] = self.t_last - self.t0
            for k, v in marks.items():
                if v >= 0.0001:  # a call that finished in the blink of an eye (a test) has nothing worth stamping
                    t[k] = round(v * 1000, 1)
            if not t:
                return turn
            turn.timings = t
        except Exception:
            pass
        return turn

    def handle(self, event: str, obj: dict) -> None:
        if self.t_first is None:
            self.t_first = time.monotonic()
        kind = obj.get("type") or event
        if kind == "error":
            raise ProviderError("the model server reported an error in the stream")
        if kind == "message_stop":
            self.stopped = True
        elif kind == "message_start":
            self.reported = (obj.get("message") or {}).get("model")
            u = (obj.get("message") or {}).get("usage")
            if isinstance(u, dict):
                self.usage.update(u)
        elif kind == "message_delta":
            reason = (obj.get("delta") or {}).get("stop_reason")
            if reason and self.stop_reason != "max_tokens":
                self.stop_reason = reason
            u = obj.get("usage")
            if isinstance(u, dict):
                self.usage.update(u)
        elif kind == "content_block_start":
            block = obj.get("content_block") or {}
            idx = obj.get("index")
            if block.get("type") == "tool_use":
                self.blocks[idx] = {"type": "tool_use", "id": block.get("id"), "name": block.get("name"), "json": ""}
            elif block.get("type") == "text":
                self.blocks[idx] = {"type": "text", "text": ""}
                if block.get("text"):
                    self._text(idx, str(block["text"]))
        elif kind == "content_block_delta":
            idx, delta = obj.get("index"), obj.get("delta") or {}
            blk = self.blocks.get(idx)
            if blk is None:
                return
            if delta.get("text") or delta.get("partial_json"):
                self.t_last = time.monotonic()
            if delta.get("type") == "text_delta" and blk["type"] == "text":
                self._text(idx, str(delta.get("text", "")))
            elif delta.get("type") == "input_json_delta" and blk["type"] == "tool_use":
                blk["json"] += str(delta.get("partial_json", ""))
        # ping, content_block_stop and message_stop need no work: the blocks are read at the end.

    def _text(self, idx: int, piece: str) -> None:
        if piece:
            self.blocks[idx]["text"] += piece
            self.text.append(piece)
            self.delivered = True
            self.on_delta(piece)

    def data(self) -> dict:
        content: list[dict] = []
        for _i, blk in sorted(self.blocks.items(), key=lambda kv: kv[0] if isinstance(kv[0], int) else 0):
            if blk["type"] == "text":
                content.append({"type": "text", "text": blk["text"]})
            else:
                raw = blk["json"] or "{}"
                try:
                    inp = json.loads(raw)
                except ValueError:
                    inp = None  # _parse reports "input must be an object"
                content.append({"type": "tool_use", "id": blk["id"], "name": blk["name"], "input": inp})
        out = {"content": content, "usage": self.usage}
        if self.stop_reason:
            out["stop_reason"] = self.stop_reason
        if getattr(self, "reported", ""):
            out["model"] = self.reported
        return out


class AnthropicProvider:
    supports_stream = True
    supports_thinking_stream = False

    def __init__(self, entry, *, trust_env: bool = True):
        self.entry = entry
        self._client = httpx.Client(timeout=entry.timeout, trust_env=trust_env)
        self._stream_broken = False
        self.sampling: dict = {}  # temperature only; this API takes no seed

    @outcomes.observe
    def chat(self, messages: list[dict], tools: list[dict] | None, *,
             temperature: float | None = None, schema: dict | None = None,
             on_delta: DeltaFn | None = None, cancel: StreamCancel | None = None) -> AssistantTurn:
        system, conv = convert_messages(messages)
        body: dict = {
            "model": self.entry.model,
            "max_tokens": self.entry.max_tokens,
            "messages": conv,
        }
        if temperature is None:
            temperature = self.sampling.get("temperature")
        if temperature is not None:
            body["temperature"] = temperature
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "input_schema": t["parameters"],
                }
                for t in tools
            ]
        headers = {"content-type": "application/json", "anthropic-version": API_VERSION}
        key = self.entry.api_key()
        if key:
            headers["x-api-key"] = key
        url = f"{self.entry.base_url}/v1/messages"
        if on_delta is not None and not self._stream_broken:
            try:
                return self._chat_stream(url, body, headers, key, on_delta, cancel)
            except StreamFallback as fb:
                self._stream_broken = self._stream_broken or fb.permanent
        try:
            resp = cancelctl.run_cancellable(lambda: self._client.post(url, json=body, headers=headers),
                                                 cancelctl.pick(cancel), on_abandon=self._abandon_call)
        except httpx.HTTPError as exc:
            raise ProviderError(f"request to {self.entry.name} failed: {type(exc).__name__}") from None
        if resp.status_code != 200:
            raise http_error(self.entry.name, resp.status_code, resp.text, key)
        try:
            return _parse(resp.json())
        except Exception:  # any malformed shape is a provider failure, not a crash
            raise ProviderError(f"{self.entry.name} returned an unexpected response shape") from None

    def _chat_stream(self, url: str, body: dict, headers: dict, key: str, on_delta: DeltaFn,
                     cancel: StreamCancel | None) -> AssistantTurn:
        asm = _Assembler(on_delta)
        try:
            with open_stream(self._client, url, dict(body, stream=True), headers, cancel) as resp:
                if resp.status_code != 200:
                    text = resp.read().decode("utf-8", "replace")
                    if resp.status_code in (401, 403) or resp.status_code == 429 or (
                            resp.status_code >= 500 and resp.status_code != 501):
                        raise http_error(self.entry.name, resp.status_code, text, key)  # never resend the key
                    raise StreamFallback(permanent=resp.status_code in (400, 404, 405, 415, 422, 501))
                ctype = (resp.headers.get("content-type") or "").lower()
                if "json" in ctype and "event-stream" not in ctype:
                    try:
                        turn = _parse(json.loads(resp.read()))
                    except Exception:
                        raise ProviderError(f"{self.entry.name} returned an unexpected response shape") from None
                    if turn.text:
                        on_delta(turn.text)
                    return turn
                try:
                    run_stream(resp, asm.handle, cancel, lambda: asm.delivered, self.entry.name,
                               complete=lambda: asm.stopped)
                except ProviderError:
                    if asm.delivered or (cancel is not None and cancel.is_set()):
                        raise
                    raise StreamFallback() from None
        except StreamCanceled:
            return AssistantTurn(text="".join(asm.text))
        except httpx.HTTPError:
            if cancel is not None and cancel.is_set():
                return AssistantTurn(text="".join(asm.text))
            if asm.delivered:
                raise ProviderError(f"the stream from {self.entry.name} was interrupted") from None
            raise StreamFallback() from None
        try:
            return asm.stamp(_parse(asm.data()))
        except Exception:
            raise ProviderError(f"{self.entry.name} returned an unexpected response shape") from None

    def _abandon_call(self) -> None:
        """A canceled run gave up on a call that has not answered: drop the connection (the session ends with the run)."""
        if cancelctl.run_is_canceled():
            self._client.close()

    def close(self) -> None:
        self._client.close()
