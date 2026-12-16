"""M2.5 review fixes: parser hardening, calibration cache safety, recall budget, probe gating.
Stub servers and mock transports only; nothing here contacts a real endpoint."""

import json
import unittest

import httpx

from trigami import cli, textmode
from trigami.calibrate import _valid_text
from trigami.registry import ModelEntry, load_registry
from trigami.tuning import (
    MAX_PROBE_BYTES, _get, _post, is_local_host, load_calibration, may_probe, origin_of,
    save_calibration, tune,
)

from .stub_server import OPENAI_PATH, oa_text
from .test_tuning import (
    OLLAMA_CHAT, StubBase, ollama_show, ollama_tags, ollama_text, props,
)

RESULT = {"mode": "native", "native_rate": 1.0, "text_rate": 0.0, "constrained_rate": None,
          "constraint_helps": False, "n": 4}


class ParserTests(StubBase):
    def test_duplicate_arguments_do_not_run_and_missing_tool_is_not_an_answer(self):
        for text in ('{"tool":"read_file","args":{"path":"a","path":"b"}}',
                     '{"tool":"read_file","tool":"read_file","args":{"path":"a"}}',
                     '{"final":"a","final":"b"}', '{"args":{}}', '{"also":[]}'):
            with self.subTest(text=text):
                parsed = self.parse(text, constrained=True)
                self.assertEqual(parsed.kind, "malformed")
                self.assertFalse(parsed.is_call)
                self.assertTrue(parsed.error)

    def test_constrained_answer_must_be_complete_and_unambiguous(self):
        call = '{"tool":"read_file","args":{"path":"a.txt"}}'
        for text in ('{"final":"cut off', '{"final":42}', '{"final":"  "}',
                     '{"final":"done",' + call[1:], call[:-1] + ',"final":"done"}',
                     '{"final":' + call + '}', call + call, call + '{"final":"done"}'):
            with self.subTest(text=text):
                parsed = self.parse(text, constrained=True)
                self.assertEqual(parsed.kind, "malformed")
                self.assertTrue(parsed.error)
                self.assertFalse(parsed.is_call)
                self.assertFalse(parsed.final)

    def test_complete_constrained_answer_with_examples_is_data(self):
        example = 'Example: ```json\n{"tool":"read_file","args":{"path":"a.txt"}}\n```'
        answer = json.dumps({"final": example})
        self.assertEqual(self.parse(answer, constrained=True), textmode.Parsed(final=example))
        self.assertEqual(self.parse('{"final":42}'), textmode.Parsed())

    def parse(self, text, **kw):
        return textmode.parse(text, self.toolbox(), **kw)

    def test_odd_tool_values_never_raise(self):
        for odd in ('["read_file"]', '{"a": 1}', "null", "7", '"x"'):
            body = '{"tool": %s, "args": {}}' % odd
            for text in (body, f"```json\n{body}\n```", f"I think {body} is right"):
                for constrained in (False, True):
                    p = self.parse(text, constrained=constrained)  # must not raise
                    self.assertFalse(p.is_call)
        p = self.parse('{"tool": ["read_file"], "args": {}}')
        self.assertEqual(p.kind, "unknown_tool")

    def test_parse_swallows_unexpected_errors(self):
        self.assertFalse(textmode.parse(None, self.toolbox()).is_call)
        self.assertFalse(textmode.parse('{"tool": "read_file", "args": 5}', self.toolbox()).is_call)

    def test_calibration_check_survives_odd_json(self):
        class R:
            text = 'prose {"tool": ["x"], "args": {}} more'
        self.assertFalse(_valid_text(R(), self.toolbox(), "read_file"))

    def test_quoted_example_in_prose_is_not_executed(self):
        text = 'You could call it like {"tool": "read_file", "args": {"path": "a.txt"}} but I am done.'
        self.assertFalse(self.parse(text).is_call)
        self.assertEqual(self.parse(text), textmode.Parsed())
        # under constrained output the same text is taken as a call
        self.assertTrue(self.parse(text, constrained=True).is_call)

    def test_whole_text_object_and_fenced_call_still_work(self):
        call = '{"tool": "read_file", "args": {"path": "a.txt"}}'
        self.assertTrue(self.parse(call).is_call)
        self.assertTrue(self.parse(f"```json\n{call}\n```").is_call)

    def test_final_object_fenced_and_unfenced(self):
        self.assertEqual(self.parse('{"final": "all done"}').final, "all done")
        self.assertEqual(self.parse('```json\n{"final": "all done"}\n```').final, "all done")
        self.assertEqual(self.parse('```json\n{"final": "all done"}\n```', constrained=True).final, "all done")

    def test_agent_does_not_run_quoted_example(self):
        provider, agent = self.agent(self.entry(), tool_mode="text")
        self.stub.queue(OPENAI_PATH, oa_text(
            'Example: {"tool": "read_file", "args": {"path": "a.txt"}} is how you read.'))
        res = agent.run("explain")
        self.assertEqual(res.status, "done")
        self.assertEqual(len(self.stub.requests), 1)


class CalibrationCacheTests(StubBase):
    def test_failed_probe_neither_uses_nor_discards_record(self):
        # No probe route answers: the identity is unknown.
        e = self.entry(tool_mode="auto")
        origin = origin_of(e.base_url)
        save_calibration(self.home, "unknown", "m", "id:m", RESULT, origin=origin)
        before = (self.home / "calibration.json").read_text()
        t = tune(e, home=self.home, trust_env=False)
        self.assertFalse(t.identity_known)
        self.assertIsNone(t.calibration)
        self.assertEqual((t.tool_mode, t.tool_mode_source), ("text", "default"))
        self.assertEqual((self.home / "calibration.json").read_text(), before)
        # a stored record with an identity that would mismatch survives too
        save_calibration(self.home, "llamacpp", "m", "old.gguf", RESULT, origin=origin)
        tune(e, home=self.home, trust_env=False)
        self.assertIsNotNone(load_calibration(self.home, "llamacpp", "m", "old.gguf", origin=origin))

    def test_probe_off_uses_stable_identity(self):
        e = self.entry(tool_mode="auto", probe=False)
        save_calibration(self.home, "unknown", "m", "id:m", RESULT, origin=origin_of(e.base_url))
        t = tune(e, home=self.home, trust_env=False)
        self.assertTrue(t.identity_known)
        self.assertEqual(t.tool_mode, "native")

    def test_record_carries_origin_and_other_servers_are_separate(self):
        save_calibration(self.home, "e", "m", "i", RESULT, origin="http://a:1")
        save_calibration(self.home, "e", "m", "i", {**RESULT, "mode": "text"}, origin="http://b:2")
        recs = json.loads((self.home / "calibration.json").read_text())["records"]
        self.assertEqual({r["origin"] for r in recs}, {"http://a:1", "http://b:2"})
        self.assertEqual(load_calibration(self.home, "e", "m", "i", origin="http://a:1")["mode"], "native")
        self.assertEqual(load_calibration(self.home, "e", "m", "i", origin="http://b:2")["mode"], "text")
        self.assertIsNone(load_calibration(self.home, "e", "m", "i", origin="http://c:3"))
        # looking up another origin with a different identity must not erase these records
        load_calibration(self.home, "e", "m", "changed", origin="http://c:3")
        self.assertEqual(len(json.loads((self.home / "calibration.json").read_text())["records"]), 2)

    def test_tune_matches_origin(self):
        self.stub.get_json["/props"] = props(8192)
        e = self.entry(tool_mode="auto")
        save_calibration(self.home, "llamacpp", "m", "m.gguf", RESULT, origin="http://elsewhere:9")
        self.assertEqual(tune(e, home=self.home, trust_env=False).tool_mode, "text")
        save_calibration(self.home, "llamacpp", "m", "m.gguf", RESULT, origin=origin_of(e.base_url))
        self.assertEqual(tune(e, home=self.home, trust_env=False).tool_mode, "native")


class _Endless(httpx.SyncByteStream):
    def __init__(self):
        self.sent = 0

    def __iter__(self):
        while self.sent < 10_000:
            self.sent += 1
            yield b"x" * 65536


class ProbeReadCapTests(unittest.TestCase):
    def test_get_and_post_stop_reading_at_the_cap(self):
        for fn in (lambda c: _get(c, "http://127.0.0.1:1/x", {}),
                   lambda c: _post(c, "http://127.0.0.1:1/x", {}, {})):
            stream = _Endless()
            client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=stream)))
            self.assertIsNone(fn(client))
            self.assertLess(stream.sent * 65536, MAX_PROBE_BYTES + 3 * 65536)

    def test_small_reply_still_parses(self):
        client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"a": 1})))
        self.assertEqual(_get(client, "http://127.0.0.1:1/x", {}), {"a": 1})
        self.assertEqual(_post(client, "http://127.0.0.1:1/x", {"q": 1}, {}), {"a": 1})


class RecallBudgetTests(StubBase):
    def test_provider_is_retuned_after_recall(self):
        self.models = self.dir / "models.toml"
        self.models.write_text(
            f'[models.o]\nprotocol = "ollama"\nbase_url = "{self.stub.url}/v1"\nmodel = "m"\nnum_ctx = 12288\n\n', encoding="utf-8")
        self.stub.get_json["/api/tags"] = ollama_tags()
        self.stub.queue("/api/show", ollama_show(model_max=16384))
        self.stub.queue(OLLAMA_CHAT, ollama_text("no idea"), ollama_text("no idea"), ollama_text("fin"))
        import contextlib
        import io
        import sys
        err = io.StringIO()
        saved = sys.stdin
        sys.stdin = io.StringIO("")
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = cli.main(["--models", str(self.models), "--workspace", str(self.root),
                                 "--model", "o", "--probe-recall", "hello"],
                                confirm=lambda t, a, r: False, trust_env=False, ask_ok=lambda q: True)
        finally:
            sys.stdin = saved
        self.assertEqual(code, 0, err.getvalue())
        bodies = self.bodies(OLLAMA_CHAT)
        first, last = bodies[0]["options"], bodies[-1]["options"]
        self.assertEqual(first["num_predict"], 3072)  # before the recall probe
        self.assertLess(last["num_predict"], first["num_predict"])  # matches the shrunk window
        self.assertEqual(last["num_ctx"], first["num_ctx"])  # num_ctx never changes


class EstimateTests(StubBase):
    def test_estimate_is_conservative(self):
        _p, agent = self.agent(self.entry(), tool_mode="text")
        payload = [{"role": "user", "content": '{"k": "v"}' * 3000}]
        chars = len(json.dumps(payload[0]))
        self.assertGreaterEqual(agent._estimate(payload, None), chars / 3)

    def test_estimate_scales_by_observed_ratio(self):
        _p, agent = self.agent(self.entry(), tool_mode="text", input_budget=100000)
        payload = [{"role": "system", "content": "s"}, {"role": "user", "content": "hello there"}]
        base = agent._estimate(payload, None)
        self.stub.queue(OPENAI_PATH, {**oa_text("hi"), "usage": {"prompt_tokens": 50000}})
        agent.run("hello there")
        self.assertEqual(agent._ratio, 4.0)  # capped
        self.assertGreater(agent._estimate(payload, None), base * 3.5)


class ProbeGatingTests(unittest.TestCase):
    def test_is_local_host(self):
        for url in ("http://127.0.0.1:8080/v1", "http://[::1]:1/v1", "http://localhost:11434",
                    "http://192.168.1.5/v1", "http://10.0.0.2/v1", "http://172.16.3.4/v1",
                    "http://gpu-box:8000/v1", "http://box.local/v1", "http://169.254.1.1/v1"):
            self.assertTrue(is_local_host(url), url)
        for url in ("http://8.8.8.8/v1", "https://models.example.com/v1", "http://93.184.216.34/v1"):
            self.assertFalse(is_local_host(url), url)

    def _tune(self, entry):
        seen = []

        def handler(request):
            seen.append(str(request.url))
            return httpx.Response(404)
        client = httpx.Client(transport=httpx.MockTransport(handler))
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            tune(entry, home=Path(d), trust_env=False, client=client)
        return seen

    def test_public_host_not_probed_unless_explicit(self):
        e = ModelEntry("t", base_url="https://models.example.com/v1", model="m")
        self.assertFalse(may_probe(e))
        self.assertEqual(self._tune(e), [])
        e2 = ModelEntry("t", base_url="https://models.example.com/v1", model="m", probe_explicit=True)
        self.assertTrue(may_probe(e2))
        self.assertGreater(len(self._tune(e2)), 0)

    def test_local_hosts_probed_by_default_and_probe_false_wins(self):
        self.assertGreater(len(self._tune(ModelEntry("t", base_url="http://192.168.1.5:8000/v1", model="m"))), 0)
        self.assertEqual(self._tune(ModelEntry("t", base_url="http://192.168.1.5:8000/v1", model="m", probe=False,
                                                probe_explicit=True)), [])

    def test_denylisted_host_never_probed_even_if_explicit(self):
        e = ModelEntry("t", base_url="https://api.openai.com/v1", model="m", probe_explicit=True)
        self.assertFalse(may_probe(e))
        self.assertEqual(self._tune(e), [])

    def test_registry_records_explicit_probe(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "models.toml"
            p.write_text('[models.a]\nbase_url = "http://x.example.com/v1"\nprobe = true\n'
                         '[models.b]\nbase_url = "http://x.example.com/v1"\n', encoding="utf-8")
            reg = load_registry(p)
        self.assertTrue(reg["a"].probe_explicit)
        self.assertFalse(reg["b"].probe_explicit)
        self.assertTrue(reg["b"].probe)

    def test_cost_note_only_for_non_local(self):
        self.assertEqual(cli._cost_note(ModelEntry("t", base_url="http://127.0.0.1:1/v1")), "")
        self.assertIn("may cost money on a paid API",
                      cli._cost_note(ModelEntry("t", base_url="https://models.example.com/v1")))
