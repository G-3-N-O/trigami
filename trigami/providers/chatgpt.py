"""A fallback model that runs on the user's own ChatGPT plan (Continue with ChatGPT, see chatgpt_auth.py).

Text in, text out, like the Claude and Codex program providers: the conversation goes to the public Responses
API as one user message with no tools, and Trigami parses the reply and runs any tool itself under its own
rules. The request follows OpenAI's open-source plan-usage rules: POST /v1/responses with `store: false` and
`stream: true`, the system rules in `instructions` (system-role items are rejected), none of the fields the
plan route refuses (temperature, max_output_tokens, ...), and a request counts as done only after
`response.completed` arrives. No retries beyond one token refresh and a short bounded wait on a 503.

Never in an error message, a log or an audit entry: a token, a header, a response body.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import httpx

from . import cancelctl
from .. import outcomes
from .base import AssistantTurn, ProviderError, clip, make_timings, token_count
from .chatgpt_auth import USAGE_URL, AuthError, ChatGptAuth, TransientAuthError
from .cli import parse_reply, render_prompt
from .stream import StreamCanceled, open_stream, sse_events

_MODEL_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}")
INSTRUCTIONS = ("You are a text-only language model inside another program. You have no tools. Answer the "
                "conversation you are given and follow its instructions about reply format.")
PLAN_NOTICE = ("This request runs on your ChatGPT plan, and its usage limit is shared with your other ChatGPT "
               "apps. Your conversation is sent to OpenAI.")

_auth_factory = None  # tests replace this: a callable returning a ChatGptAuth


def default_auth(home: Path | None = None, *, trust_env: bool = True) -> ChatGptAuth:
    if _auth_factory is not None:
        return _auth_factory()
    from ..config import config_home
    return ChatGptAuth(home or config_home(), trust_env=trust_env)


def _fail(message: str) -> ProviderError:
    return ProviderError("ChatGPT: " + message)


# error.code from a response.failed event or a JSON error body -> what to tell the user (fixed words only)
_CODES = {
    "subscription_sharing_user_not_eligible":
        "ChatGPT plan use is not available for this account, workspace or policy. Use an API key instead.",
    "subscription_sharing_usage_limit_exceeded":
        f"your ChatGPT plan usage limit is reached for now. Manage usage at {USAGE_URL}",
    "subscription_sharing_usage_unavailable": "ChatGPT plan usage is temporarily unavailable; try again later.",
    "subscription_sharing_user_unavailable": "ChatGPT plan usage is temporarily unavailable; try again later.",
    "subscription_sharing_unsupported_capability": "the request used something the ChatGPT plan route does not support.",
    "subscription_sharing_route_not_supported": "OpenAI refused this route for the ChatGPT plan.",
    "subscription_sharing_invalid_user": "OpenAI did not accept the sign-in for this request.",
    "chatpass_v2_scope_not_authorized": "this sign-in is not authorized for ChatGPT plan use.",
    "chatpass_v2_invalid_authorization_context": "this sign-in is not authorized for ChatGPT plan use.",
}


def _code_of(obj) -> str:
    if isinstance(obj, dict):
        e = obj.get("error")
        c = e.get("code") if isinstance(e, dict) else e
        if isinstance(c, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", c):
            return c
    return ""


def _http_error(status: int, text: str) -> ProviderError:
    err = _http_error_text(status, text)
    err.status = status
    return err


def _http_error_text(status: int, text: str) -> ProviderError:
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    code = _code_of(body)
    if code in _CODES:
        return _fail(_CODES[code])
    detail = ""  # an admission error's {"detail": ...} text is never shown: it is not a stable code
    if status == 401:
        return _fail("OpenAI did not accept the signed-in account or its ChatGPT plan permission (HTTP 401)." + detail)
    if status == 403:
        return _fail("OpenAI refused the request (HTTP 403), for example because of a region or policy limit." + detail)
    if status == 429:
        return _fail(f"your ChatGPT plan usage limit is reached for now. Manage usage at {USAGE_URL}")
    if status == 503:
        return _fail("ChatGPT plan routing is unavailable right now (HTTP 503); try again later.")
    return _fail(f"OpenAI returned HTTP {status}.{detail}")


class ChatGptProvider:
    supports_stream = False
    schema_ok = False
    left_pictures_out = True  # build 126: the prompt is plain text, so no picture reaches the model as a picture

    def __init__(self, entry, *, trust_env: bool = True, auth: ChatGptAuth | None = None):
        self.entry = entry
        self._auth = auth
        self._trust_env = trust_env
        self._client = httpx.Client(timeout=entry.timeout, trust_env=trust_env)
        self.sampling: dict = {}
        self._model: str | None = None

    @property
    def auth(self) -> ChatGptAuth:
        if self._auth is None:
            self._auth = default_auth(trust_env=self._trust_env)
        return self._auth

    def close(self) -> None:
        self._client.close()

    def _slug(self, token: str) -> str:
        if self._model:
            return self._model
        want = self.entry.model
        if want and want not in ("default", "auto"):
            if not _MODEL_OK.fullmatch(want):
                raise _fail("the model id has characters that are not allowed")
            self._model = want
            return want
        models = list_models(self.auth, token, client=self._client)
        if not models:
            raise _fail("your account lists no models for plan use")
        self._model = models[0]["slug"]
        return self._model

    def _post(self, token: str, body: dict, cancel):
        ep = self.auth.ep.api + "/responses"
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                   "Accept": "text/event-stream"}
        return open_stream(self._client, ep, body, headers, cancel)

    @outcomes.observe
    def chat(self, messages: list[dict], tools: list[dict] | None, *, temperature: float | None = None,
             schema: dict | None = None, on_delta=None, cancel=None) -> AssistantTurn:
        # temperature, schema and on_delta are accepted and dropped: the plan route rejects sampling fields
        cancel = cancelctl.pick(cancel)  # build 69: the agent passes none for this non-streaming provider; the run's own flag is used
        prompt = render_prompt(messages, tools)
        refreshed = force = False  # one refresh per call, only after a 401
        waits = [1.0, 3.0]
        while True:
            try:
                token, _cid = self.auth.access_token(force=force)
                force = False
            except AuthError as exc:
                raise _fail(str(exc)) from None
            try:
                slug = self._slug(token)
            except ProviderError as exc:
                if getattr(exc, "status", 0) == 401 and not refreshed:
                    refreshed = force = True
                    continue
                raise
            body = {"model": slug, "instructions": INSTRUCTIONS, "store": False, "stream": True,
                    "input": [{"role": "user", "content": [{"type": "input_text", "text": prompt}]}]}
            text: list[str] = []
            try:
                with self._post(token, body, cancel) as resp:
                    if resp.status_code != 200:
                        raw = resp.read().decode("utf-8", "replace")[:4000]
                        if resp.status_code == 401 and not refreshed:
                            refreshed = force = True  # one refresh, then one more try
                            continue
                        if resp.status_code == 503 and waits and not (cancel is not None and cancel.is_set()):
                            time.sleep(waits.pop(0))
                            continue
                        raise _http_error(resp.status_code, raw)
                    return self._read(resp, text, cancel, tools)
            except StreamCanceled:
                return AssistantTurn(text="".join(text))
            except httpx.HTTPError:
                if cancel is not None and cancel.is_set():
                    return AssistantTurn(text="".join(text))
                raise _fail("could not reach OpenAI (the request failed or the stream was interrupted)") from None

    def _read(self, resp, text: list[str], cancel, tools) -> AssistantTurn:
        completed, usage = False, None
        for _event, data in sse_events(resp):
            if cancel is not None and cancel.is_set():
                raise StreamCanceled()
            if not data.strip() or data.strip() == "[DONE]":
                continue
            try:
                ev = json.loads(data)
            except ValueError:
                raise _fail("OpenAI sent a stream event that is not JSON") from None
            if not isinstance(ev, dict):
                continue
            kind = ev.get("type")
            if kind == "response.output_text.delta" and isinstance(ev.get("delta"), str):
                text.append(ev["delta"])
            elif kind == "response.completed":
                completed = True
                r = ev.get("response")
                usage = r.get("usage") if isinstance(r, dict) else None
                break
            elif kind == "response.failed":
                r = ev.get("response")
                code = _code_of(r if isinstance(r, dict) else {})
                raise _fail(_CODES.get(code) or (f"the request failed ({code})." if code else "the request failed."))
            elif kind == "response.incomplete":
                raise _fail("the reply was cut short by OpenAI (incomplete); try again.")
            elif kind == "error":
                code = _code_of(ev) or _code_of({"error": ev.get("code")})
                raise _fail(_CODES.get(code) or "OpenAI reported an error in the stream.")
        if not completed:
            raise _fail("the stream ended before the reply was complete")
        outcomes.note("reported", r.get("model") if isinstance(r, dict) else None)
        turn = parse_reply("".join(text), tools)
        turn.prompt_tokens = token_count(usage.get("input_tokens")) if isinstance(usage, dict) else None
        if isinstance(usage, dict):  # the reply size, for the usage dashboard (1.20)
            turn.timings = make_timings(completion_n=usage.get("output_tokens"))
        return turn


def list_models(auth: ChatGptAuth, token: str, *, client: httpx.Client | None = None) -> list[dict]:
    """[{slug, display_name}] the signed-in account may use, in the server's order (visibility "list" only)."""
    own = client is None
    client = client or httpx.Client(timeout=30.0)
    try:
        resp = client.get(auth.ep.api + "/models", headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError:
        raise _fail("could not reach OpenAI to list your models") from None
    finally:
        if own:
            client.close()
    if resp.status_code != 200:
        raise _http_error(resp.status_code, resp.text[:4000])
    try:
        items = resp.json().get("models")
    except (ValueError, AttributeError):
        items = None
    out = []
    for m in items if isinstance(items, list) else []:
        if isinstance(m, dict) and m.get("visibility") == "list" and isinstance(m.get("slug"), str) \
                and _MODEL_OK.fullmatch(m["slug"]):
            out.append({"slug": m["slug"], "display_name": clip(str(m.get("display_name") or m["slug"]), 80)})
    return out[:100]


__all__ = ["ChatGptProvider", "default_auth", "list_models", "PLAN_NOTICE", "TransientAuthError"]
