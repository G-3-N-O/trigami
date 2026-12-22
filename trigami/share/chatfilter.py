"""What a paired computer may send to the shared model.

The listener copies only the fields below into the request it makes to the engine. Anything else
(a different `model`, `n`, engine-specific switches such as `grammar`, `logit_bias`, `chat_template_kwargs`,
file or URL content parts) is dropped or refused, so the caller gets chat, tool calls and inline
images and nothing that reaches the engine's other features. See ARCHITECTURE 1.24."""

from __future__ import annotations

ALLOWED_KEYS = ("messages", "tools", "tool_choice", "stream", "stream_options", "temperature", "top_p",
                "max_tokens", "stop", "response_format", "seed", "reasoning_budget_tokens", "reasoning_effort")
REASONING_BUDGET_CAP = 65536
MESSAGE_KEYS = ("role", "content", "name", "tool_calls", "tool_call_id")
MAX_TOKENS_CAP = 32768
MAX_IMAGE_URL = 4 * 1024 * 1024  # characters of one data: URL
MAX_MESSAGES = 4000
MAX_TOOLS = 128
ROLES = ("system", "user", "assistant", "tool", "developer")


class ChatRefused(ValueError):
    """The request asks for something this listener does not offer. The message is safe to show."""


def _number(v: object, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ChatRefused(f"{name} must be a number")
    return v


def _part(part: object) -> dict:
    if not isinstance(part, dict):
        raise ChatRefused("message content parts must be objects")
    kind = part.get("type")
    if kind == "text" and isinstance(part.get("text"), str):
        return {"type": "text", "text": part["text"]}
    if kind == "image_url":
        img = part.get("image_url")
        url = img.get("url") if isinstance(img, dict) else None
        if not isinstance(url, str) or not url[:5].lower() == "data:":
            raise ChatRefused("images must be sent inline (a data: URL); links are not followed")
        if len(url) > MAX_IMAGE_URL:
            raise ChatRefused("that image is too large")
        return {"type": "image_url", "image_url": {"url": url}}
    raise ChatRefused("only text and inline images are accepted")


def _message(m: object) -> dict:
    if not isinstance(m, dict):
        raise ChatRefused("each message must be an object")
    out = {k: m[k] for k in MESSAGE_KEYS if k in m}
    if out.get("role") not in ROLES:
        raise ChatRefused("each message needs a role")
    from ..providers.continuity import FIELDS, PER_REPLY
    fields = [key for key in FIELDS if key in m]
    if fields:
        value = m[fields[0]]
        if len(fields) != 1 or out["role"] != "assistant" or not isinstance(value, str):
            raise ChatRefused("only one assistant reasoning text field is allowed")
        try:
            if len(value) > PER_REPLY or len(value.encode()) > PER_REPLY:
                raise ChatRefused("assistant reasoning is too long")
        except UnicodeError:
            raise ChatRefused("invalid assistant text") from None
        out[fields[0]] = value
    content = out.get("content")
    if isinstance(content, list):
        out["content"] = [_part(p) for p in content]
    elif content is not None and not isinstance(content, str):
        raise ChatRefused("message content must be text or a list of parts")
    calls = out.get("tool_calls")
    if calls is not None and (not isinstance(calls, list) or len(calls) > MAX_TOOLS
                              or not all(isinstance(c, dict) for c in calls)):
        raise ChatRefused("tool_calls must be a list of objects")
    for k in ("name", "tool_call_id"):
        if k in out and not isinstance(out[k], str):
            raise ChatRefused(f"{k} must be text")
    return out


def sanitize_chat(body: dict, model_name: str) -> dict:
    """The request body the engine will see, or ChatRefused."""
    out: dict = {k: body[k] for k in ALLOWED_KEYS if k in body}
    msgs = out.get("messages")
    if "messages" in out:
        if not isinstance(msgs, list) or len(msgs) > MAX_MESSAGES:
            raise ChatRefused("messages must be a list")
        from ..providers.continuity import FIELDS, TOTAL
        out["messages"] = [_message(m) for m in msgs]
        if sum(len(m[k].encode()) for m in out["messages"] for k in FIELDS if k in m) > TOTAL:
            raise ChatRefused("too much assistant reasoning")
    tools = out.get("tools")
    if tools is not None and (not isinstance(tools, list) or len(tools) > MAX_TOOLS
                              or not all(isinstance(t, dict) for t in tools)):
        raise ChatRefused("tools must be a list of objects")
    if "tool_choice" in out and not isinstance(out["tool_choice"], (str, dict)):
        raise ChatRefused("tool_choice must be text or an object")
    if "stream" in out and not isinstance(out["stream"], bool):
        raise ChatRefused("stream must be true or false")
    if "stream_options" in out:
        so = out["stream_options"]
        if not isinstance(so, dict):
            raise ChatRefused("stream_options must be an object")
        out["stream_options"] = {"include_usage": so.get("include_usage") is True}
    for k in ("temperature", "top_p", "seed"):
        if k in out:
            _number(out[k], k)
    if "max_tokens" in out:
        mt = _number(out["max_tokens"], "max_tokens")
        out["max_tokens"] = max(1, min(int(mt), MAX_TOKENS_CAP))
    if "reasoning_budget_tokens" in out:  # a thinking cap for the engine (0 turns thinking off)
        rb = _number(out["reasoning_budget_tokens"], "reasoning_budget_tokens")
        out["reasoning_budget_tokens"] = max(0, min(int(rb), REASONING_BUDGET_CAP))
    if "reasoning_effort" in out and out["reasoning_effort"] not in ("low", "medium", "high"):
        raise ChatRefused("reasoning_effort must be low, medium or high")
    if "stop" in out:
        stop = out["stop"]
        if isinstance(stop, str):
            pass
        elif not (isinstance(stop, list) and len(stop) <= 8 and all(isinstance(x, str) for x in stop)):
            raise ChatRefused("stop must be text or a short list of text")
    if "response_format" in out and not isinstance(out["response_format"], dict):
        raise ChatRefused("response_format must be an object")
    out["model"] = model_name  # the caller cannot pick another model
    return out
