"""Build 121 (2.2.0, A4): when a model server could not read the model's own reply, the audit log keeps the start of what the server said.

Log only. A reply the server quotes can hold the model's thinking, which no log may keep, so its size is written instead.
"""

import json

import httpx
import pytest

from trigami import redact
from trigami.providers import ProviderError
from trigami.providers.base import SAID_CHARS, http_error
from trigami.providers.continuity import Run
from trigami.providers.openai_compat import OpenAICompatProvider, _Assembler
from trigami.registry import ModelEntry

from .gate_helpers import say
from .test_build121_reply_help import ReplyCase
from .test_continuity import PEG, SECRET, record, serve

THOUGHT = "sentinel-thought"


def body(message, **more):
    return json.dumps({"error": {"code": 500, "message": message, **more}})


def test_a_long_message_is_kept_far_past_what_the_person_sees():
    message = "failed to parse tool call: " + " ".join(f"word{i}" for i in range(600))
    err = http_error("small", 500, body(message), "")
    assert len(str(err)) < 500 and err.said == message[:SAID_CHARS + 256]


def test_the_key_and_a_quoted_reply_are_left_out():
    err = http_error("small", 500, body(f"key-abcdef: Failed to parse input at pos 7: <think>{THOUGHT}"), "key-abcdef")
    assert err.said == f"[redacted]: Failed to parse input at pos 7 ({len(': <think>' + THOUGHT)} characters of the reply left out)"


@pytest.mark.parametrize("stream", [True, False])
def test_a_request_that_carried_thinking_keeps_only_the_known_words(stream):
    provider = OpenAICompatProvider(ModelEntry("small", "http://127.0.0.1:111/v1", model="small"))
    run = Run()
    message = record(run, provider)
    serve(provider, lambda r: httpx.Response(500, text=body(f"{PEG} {SECRET}")))
    with run.call([message]), pytest.raises(ProviderError) as err:
        provider.chat([message], None, **({"on_delta": lambda _t: None} if stream else {}))
    provider.close()
    assert err.value.said == PEG


def test_an_error_inside_a_stream():
    plain, thinking = _Assembler(lambda *_: None), _Assembler(lambda *_: None)
    with pytest.raises(ProviderError) as err:
        plain.handle("", json.loads(body(PEG + " because of this")))
    assert err.value.said == PEG + " because of this"
    thinking.handle("", {"choices": [{"delta": {"reasoning": THOUGHT}}]})
    with pytest.raises(ProviderError) as err:
        thinking.handle("", json.loads(body(f"{PEG} {THOUGHT}")))
    assert err.value.said == PEG


class AuditRowTests(ReplyCase):
    def rows(self):
        lines = self.audit_path.read_text(encoding="utf-8").splitlines() if self.audit_path.exists() else []
        return [r["args"] for r in map(json.loads, lines) if r["tool"] == "reply_rejected"]

    def run_with(self, error):
        agent, model, _fb = self.make(lambda text, messages, n: error if n == 1 else say('{"final": "It says hello."}' if text else "It says hello."))
        res = self.run_agent(agent, "what does a.txt say?")
        return res, model

    def test_one_row_per_rejected_reply_with_the_servers_words(self):
        self.run_with(http_error("small", 500, body(PEG), ""))
        self.assertEqual([(r["step"], r["format"], r["said"]) for r in self.rows()], [(1, "native", PEG)])

    def test_the_text_is_scrubbed_before_it_is_cut(self):
        secret = "hunter2-hunter2-hunter2"
        redact.register(secret)
        self.addCleanup(redact.unregister, secret)
        words = "failed to parse tool call: "
        self.run_with(http_error("small", 500, body(words + "a " * ((SAID_CHARS - len(words)) // 2 - 4) + secret + " b" * 400), ""))
        [row] = self.rows()
        self.assertLessEqual(len(row["said"]), SAID_CHARS)
        self.assertNotIn("hunter2", row["said"])

    def test_an_error_without_the_longer_message_is_logged_as_it_is(self):
        self.run_with(ProviderError("other computer: failed to parse tool call"))
        self.assertEqual([r["said"] for r in self.rows()], ["other computer: failed to parse tool call"])

    def test_any_other_error_writes_no_row_and_ends_as_before(self):
        res, model = self.run_with(http_error("small", 500, body("out of memory"), ""))
        self.assertEqual((res.status, model.n, self.rows()), ("provider_error", 1, []))
