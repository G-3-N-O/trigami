"""OpenAI-compatible chat completions adapter. Streams when the caller passes `on_delta`."""

from __future__ import annotations

import json
import time

import httpx

from .. import reasoning
from . import continuity, roles
from . import cancelctl
from .. import outcomes
from .base import (FORMAT_ERROR, AssistantTurn, ProviderError, ToolCall, error_text, gist, http_error, is_role_order_error,
                   make_timings, needs_tool, redact, server_said, token_count, transport_message)
from ..coding import limited
from .stream import DeltaFn, StreamCancel, StreamCanceled, StreamFallback, open_stream, run_stream


def _parse(data: dict, parts=None) -> AssistantTurn:
    msg = data["choices"][0]["message"]
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        raw = fn.get("arguments", "")
        args, err = {}, ""
        if isinstance(raw, dict):
            args = raw
        else:
            try:
                parsed = json.loads(raw) if raw else {}
                if isinstance(parsed, dict):
                    args = parsed
                else:
                    err = "arguments must be a JSON object"
            except (ValueError, TypeError) as exc:
                err = f"arguments are not valid JSON: {exc}"
        calls.append(ToolCall(str(tc.get("id") or f"call_{len(calls)}"), fn.get("name", ""), args, err))
    content = msg.get("content")
    usage = data.get("usage")
    tokens = token_count(usage.get("prompt_tokens")) if isinstance(usage, dict) else None
    reason = data["choices"][0].get("finish_reason") or data["choices"][0].get("stop_reason")
    outcomes.note("reported", data.get("model"), usage.get("completion_tokens") if isinstance(usage, dict) else None)
    turn = AssistantTurn(text=content if isinstance(content, str) else "", tool_calls=calls,
                         prompt_tokens=tokens, timings=_timings(data),
                         finish_reason="length" if limited(reason) else "")
    return continuity.remember(turn, data, parts)


def _timings(data: dict) -> dict | None:
    """llama.cpp's `timings` object and the OpenAI-style cached token count, when present."""
    t = data.get("timings")
    t = t if isinstance(t, dict) else {}
    usage = data.get("usage")
    details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
    cached = t.get("cache_n")
    if cached is None and isinstance(details, dict):
        cached = details.get("cached_tokens")
    return make_timings(prompt_n=t.get("prompt_n"), prefill_ms=t.get("prompt_ms"), cached_n=cached,
                        completion_n=t.get("predicted_n"), decode_ms=t.get("predicted_ms"))


class _Assembler:
    """Builds the non-streaming reply shape from chat.completion.chunk events.

    Tool calls arrive in pieces keyed by `index`: the id and name come in the first piece
    and the arguments string in many small ones."""

    def __init__(self, on_delta: DeltaFn, on_thinking=None, key: str = "", private: bool = False):
        self.key = key
        self.private = private  # the request carried reasoning, which an error may quote
        self.t0 = time.monotonic()  # the call's start; ttft, last token and end are measured from here (build 82, item 209)
        self.t_first: float | None = None  # the first chunk of any kind
        self.t_first_token: float | None = None  # build 85: the first chunk that carried text, thinking or a tool call piece (diagnostic)
        self.t_last: float | None = None  # the last chunk that carried text, thinking or a tool call piece
        self.on_delta = on_delta
        self.on_thinking = on_thinking  # called with the running count of thinking characters, about once a second
        self.think_chars = 0
        self.think_seen = False
        self._think_told = 0.0
        self._parts = continuity.Pieces() if continuity.receiving() else None
        self.text: list[str] = []
        self.calls: dict[int, dict] = {}
        self.usage = None
        self.timings = None
        self.delivered = False
        self.finish_reason = ""
        self.finished = False  # a choice carried a finish_reason: the reply ended on purpose
        self._last_idx: int | None = None

    def stamp(self, turn):
        """Build 82 (item 209): put the call's own clock on the turn's timings: `ttft_ms` (start to the first chunk), `last_token_ms`
        and `end_ms` (start to the end of the stream). Never raises; a turn that already has none gets a small dict."""
        try:
            if self.t_first is None or turn is None:
                return turn
            t = dict(turn.timings or {})
            marks = {"ttft_ms": self.t_first - self.t0, "end_ms": time.monotonic() - self.t0}
            if self.t_last is not None:
                marks["last_token_ms"] = self.t_last - self.t0
            if self.t_first_token is not None:
                marks["first_token_ms"] = self.t_first_token - self.t0
            for k, v in marks.items():
                if v >= 0.0001:  # a call that finished in the blink of an eye (a test) has nothing worth stamping
                    t[k] = round(v * 1000, 1)
            if not t:
                return turn
            turn.timings = t
        except Exception:
            pass
        return turn

    def handle(self, _event: str, obj: dict) -> None:
        if self.t_first is None:
            self.t_first = time.monotonic()
        if isinstance(obj.get("error"), (dict, str)):
            raw = json.dumps(obj)
            if self.private or self.think_seen:
                raw = continuity.safe_error(raw)
            said = gist(redact(error_text(raw), self.key))
            err = ProviderError("the model server reported an error in the stream" + (f": {said}" if said else ""))
            err.said = server_said(raw, self.key)
            raise err
        if isinstance(obj.get("model"), str):
            self.reported = obj["model"]
        if isinstance(obj.get("usage"), dict):
            self.usage = obj["usage"]
        if isinstance(obj.get("timings"), dict):
            self.timings = obj["timings"]
        for choice in obj.get("choices") or []:
            reason = (choice.get("finish_reason") or choice.get("stop_reason")) if isinstance(choice, dict) else None
            if reason:
                self.finished = True
                if not limited(self.finish_reason):
                    self.finish_reason = str(reason)
            delta = choice.get("delta") if isinstance(choice, dict) else None
            if not isinstance(delta, dict):
                continue
            if self._parts is not None:
                if choice.get("index", 0) != 0 or len(obj["choices"]) != 1:
                    self._parts.invalid = True
                self._parts.add(delta)
            # Build 85 (item 238): thinking counts as tokens whichever key the server uses (`reasoning_content` or `reasoning`).
            think = delta.get("reasoning_content") or delta.get("reasoning")
            self.think_seen = self.think_seen or bool(think)
            if delta.get("content") or think or delta.get("tool_calls"):
                self.t_last = time.monotonic()
                if self.t_first_token is None:
                    self.t_first_token = self.t_last
            if isinstance(think, str) and think and self.on_thinking is not None:
                # The model is thinking out loud: the text stays private, only its size is reported.
                self.think_chars += len(think)
                now = time.monotonic()
                if now - self._think_told >= 1.0:
                    self._think_told = now
                    self.on_thinking(self.think_chars)
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                self.text.append(piece)
                self.delivered = True
                self.on_delta(piece)
            for tc in delta.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                idx = tc.get("index")
                if not isinstance(idx, int) or isinstance(idx, bool):
                    # No index: a piece with an id starts a new call, one without continues the last.
                    if self._last_idx is not None and not tc.get("id"):
                        idx = self._last_idx
                    else:
                        idx = max(self.calls, default=-1) + 1
                self._last_idx = idx
                slot = self.calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                if tc.get("id"):
                    slot["id"] = str(tc["id"])
                fn = tc.get("function") or {}
                if fn.get("name") and not slot["name"]:
                    slot["name"] = str(fn["name"])
                if isinstance(fn.get("arguments"), str):
                    slot["arguments"] += fn["arguments"]

    def data(self) -> dict:
        msg: dict = {"role": "assistant", "content": "".join(self.text) or None}
        if self.calls:
            msg["tool_calls"] = [
                {"id": c["id"] or None, "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"]}}
                for _i, c in sorted(self.calls.items())]
        out: dict = {"choices": [{"message": msg, **({"finish_reason": self.finish_reason} if self.finish_reason else {})}]}
        if getattr(self, "reported", ""):
            out["model"] = self.reported
        if self.usage is not None:
            out["usage"] = self.usage
        if self.timings is not None:
            out["timings"] = self.timings
        return out


class _NoToolChoice(ProviderError):
    """The server refused a request that asked for a tool call only."""


class OpenAICompatProvider:
    supports_stream = True

    def __init__(self, entry, *, trust_env: bool = True):
        self.entry = entry
        self._client = httpx.Client(timeout=entry.timeout, trust_env=trust_env)
        self.max_tokens_override: int | None = None  # set by tuning only when it clamps max_tokens
        self.reasoning_level = "default"  # Low | Medium | High as a lowercase word; "default" sends nothing
        self.window: int | None = None  # the tuned context window, when known
        self.thinking_cap: int | None = None  # build 43: lower thinking budget for tool-calling steps (None: the level's own)
        self.schema_ok = False  # set by tuning when the engine accepts a response schema
        self._stream_broken = False  # the server refused streaming once; do not ask again
        self._no_tool_choice = False  # the server refused "tool_choice" once; do not send it again
        self.strict_roles = False  # the engine's chat template needs strict user/assistant alternation (roles.py)
        self.sampling: dict = {}  # {"temperature": 0, "seed": 7}: set only by the Rig Score run, applied when a call sets none

    # Subclasses (a model on another computer) word these differently.
    def _http_error(self, status: int, text: str, key: str) -> ProviderError:
        return http_error(self.entry.name, status, text, key)

    def _transport_error(self, exc: Exception) -> ProviderError:
        return ProviderError(transport_message(self.entry.name, exc, self.entry.timeout))

    def apply_tuning(self, tuning) -> None:
        self.max_tokens_override = tuning.max_tokens if tuning.max_tokens_clamped else None
        self.schema_ok = tuning.schema_ok
        self.window = tuning.window
        self.strict_roles = self.strict_roles or bool(getattr(tuning, "strict_roles", False))

    def set_reasoning(self, level: str) -> None:
        """The Reasoning level for this run's requests (only models that declare a mode send anything)."""
        self.reasoning_level = level if level in reasoning.LEVELS else "default"

    def set_thinking_cap(self, cap: int | None) -> None:
        """A ceiling on thinking tokens for the next calls (None lifts it). Only budget and effort models are affected."""
        self.thinking_cap = cap if isinstance(cap, int) and cap > 0 else None

    def reasoning_plan(self) -> reasoning.Plan:
        base = self.max_tokens_override or self.entry.max_tokens
        return reasoning.plan(self.entry.reasoning, self.reasoning_level, base, self.window, self.thinking_cap)

    def reasoning_text(self) -> str:
        base = self.max_tokens_override or self.entry.max_tokens
        return reasoning.describe(self.entry.reasoning, self.reasoning_level, base, self.window)

    def chat(self, messages: list[dict], tools: list[dict] | None, **kw) -> AssistantTurn:
        """One model call, with one automatic second try: an engine whose chat template refuses the order of the
        messages (a 500 "roles must alternate") gets them again in the strict order, and stays on it."""
        try:
            return self._chat_once(messages, tools, **kw)
        except _NoToolChoice:
            self._no_tool_choice = True
            return self.chat(messages, tools, **kw)
        except continuity.Refused:
            return self.chat(messages, tools, **kw)  # once: this run sends no reasoning from here on
        except ProviderError as exc:
            cancel = kw.get("cancel")
            if self.strict_roles or not is_role_order_error(str(exc)) or (cancel is not None and cancel.is_set()):
                raise
            self.strict_roles = True
            return self.chat(messages, tools, **kw)

    @outcomes.observe
    def _chat_once(self, messages: list[dict], tools: list[dict] | None, *,
                   temperature: float | None = None, schema: dict | None = None,
                   on_delta: DeltaFn | None = None, cancel: StreamCancel | None = None,
                   on_thinking=None) -> AssistantTurn:
        """One model call. With `on_delta` the reply streams (text pieces go to it as they
        arrive) and the same AssistantTurn comes back at the end; any streaming trouble
        before the first piece falls back to the ordinary request."""
        # "is_error" is internal bookkeeping for the Anthropic adapter; strict servers reject it.
        wire = [{k: v for k, v in m.items() if k != "is_error" and k not in continuity.FIELDS} for m in messages]
        continuity.prepare(self, wire)
        wire = roles.merge_adjacent(wire)
        if self.strict_roles:
            wire = roles.fold_user_into_tool(wire)
        body: dict = {"model": self.entry.model, "messages": wire}
        if tools:
            body["tools"] = [
                {"type": "function", "function": t} for t in tools
            ]
            if needs_tool() and not self._no_tool_choice:
                body["tool_choice"] = "required"
        if temperature is None:
            temperature = self.sampling.get("temperature")
        if temperature is not None:
            body["temperature"] = temperature
        if self.sampling.get("seed") is not None:
            body["seed"] = self.sampling["seed"]
        for key in ("top_p", "top_k"):  # build 55: set only by trigami/overrides.py (tuning.json)
            if self.sampling.get(key) is not None:
                body[key] = self.sampling[key]
        body["max_tokens"] = self.max_tokens_override or self.entry.max_tokens  # never leave it to the server
        rp = self.reasoning_plan()
        if rp.fields:
            body.update(rp.fields)
            if rp.max_tokens:  # always above the thinking budget plus room for the answer
                body["max_tokens"] = rp.max_tokens
        if schema is not None:
            # OpenAI-style structured output; llama.cpp, vLLM and LM Studio accept it (see tuning.py).
            body["response_format"] = {
                "type": "json_schema", "json_schema": {"name": "tool_reply", "schema": schema}}
        headers = {"Content-Type": "application/json"}
        key = self.entry.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        url = f"{self.entry.base_url}/chat/completions"
        if on_delta is not None and not self._stream_broken:
            try:
                return self._chat_stream(url, body, headers, key, on_delta, cancel, on_thinking)
            except StreamFallback as fb:
                self._stream_broken = self._stream_broken or fb.permanent
        try:
            resp = cancelctl.run_cancellable(lambda: self._client.post(url, json=body, headers=headers),
                                                 cancelctl.pick(cancel), on_abandon=self._abandon_call)
        except httpx.HTTPError as exc:
            raise self._transport_error(exc) from None
        if resp.status_code != 200:
            raise self._http_error(resp.status_code, self._error_body(body, resp.status_code, resp.text), key)
        try:
            return _parse(resp.json())
        except Exception:  # any malformed shape is a provider failure, not a crash
            raise ProviderError(f"{self.entry.name} returned an unexpected response shape") from None

    @staticmethod
    def _error_body(body: dict, status: int, text: str) -> str:
        """What of an error reply may be shown. A request that carried reasoning is asked again without it after a 400 or 422 (a strict
        server, or a prompt that no longer fits); for any other failure only the known phrases are kept. A request that asked for a tool call
        only is asked again without that first."""
        if "tool_choice" in body and (status in (400, 422) or "tool_choice" in text):
            raise _NoToolChoice("the model server did not accept the request")
        if not continuity.private(body):
            return text
        if status in (400, 422):
            continuity.refuse()
        return continuity.safe_error(text)

    def _chat_stream(self, url: str, body: dict, headers: dict, key: str, on_delta: DeltaFn,
                     cancel: StreamCancel | None, on_thinking=None) -> AssistantTurn:
        sbody = dict(body, stream=True, stream_options={"include_usage": True})
        asm = _Assembler(on_delta, on_thinking, key, continuity.private(body))
        try:
            with open_stream(self._client, url, sbody, headers, cancel) as resp:
                if resp.status_code != 200:
                    text = self._error_body(body, resp.status_code, resp.read().decode("utf-8", "replace"))
                    if resp.status_code in (401, 403) or resp.status_code == 429 or (
                            resp.status_code >= 500 and resp.status_code != 501):
                        # Auth: never resend the key. Rate limit or server failure: a second request
                        # only adds load, so report it instead of retrying without streaming.
                        raise self._http_error(resp.status_code, text, key)  # never resend the key
                    raise StreamFallback(permanent=resp.status_code in (400, 404, 405, 415, 422, 501))
                ctype = (resp.headers.get("content-type") or "").lower()
                if "json" in ctype and "event-stream" not in ctype:
                    # The server ignored `stream`: this is the whole reply. Read it in place.
                    try:
                        turn = _parse(json.loads(resp.read()))
                    except Exception:
                        raise ProviderError(f"{self.entry.name} returned an unexpected response shape") from None
                    if turn.text:
                        on_delta(turn.text)
                    return turn
                try:
                    run_stream(resp, asm.handle, cancel, lambda: asm.delivered, self.entry.name,
                               complete=lambda: asm.finished)
                except ProviderError as exc:
                    # A reply the engine could not read would fail the same way again: the agent asks in another way instead.
                    if asm.delivered or (cancel is not None and cancel.is_set()) or FORMAT_ERROR.search(str(exc)):
                        raise
                    raise StreamFallback() from None
        except StreamCanceled:
            return AssistantTurn(text="".join(asm.text))  # the caller sees the cancel flag; no tools run
        except httpx.HTTPError as exc:
            if cancel is not None and cancel.is_set():
                return AssistantTurn(text="".join(asm.text))
            if isinstance(exc, httpx.TimeoutException) and not asm.delivered:
                # A server that said nothing for the whole timeout will not do better on a second try; asking
                # again would only double the wait (and the load on a server that is already struggling).
                raise self._transport_error(exc) from None
            if asm.delivered:
                raise ProviderError(f"the stream from {self.entry.name} was interrupted") from None
            raise StreamFallback() from None
        try:
            return asm.stamp(_parse(asm.data(), asm._parts))
        except Exception:
            raise ProviderError(f"{self.entry.name} returned an unexpected response shape") from None

    def _abandon_call(self) -> None:
        """A canceled run gave up on a call that has not answered: drop the connection (the session ends with the run)."""
        if cancelctl.run_is_canceled():
            self._client.close()

    def close(self) -> None:
        self._client.close()
