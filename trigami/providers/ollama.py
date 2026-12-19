"""Ollama native /api/chat adapter (non-streaming).

Docs (checked 2026-10-26): https://github.com/ollama/ollama/blob/main/docs/api.md
  - POST /api/chat takes options.num_ctx, `format` (the string "json" or a JSON
    schema object), `tools`, `stream`; the reply has message.tool_calls[].function
    {name, arguments (an OBJECT, no id)}, prompt_eval_count and eval_count.

The URL is built from the ORIGIN of the registry base_url only, never from
anything a server returns. Every request sends the same num_ctx so Ollama never
reloads the model with a different window or silently truncates differently.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import httpx

from ..registry import DEFAULT_OLLAMA_NUM_CTX
from . import cancelctl
from .. import outcomes
from .base import AssistantTurn, ProviderError, ToolCall, http_error, make_timings, token_count


def origin_of(base_url: str) -> str:
    """scheme://host[:port] of a URL. Probes and native endpoints are built from this."""
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}"


def _to_wire(messages: list[dict]) -> list[dict]:
    """Internal OpenAI-style messages -> Ollama messages."""
    names: dict[str, str] = {}
    out: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "assistant":
            msg: dict = {"role": "assistant", "content": m.get("content") or ""}
            calls = []
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                raw = fn.get("arguments", {})
                try:
                    args = json.loads(raw) if isinstance(raw, str) else raw
                except ValueError:
                    args = {}
                names[str(tc.get("id"))] = fn.get("name", "")
                calls.append({"function": {"name": fn.get("name", ""), "arguments": args if isinstance(args, dict) else {}}})
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
        elif role == "tool":
            msg = {"role": "tool", "content": m.get("content") or ""}
            name = names.get(str(m.get("tool_call_id")))
            if name:
                msg["tool_name"] = name
            out.append(msg)
        else:
            content = m.get("content") or ""
            if isinstance(content, list):  # OpenAI-style parts: text stays, data: images go to Ollama's `images`
                texts = [p["text"] for p in content if isinstance(p, dict) and p.get("type") == "text"
                         and isinstance(p.get("text"), str)]
                images = []
                for p in content:
                    url = (p.get("image_url") or {}).get("url", "") if isinstance(p, dict) and p.get("type") == "image_url" else ""
                    head, _, data = url.partition(",")
                    if url.startswith("data:") and head.endswith(";base64") and data:
                        images.append(data)
                msg = {"role": role, "content": "\n".join(texts)}
                if images:
                    msg["images"] = images
                out.append(msg)
            else:
                out.append({"role": role, "content": content})
    return out


def _parse(data: dict) -> AssistantTurn:
    msg = data["message"]
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        raw = fn.get("arguments", {})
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
    outcomes.note("reported", data.get("model"))
    return AssistantTurn(text=content if isinstance(content, str) else "", tool_calls=calls,
                         prompt_tokens=token_count(data.get("prompt_eval_count")), timings=_timings(data),
                         finish_reason="length" if data.get("done_reason") == "length" else "")


def _ms(ns: object) -> float | None:
    return ns / 1e6 if isinstance(ns, (int, float)) and not isinstance(ns, bool) else None


def _timings(data: dict) -> dict | None:
    """Ollama reports counts and nanosecond durations; it has no cached-token field,
    and prompt_eval_count covers only the tokens it evaluated this call."""
    return make_timings(prompt_n=data.get("prompt_eval_count"), prefill_ms=_ms(data.get("prompt_eval_duration")),
                        completion_n=data.get("eval_count"), decode_ms=_ms(data.get("eval_duration")),
                        load_ms=_ms(data.get("load_duration")))


class OllamaProvider:
    def __init__(self, entry, *, trust_env: bool = True):
        self.entry = entry
        self._client = httpx.Client(timeout=entry.timeout, trust_env=trust_env)
        # Fixed for the life of the provider: set once by apply_tuning before the first call.
        self.num_ctx: int = entry.num_ctx or entry.context_window or DEFAULT_OLLAMA_NUM_CTX
        self.max_tokens: int = entry.max_tokens
        self.schema_ok = True
        self.sampling: dict = {}  # {"temperature": 0, "seed": 7}: set only by the Rig Score run

    def apply_tuning(self, tuning) -> None:
        if tuning.num_ctx:
            self.num_ctx = tuning.num_ctx
        self.max_tokens = tuning.max_tokens
        self.schema_ok = tuning.schema_ok

    @outcomes.observe
    def chat(self, messages: list[dict], tools: list[dict] | None, *,
             temperature: float | None = None, schema: dict | None = None) -> AssistantTurn:
        options: dict = {"num_ctx": self.num_ctx, "num_predict": self.max_tokens}
        if temperature is None:
            temperature = self.sampling.get("temperature")
        if temperature is not None:
            options["temperature"] = temperature
        if self.sampling.get("seed") is not None:
            options["seed"] = self.sampling["seed"]
        body: dict = {"model": self.entry.model, "messages": _to_wire(messages),
                      "stream": False, "options": options}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        if schema is not None:
            body["format"] = schema
        headers = {"Content-Type": "application/json"}
        key = self.entry.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        url = f"{origin_of(self.entry.base_url)}/api/chat"
        try:
            resp = cancelctl.run_cancellable(lambda: self._client.post(url, json=body, headers=headers),
                                                 cancelctl.pick(None), on_abandon=self._abandon_call)
        except httpx.HTTPError as exc:
            raise ProviderError(f"request to {self.entry.name} failed: {type(exc).__name__}") from None
        if resp.status_code != 200:
            raise http_error(self.entry.name, resp.status_code, resp.text, key)
        try:
            return _parse(resp.json())
        except Exception:
            raise ProviderError(f"{self.entry.name} returned an unexpected response shape") from None

    def _abandon_call(self) -> None:
        """A canceled run gave up on a call that has not answered: drop the connection (the session ends with the run)."""
        if cancelctl.run_is_canceled():
            self._client.close()

    def close(self) -> None:
        self._client.close()
