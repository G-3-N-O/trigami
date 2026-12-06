"""The monthly Claude API cap, applied to one provider (build 31; the ledger and the rules are in apispend.py).

`MeteredProvider` wraps a Claude API key model. Before each `chat` it asks `apispend.allowed` and raises a
`ProviderError` with a plain sentence when this month's total has reached the cap; after a good call it adds the
call's tokens to the total. Streaming happens inside `chat` (the `on_delta` argument), so one check covers it.
The cap is a "stop after" limit: the call that crosses it is paid, the next is refused, so the total can pass the
cap by at most one call. Everything else (supports_stream, sampling, set_reasoning, close, ...) is the wrapped
provider's own.
"""

from __future__ import annotations

import json
from pathlib import Path

from .. import tokens as tkn
from .. import apispend
from ..config import api_monthly_dollars, config_home
from .base import ProviderError

CHARS_PER_TOKEN = tkn.CONSERVATIVE  # when the API reported no token counts: a cautious estimate (more tokens, more dollars)


class MeteredProvider:
    def __init__(self, inner, model: str, home: Path | None = None):
        self._inner = inner
        self._model = model
        self._home = Path(home) if home else None  # None: the config home, looked up at each call

    # Everything the agent and session ask of a provider that this class does not define goes to the wrapped one.
    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)

    @property
    def supports_stream(self) -> bool:
        return bool(getattr(self._inner, "supports_stream", False))

    @property
    def sampling(self):
        return self._inner.sampling

    def close(self) -> None:
        self._inner.close()

    def chat(self, messages, tools, **kw):
        home = self._home or config_home()
        ok, why = apispend.allowed(home, api_monthly_dollars(home))
        if not ok:
            raise ProviderError(why)
        try:  # build 69 (B5, M4): a backstop; a registered secret (a saved login's password) is never sent to a provider
            from .. import redact
            messages = redact.scrub_registered(messages)
        except Exception:
            pass
        turn = self._inner.chat(messages, tools, **kw)
        try:
            tin = turn.prompt_tokens
            if not isinstance(tin, int) or isinstance(tin, bool):
                tin = tkn.floor(len(json.dumps(messages, default=str)), CHARS_PER_TOKEN) + 1
            tout = (getattr(turn, "timings", None) or {}).get("completion_tokens")
            if not isinstance(tout, (int, float)) or isinstance(tout, bool):
                tout = tkn.floor(len(str(turn.text or "")) + len(json.dumps([c.arguments for c in turn.tool_calls], default=str)), CHARS_PER_TOKEN) + 1
            apispend.charge(home, self._model, int(tin), int(tout))
        except Exception:
            pass  # the call is paid for either way; a counting problem must not lose the answer
        return turn
