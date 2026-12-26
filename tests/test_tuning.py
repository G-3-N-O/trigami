"""M2.5a: context probe and tool-reliability probe. Stub servers only.

The stubs below mimic the SHAPES documented for Ollama, llama.cpp, LM Studio,
vLLM and OpenAI chat (doc URLs are in trigami/tuning.py and
trigami/providers/ollama.py). Nothing here ever contacts a real model.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import cli, speed, textmode
from trigami.agent import Agent
from trigami.calibrate import PROMPTS, needle_probe, run_calibration
from trigami.executor import Executor
from trigami.policy import Policy
from trigami.providers import ProviderError, make_provider
from trigami.registry import ModelEntry, RegistryError, load_registry
from trigami.tools import Toolbox
from trigami.track import Tracker
from trigami.tuning import (
    build_tuning, clamp_max_tokens, is_hosted, load_calibration, resolve_tool_mode, save_calibration,
    origin_of, tune, tuning_details, tuning_line, with_recall,
)

from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text

REPO = Path(__file__).resolve().parent.parent
OLLAMA_CHAT = "/api/chat"


def ollama_show(model_max=131072, quant="Q4_K_M", num_ctx_line=""):
    # Shape from https://github.com/ollama/ollama/blob/main/docs/api.md (POST /api/show)
    return {
        "details": {"format": "gguf", "family": "llama", "quantization_level": quant},
        "model_info": {"general.architecture": "llama", "llama.context_length": model_max},
        "parameters": num_ctx_line,
    }


def ollama_tags(name="m:latest", digest="a" * 64):
    # GET /api/tags. Doc: https://github.com/ollama/ollama/blob/main/docs/api.md (models[].digest,
    # details.quantization_level)
    return {"models": [{"name": name, "model": name, "digest": digest,
                        "details": {"quantization_level": "Q4_K_M"}}]}


# POST /api/chat replies below follow https://github.com/ollama/ollama/blob/main/docs/api.md
# (message.content, message.tool_calls[].function.{name,arguments as an object, no id},
# prompt_eval_count, eval_count, done).
def ollama_text(text, prompt_tokens=10):
    return {"model": "m", "message": {"role": "assistant", "content": text}, "done": True,
            "prompt_eval_count": prompt_tokens, "eval_count": 5}


def ollama_call(name, args):
    return {"model": "m", "message": {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": name, "arguments": args}}]}, "done": True, "prompt_eval_count": 12}


def props(n_ctx=4096, path="m.gguf", slots=1):
    # llama.cpp server GET /props.
    # Doc: https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md
    # (default_generation_settings.n_ctx, total_slots, model_path)
    return {"default_generation_settings": {"n_ctx": n_ctx}, "total_slots": slots, "model_path": path}


def lmstudio_v0(max_ctx=131072, loaded=None, quant="Q4_K_M"):
    # LM Studio GET /api/v0/models/{id}. Doc: https://lmstudio.ai/docs/developer/rest/endpoints
    # (max_context_length, quantization, state). loaded_context_length is NOT on that page: unverified.
    body = {"id": "m", "max_context_length": max_ctx, "quantization": quant, "state": "loaded"}
    if loaded:
        body["loaded_context_length"] = loaded
    return body


def lmstudio_v1(max_ctx=131072, loaded=16384, quant="Q4_K_M"):
    # LM Studio GET /api/v1/models. Doc: https://lmstudio.ai/docs/developer/rest/list
    # (models[].max_context_length, quantization.name, loaded_instances[].config.context_length).
    # Matching a model by "key" is not documented: unverified.
    return {"models": [{"key": "m", "max_context_length": max_ctx, "quantization": {"name": quant},
                        "loaded_instances": [{"config": {"context_length": loaded}}] if loaded else []}]}


def vllm_models(max_len=16384):
    # vLLM GET /v1/models. Doc: https://docs.vllm.ai/en/latest/serving/online_serving/ lists the
    # endpoint but NOT max_model_len or root: both are unverified against the docs.
    return {"data": [{"id": "m", "root": "/models/m", "max_model_len": max_len}]}


def text_call(name, args):
    return oa_text("```json\n" + json.dumps({"tool": name, "args": args}) + "\n```")


CALL_ARGS = {"read_file": {"path": "notes.txt"}, "shell": {"command": "echo hello"},
             "fetch_url": {"url": "https://example.com/"}, "plan": {"action": "set", "steps": "a\nb\nc"}}


def good_native_replies():
    return [oa_calls((f"c{i}", name, CALL_ARGS[name])) for i, (_p, name) in enumerate(PROMPTS)]


class StubBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        self.stub.script.clear()
        self.stub.get_json.clear()
        self.stub.requests.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name).resolve()
        self.home = self.dir / "home"
        self.root = self.dir / "ws"
        self.root.mkdir()
        (self.root / "a.txt").write_text("hello")
        env = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def entry(self, **kw):
        kw.setdefault("base_url", f"{self.stub.url}/v1")
        kw.setdefault("model", "m")
        return ModelEntry("t", **kw)

    def bodies(self, path):
        return [r["body"] for r in self.stub.requests if r["path"] == path and r["body"] is not None]

    def toolbox(self):
        return Toolbox(self.root, trust_env=False)

    def agent(self, entry, **kw):
        provider = make_provider(entry, trust_env=False)
        self.addCleanup(provider.close)
        executor = Executor(Policy(self.root), self.toolbox(), lambda *a: False)
        return provider, Agent(provider, executor, **kw)


class OllamaAdapterTests(StubBase):
    def test_round_trip_native_tool_call(self):
        e = self.entry(protocol="ollama", base_url=f"{self.stub.url}/v1", tool_mode="native", model="m")
        self.stub.queue(OLLAMA_CHAT, ollama_call("read_file", {"path": "a.txt"}), ollama_text("it says hello"))
        provider, agent = self.agent(e, tool_mode="native")
        res = agent.run("read it")
        self.assertEqual((res.status, res.final), ("done", "it says hello"))
        first, second = self.bodies(OLLAMA_CHAT)
        # Native URL is built from the origin only (the /v1 suffix is dropped).
        self.assertEqual([r["path"] for r in self.stub.requests], [OLLAMA_CHAT, OLLAMA_CHAT])
        self.assertIs(first["stream"], False)
        self.assertEqual(first["options"]["num_ctx"], 8192)
        self.assertEqual(first["tools"][0]["type"], "function")
        # The call came back with no id; history replays it with an object for arguments.
        asst = [m for m in second["messages"] if m["role"] == "assistant"][0]
        self.assertEqual(asst["tool_calls"][0]["function"]["arguments"], {"path": "a.txt"})
        tool_msg = [m for m in second["messages"] if m["role"] == "tool"][0]
        self.assertEqual(tool_msg["tool_name"], "read_file")
        self.assertEqual(tool_msg["content"], "hello")
        self.assertNotIn("is_error", tool_msg)

    def test_prompt_tokens_and_http_error(self):
        e = self.entry(protocol="ollama")
        self.stub.queue(OLLAMA_CHAT, ollama_text("x", prompt_tokens=77), (500, {"error": "boom"}))
        provider = make_provider(e, trust_env=False)
        self.addCleanup(provider.close)
        self.assertEqual(provider.chat([{"role": "user", "content": "hi"}], None).prompt_tokens, 77)
        with self.assertRaises(ProviderError):
            provider.chat([{"role": "user", "content": "hi"}], None)

    def test_format_schema_and_temperature_sent_only_when_asked(self):
        e = self.entry(protocol="ollama")
        self.stub.queue(OLLAMA_CHAT, ollama_text("a"), ollama_text("b"))
        provider = make_provider(e, trust_env=False)
        self.addCleanup(provider.close)
        provider.chat([{"role": "user", "content": "hi"}], None)
        provider.chat([{"role": "user", "content": "hi"}], None, temperature=0.0, schema={"type": "object"})
        plain, constrained = self.bodies(OLLAMA_CHAT)
        self.assertNotIn("format", plain)
        self.assertNotIn("temperature", plain["options"])
        self.assertEqual(constrained["format"], {"type": "object"})
        self.assertEqual(constrained["options"]["temperature"], 0.0)


class NumCtxTests(StubBase):
    def test_same_num_ctx_on_every_request(self):
        """Run calls, compaction summaries and calibration all send one num_ctx."""
        e = self.entry(protocol="ollama", tool_mode="text", num_ctx=4096)
        self.stub.get_json["/api/tags"] = ollama_tags()
        self.stub.queue("/api/show", ollama_show(model_max=131072))
        tuning = tune(e, home=self.home, trust_env=False)
        self.assertEqual(tuning.num_ctx, 4096)
        provider, agent = self.agent(
            e, tool_mode="text", context_window=300, compact_at=10, keep_turns=1)
        provider.apply_tuning(tuning)
        for name in ("a.txt", "b.txt", "c.txt"):
            (self.root / name).write_text("some text " * 20)
            self.stub.queue(OLLAMA_CHAT, ollama_text(
                '```json\n{"tool": "read_file", "args": {"path": "%s"}}\n```' % name, prompt_tokens=500))
        self.stub.queue(OLLAMA_CHAT, *[ollama_text("summary or final")] * 6)
        agent.run("read it a few times")
        # Calibration (12 requests, schema included) goes through the same provider.
        self.stub.queue(OLLAMA_CHAT, *[ollama_text("no call")] * 12)
        run_calibration(provider, self.toolbox(), tuning)
        sent = [b["options"]["num_ctx"] for b in self.bodies(OLLAMA_CHAT)]
        self.assertGreater(len(sent), 15)
        self.assertEqual(set(sent), {4096})
        self.assertTrue(any("<transcript>" in json.dumps(b) for b in self.bodies(OLLAMA_CHAT)),
                        "a compaction summary request was part of the run")


class ProbeTests(StubBase):
    def test_ollama_probe_caps_at_model_max_and_never_raises_to_it(self):
        self.stub.get_json["/api/tags"] = ollama_tags()
        # model supports 4096, no registry window: the modest default (8192) is capped to it
        self.stub.queue("/api/show", ollama_show(model_max=4096))
        t = tune(self.entry(protocol="ollama"), home=self.home, trust_env=False)
        self.assertEqual((t.num_ctx, t.window, t.model_max, t.engine), (4096, 4096, 4096, "ollama"))
        self.assertEqual((t.max_tokens, t.input_budget), (1024, 3072))
        # model supports 131072, registry says 32768: use 32768, never the max
        self.stub.queue("/api/show", ollama_show(model_max=131072))
        t = tune(self.entry(protocol="ollama", context_window=32768), home=self.home, trust_env=False)
        self.assertEqual((t.num_ctx, t.window), (32768, 32768))
        # no registry window at all: modest default, not the max
        self.stub.queue("/api/show", ollama_show(model_max=131072))
        t = tune(self.entry(protocol="ollama"), home=self.home, trust_env=False)
        self.assertEqual(t.num_ctx, 8192)
        # the probe asked only the origin's native endpoints
        self.assertTrue(all(r["path"] in ("/api/show", "/api/tags") for r in self.stub.requests))

    def test_ollama_identity_uses_digest_and_quant(self):
        self.stub.get_json["/api/tags"] = ollama_tags(digest="d" * 64)
        self.stub.queue("/api/show", ollama_show(quant="Q5_K_M",
                                                  num_ctx_line="num_ctx 2048\nstop foo"))
        t = tune(self.entry(protocol="ollama", model="m"), home=self.home, trust_env=False)
        self.assertEqual(t.identity, f"{'d' * 64}|Q5_K_M")
        self.assertTrue(any("Modelfile sets num_ctx 2048" in n for n in t.notes))

    def test_llamacpp_props_limits_window_and_clamps_max_tokens(self):
        self.stub.get_json["/props"] = props(4096, "../models/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf")
        t = tune(self.entry(context_window=32768), home=self.home, trust_env=False)
        self.assertEqual((t.engine, t.probed_window, t.window), ("llamacpp", 4096, 4096))
        self.assertEqual((t.max_tokens, t.max_tokens_clamped, t.input_budget), (1024, True, 3072))
        self.assertIn("Q4_K_M.gguf", t.identity)
        self.assertTrue(t.schema_ok)
        self.assertTrue(any("above what the server serves" in n for n in t.notes))

    def test_effective_window_is_min_of_probed_and_registry(self):
        self.stub.get_json["/props"] = props(32768, "x.gguf")
        t = tune(self.entry(context_window=8192), home=self.home, trust_env=False)
        self.assertEqual(t.window, 8192)

    def test_lmstudio_model_info(self):
        self.stub.get_json["/api/v1/models"] = lmstudio_v1(131072, 16384)
        t = tune(self.entry(), home=self.home, trust_env=False)
        self.assertEqual((t.engine, t.window, t.model_max), ("lmstudio", 16384, 131072))
        self.assertIn("Q4_K_M", t.identity)

    def test_lmstudio_v0_fallback(self):
        self.stub.get_json["/api/v0/models/m"] = lmstudio_v0(131072, loaded=16384)
        t = tune(self.entry(), home=self.home, trust_env=False)
        self.assertEqual((t.engine, t.window, t.model_max), ("lmstudio", 16384, 131072))

    def test_lmstudio_without_loaded_length_leaves_window_to_registry(self):
        self.stub.get_json["/api/v0/models/m"] = lmstudio_v0(quant="Q4_0")
        t = tune(self.entry(), home=self.home, trust_env=False)
        self.assertIsNone(t.window)
        t = tune(self.entry(context_window=8192), home=self.home, trust_env=False)
        self.assertEqual(t.window, 8192)

    def test_vllm_model_info(self):
        self.stub.get_json["/v1/models"] = vllm_models(16384)
        t = tune(self.entry(), home=self.home, trust_env=False)
        self.assertEqual((t.engine, t.window, t.schema_ok), ("vllm", 16384, True))

    def test_unanswered_probe_falls_back_to_registry(self):
        t = tune(self.entry(context_window=8192), home=self.home, trust_env=False)
        self.assertEqual((t.engine, t.window, t.schema_ok), ("unknown", 8192, False))

    def test_probe_false_and_hosted_make_no_requests(self):
        tune(self.entry(probe=False), home=self.home, trust_env=False)
        tune(self.entry(hosted=True), home=self.home, trust_env=False)
        tune(self.entry(protocol="anthropic", base_url=self.stub.url), home=self.home, trust_env=False)
        self.assertEqual(self.stub.requests, [])

    def test_hosted_detection(self):
        self.assertTrue(is_hosted(self.entry(base_url="https://api.openai.com/v1")))
        self.assertTrue(is_hosted(self.entry(base_url="https://openrouter.ai/api/v1")))
        self.assertTrue(is_hosted(self.entry(protocol="anthropic", base_url="http://127.0.0.1:1")))
        self.assertFalse(is_hosted(self.entry(base_url="http://127.0.0.1:8080/v1")))
        self.assertFalse(is_hosted(self.entry(base_url="http://evilopenai.com/v1")))

    def test_server_values_are_sanitized(self):
        # deliberately malformed values (not a doc shape): a hostile or odd server
        self.stub.get_json["/props"] = {
            "default_generation_settings": {"n_ctx": "huge"}, "model_path": "a\x1b[31mb.gguf"}
        t = tune(self.entry(context_window=8192), home=self.home, trust_env=False)
        self.assertEqual(t.window, 8192)
        self.assertNotIn("\x1b", t.identity)

    def test_engine_is_stable_when_the_probe_fails(self):
        # /api/show unanswered: still ollama (schema ok, same cache key), and a declared engine is kept
        t = tune(self.entry(protocol="ollama"), home=self.home, trust_env=False)
        self.assertEqual((t.engine, t.schema_ok), ("ollama", True))
        t = tune(self.entry(engine="llamacpp", probe=False), home=self.home, trust_env=False)
        self.assertEqual((t.engine, t.schema_ok), ("llamacpp", True))
        t = tune(self.entry(protocol="ollama", constrain="off"), home=self.home, trust_env=False)
        self.assertFalse(t.schema_ok)

    def test_strange_server_reply_cannot_crash_the_probe(self):
        self.stub.get_json["/api/tags"] = {"models": [{"name": ["x"], "model": {"y": 1}}]}
        self.stub.queue("/api/show", ollama_show())
        t = tune(self.entry(protocol="ollama"), home=self.home, trust_env=False)
        self.assertEqual(t.engine, "ollama")

    def test_clamp_max_tokens(self):
        self.assertEqual(clamp_max_tokens(4096, 4096), (1024, True))
        self.assertEqual(clamp_max_tokens(32768, 4096), (4096, False))
        self.assertEqual(clamp_max_tokens(None, 4096), (4096, False))

    def test_openai_adapter_always_sends_the_reply_room_and_the_clamp_lowers_it(self):
        # A server given no max_tokens may take the rest of its window (Basalt did, 60k tokens of thinking).
        self.stub.queue(OPENAI_PATH, oa_text("a"), oa_text("b"))
        e = self.entry()
        provider = make_provider(e, trust_env=False)
        self.addCleanup(provider.close)
        provider.apply_tuning(build_tuning(e, None))
        provider.chat([{"role": "user", "content": "x"}], None)
        self.assertEqual(self.bodies(OPENAI_PATH)[0]["max_tokens"], e.max_tokens)
        provider.apply_tuning(build_tuning(self.entry(context_window=4096), None))
        provider.chat([{"role": "user", "content": "x"}], None)
        self.assertEqual(self.bodies(OPENAI_PATH)[1]["max_tokens"], 1024)


class PreSendBudgetTests(StubBase):
    def _entry_agent(self, **kw):
        e = self.entry()
        provider, agent = self.agent(e, tool_mode="text", keep_turns=kw.pop("keep_turns", 1), **kw)
        for n in ("make_spreadsheet", "make_document", "make_slides"):
            agent.executor.toolbox.specs.pop(n, None)  # 1.22.0: the budgets below are tuned to the older tool list (a small window drops these tools anyway)
        return agent

    def setUp(self):
        super().setUp()
        for n in "bc":
            (self.root / f"{n}.txt").write_text("word " * 500)  # about 625 tokens

    def read(self, name):
        return text_call("read_file", {"path": name})

    def test_compacts_when_over_budget_then_continues(self):
        agent = self._entry_agent(input_budget=3800, context_window=3800, compact_at=95)  # build 85: +100 for read_file start_line/end_line (about 230 characters); build 81: +150 for the edit_file tool line (354 characters); this test builds a bare Agent with a full toolbox and no session, so the small-window drop of edit_file (wisdom.py, with recall) does not run here; build 60: +200 for the habits and bot-check lines; build 38a: +100 for the GUI-proof line, build 44: +150 for the card and shell text, build 51: +200 for the test-running lines
        self.stub.queue(OPENAI_PATH, self.read("b.txt"), self.read("c.txt"),
                        oa_text("summary of earlier steps"), oa_text("all done"))
        events = []
        agent._emit = lambda k, d: events.append(k)
        res = agent.run("read b then c")
        self.assertEqual((res.status, res.final), ("done", "all done"))
        self.assertIn("compaction", events)
        self.assertEqual(len(self.stub.requests), 4)

    def test_long_reads_in_the_kept_turns_are_shortened_when_compaction_cannot_help(self):  # build 124: this used to stop the run
        agent = self._entry_agent(input_budget=3800, keep_turns=3)  # build 99: +100 for the measure-don't-tune sentence (bare Agent, no window, so it is carried); build 85: +100 for read_file start_line/end_line; build 81: +100 for the edit_file tool line (bare Agent, no session, so no small-window drop; see the test above); build 76: +50 for item 165 and item 172 (the absolute scratch path; temp workspaces are long); build 60: +200 for the habits and bot-check lines; the prompt grew with write_file append, view_page, browse and the GUI-proof line (build 51: +200 for the test-running lines)
        self.stub.queue(OPENAI_PATH, self.read("b.txt"), self.read("c.txt"), oa_text("both read"))
        res = agent.run("read b then c")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(len(self.stub.requests), 3)
        sent = self.stub.requests[-1]["body"]["messages"]
        self.assertIn(speed.RESULT_CUT, json.dumps(sent))
        self.assertLessEqual(agent._estimate(sent, None), 3800)  # nothing was sent that the server would cut

    def test_task_alone_too_big_stops_before_any_request(self):
        agent = self._entry_agent(input_budget=500)
        res = agent.run("x " * 5000)
        self.assertEqual(res.status, "context_overflow")
        self.assertEqual(self.stub.requests, [])

    def test_warns_when_server_counts_more_than_budget(self):
        agent = self._entry_agent(input_budget=5000)
        events = []
        agent._emit = lambda k, d: events.append((k, d))
        self.stub.queue(OPENAI_PATH, {**oa_text("hi"), "usage": {"prompt_tokens": 9000}})
        agent.run("hello")
        self.assertTrue(any(k == "warning" and "truncated" in d["message"] for k, d in events))

    def test_no_budget_means_no_check(self):
        agent = self._entry_agent()
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        self.assertEqual(agent.run("x " * 5000).status, "done")


class ToolModeTests(StubBase):
    def test_explicit_mode_always_wins(self):
        cal = {"mode": "native", "constraint_helps": False}
        self.assertEqual(resolve_tool_mode("text", cal), ("text", "explicit"))
        self.assertEqual(resolve_tool_mode("native", {"mode": "text"}), ("native", "explicit"))

    def test_auto_uses_calibration_else_text(self):
        self.assertEqual(resolve_tool_mode("auto", {"mode": "native"}), ("native", "calibrated"))
        self.assertEqual(resolve_tool_mode("auto", None), ("text", "default"))
        self.assertEqual(resolve_tool_mode("auto", {"mode": "bogus"}), ("text", "default"))

    def test_calibration_picks_native_when_it_is_more_reliable(self):
        e = self.entry(tool_mode="auto")
        provider = make_provider(e, trust_env=False)
        self.addCleanup(provider.close)
        tb = self.toolbox()
        self.stub.queue(OPENAI_PATH, *good_native_replies(), *[oa_text("I will read it") for _ in PROMPTS])
        result = run_calibration(provider, tb, build_tuning(e, None))
        self.assertEqual((result["mode"], result["native_rate"], result["text_rate"]), ("native", 1.0, 0.0))
        self.assertIsNone(result["constrained_rate"])  # unknown engine: no schema
        for body in self.bodies(OPENAI_PATH):
            self.assertEqual(body["temperature"], 0.0)
        # calibration never ran a tool: the file a prompt mentions was never touched
        self.assertFalse((self.root / "summary.txt").exists())

    def test_calibration_picks_text_when_native_fails_and_ties_go_to_text(self):
        e = self.entry(tool_mode="auto")
        provider = make_provider(e, trust_env=False)
        self.addCleanup(provider.close)
        tb = self.toolbox()
        texts = [text_call(name, CALL_ARGS[name]) for _p, name in PROMPTS]
        self.stub.queue(OPENAI_PATH, *[oa_text("nope") for _ in PROMPTS], *texts)
        self.assertEqual(run_calibration(provider, tb, build_tuning(e, None))["mode"], "text")
        self.stub.queue(OPENAI_PATH, *good_native_replies(), *texts)
        self.assertEqual(run_calibration(provider, tb, build_tuning(e, None))["mode"], "text")  # tie

    def test_calibration_measures_constrained_text_where_supported(self):
        self.stub.get_json["/props"] = props(8192)
        e = self.entry(tool_mode="auto")
        t = tune(e, home=self.home, trust_env=False)
        self.assertTrue(t.schema_ok)
        provider = make_provider(e, trust_env=False)
        self.addCleanup(provider.close)
        texts = [text_call(name, CALL_ARGS[name]) for _p, name in PROMPTS]
        self.stub.queue(OPENAI_PATH, *[oa_text("nope") for _ in PROMPTS],
                        *[oa_text("unfenced mess") for _ in PROMPTS], *texts)
        result = run_calibration(provider, self.toolbox(), t)
        self.assertEqual((result["text_rate"], result["constrained_rate"], result["constraint_helps"]),
                         (0.0, 1.0, True))
        # OpenAI-style response_format json_schema, as documented for vLLM
        # (https://docs.vllm.ai/en/latest/features/structured_outputs.html); llama.cpp's README
        # documents response_format with a json_schema type too (exact nesting unverified live).
        constrained = self.bodies(OPENAI_PATH)[-1]["response_format"]
        self.assertEqual(constrained["type"], "json_schema")
        t2 = build_tuning(e, None, calibration=result)  # schema_ok False without a probe
        self.assertFalse(t2.constrain_always)

    def test_cache_invalidated_when_quant_changes(self):
        result = {"mode": "native", "native_rate": 1.0, "text_rate": 0.5, "constrained_rate": None,
                  "constraint_helps": False, "n": 4}
        save_calibration(self.home, "ollama", "m", "digestA|Q4_K_M", result)
        self.assertEqual(load_calibration(self.home, "ollama", "m", "digestA|Q4_K_M")["mode"], "native")
        self.assertIsNone(load_calibration(self.home, "ollama", "m", "digestA|Q8_0"))  # quant changed
        self.assertIsNone(load_calibration(self.home, "ollama", "m", "digestA|Q4_K_M"))  # old record is gone
        self.assertEqual(json.loads((self.home / "calibration.json").read_text())["records"], [])
        # a different model is untouched
        save_calibration(self.home, "ollama", "other", "x|Q4", result)
        self.assertIsNone(load_calibration(self.home, "ollama", "m", "y|Q4"))
        self.assertIsNotNone(load_calibration(self.home, "ollama", "other", "x|Q4"))

    def test_corrupt_cache_is_ignored(self):
        self.home.mkdir()
        (self.home / "calibration.json").write_text("{not json")
        self.assertIsNone(load_calibration(self.home, "e", "m", "i"))
        (self.home / "calibration.json").write_text(json.dumps(
            {"records": [{"engine": "e", "model": "m", "identity": "i", "result": {"mode": "evil"}}]}))
        self.assertIsNone(load_calibration(self.home, "e", "m", "i"))

    def test_tune_reads_cache_only_for_auto(self):
        self.stub.get_json["/props"] = props(8192)
        result = {"mode": "native", "native_rate": 1.0, "text_rate": 0.0, "constrained_rate": 0.0,
                  "constraint_helps": False, "n": 4}
        save_calibration(self.home, "llamacpp", "m", "m.gguf", result, origin=origin_of(f"{self.stub.url}/v1"))
        self.assertEqual(tune(self.entry(tool_mode="auto"), home=self.home, trust_env=False).tool_mode, "native")
        t = tune(self.entry(tool_mode="text"), home=self.home, trust_env=False)
        self.assertEqual((t.tool_mode, t.tool_mode_source), ("text", "explicit"))
        self.assertEqual(tune(self.entry(tool_mode="auto", model="zzz"), home=self.home,
                              trust_env=False).tool_mode, "text")


class SchemaAndParserTests(StubBase):
    def test_schema_union_has_every_tool_plan_and_final(self):
        tb = self.toolbox()
        Tracker("goal", 5).install(tb)
        schema = textmode.call_schema(tb)
        consts = [b["properties"]["tool"]["const"] for b in schema["anyOf"] if "tool" in b["properties"]]
        self.assertEqual(sorted(consts), sorted(tb.specs))
        self.assertIn("plan", consts)
        finals = [b for b in schema["anyOf"] if "final" in b["properties"]]
        self.assertEqual(len(finals), 1)
        self.assertEqual(finals[0]["required"], ["final"])
        json.dumps(schema)  # plain JSON

    def test_unfenced_json_in_prose_is_accepted_only_when_constrained(self):
        tb = self.toolbox()
        text = 'Sure, I will do that: {"tool": "read_file", "args": {"path": "a.txt"}} done'
        self.assertFalse(textmode.parse(text, tb).is_call)
        p = textmode.parse(text, tb, constrained=True)
        self.assertTrue(p.is_call)
        self.assertEqual((p.tool, p.args), ("read_file", {"path": "a.txt"}))
        # JSON without a tool key stays a final answer
        self.assertFalse(textmode.parse('The config is {"a": 1} as shown.', tb).is_call)
        self.assertEqual(textmode.parse('{"final": "all done"}', tb).final, "all done")
        # prose JSON naming an unknown tool is just part of a final answer, not an error
        p = textmode.parse('x {"tool": "rm", "args": {}} y', tb, constrained=True)
        self.assertEqual((p.is_call, p.error), (False, ""))

    def test_constraint_applied_on_retry_only_and_final_object_ends_run(self):
        e = self.entry(tool_mode="text")
        provider, agent = self.agent(e, tool_mode="text")
        provider.schema_ok = True
        self.stub.queue(OPENAI_PATH, oa_text('```json\n{"tool": "read_file", "args": {\n```'),  # malformed
                        text_call("read_file", {"path": "a.txt"}),
                        oa_text('{"final": "the answer"}'))
        res = agent.run("read it")
        self.assertEqual((res.status, res.final), ("done", "the answer"))
        first, second, third = self.bodies(OPENAI_PATH)
        self.assertNotIn("response_format", first)
        self.assertIn("response_format", second)  # the retry after the malformed call
        self.assertNotIn("response_format", third)  # back to normal after a good call

    def test_constraint_never_sent_when_engine_cannot(self):
        e = self.entry(tool_mode="text")
        provider, agent = self.agent(e, tool_mode="text", constrain_always=True)
        self.assertFalse(provider.schema_ok)
        self.stub.queue(OPENAI_PATH, oa_text("done"))
        agent.run("hi")
        self.assertNotIn("response_format", self.bodies(OPENAI_PATH)[0])

    def test_ollama_constraint_uses_format(self):
        e = self.entry(protocol="ollama", tool_mode="text")
        provider, agent = self.agent(e, tool_mode="text", constrain_always=True)
        self.stub.queue(OLLAMA_CHAT, ollama_text('{"final": "ok"}'))
        res = agent.run("hi")
        self.assertEqual(res.final, "ok")
        self.assertIn("anyOf", self.bodies(OLLAMA_CHAT)[0]["format"])


class RegistryTests(unittest.TestCase):
    def write(self, body):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = Path(d.name) / "models.toml"
        p.write_text(body, encoding="utf-8")
        return p

    def test_example_file_parses_with_advanced_keys(self):
        text = (REPO / "models.example.toml").read_text(encoding="utf-8")
        reg = load_registry(self.write(text))
        self.assertIn("ollama", {e.protocol for e in reg.values()})
        self.assertIn("auto", {e.tool_mode for e in reg.values()})

    def test_defaults_and_validation(self):
        e = load_registry(self.write('[models.a]\nbase_url = "http://x"\n'))["a"]
        self.assertEqual((e.num_ctx, e.probe, e.hosted, e.engine, e.constrain), (None, True, False, "auto", "auto"))
        e = load_registry(self.write(
            '[models.a]\nbase_url = "http://x"\nprotocol = "ollama"\ntool_mode = "auto"\nnum_ctx = 4096\n'
            'probe = false\nengine = "llamacpp"\nconstrain = "off"\n'))["a"]
        self.assertEqual((e.protocol, e.num_ctx, e.probe, e.engine, e.constrain), ("ollama", 4096, False, "llamacpp", "off"))
        for bad in ('probe = "no"', 'engine = "magic"', 'constrain = "maybe"', 'num_ctx = 5', 'hosted = 1'):
            with self.assertRaises(RegistryError, msg=bad):
                load_registry(self.write(f'[models.a]\nbase_url = "http://x"\n{bad}\n'))


class CliTuningTests(StubBase):
    def setUp(self):
        super().setUp()
        self.models = self.dir / "models.toml"

    def write_models(self, body):
        self.models.write_text(body, encoding="utf-8")

    def run_cli(self, *argv, ask_ok=None, stdin_tty=False):
        out, err = io.StringIO(), io.StringIO()
        kw = {"ask_ok": ask_ok} if ask_ok else {}
        saved = sys.stdin
        sys.stdin = io.StringIO("y\n")  # never a TTY
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["--models", str(self.models), "--workspace", str(self.root), *argv],
                                confirm=lambda t, a, r: False, trust_env=False, **kw)
        finally:
            sys.stdin = saved
        return code, out.getvalue(), err.getvalue()

    def test_no_probes_on_version_or_list_models(self):
        self.write_models(f'[models.m]\nbase_url = "{self.stub.url}/v1"\n')
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["--version"])
        self.run_cli("--list-models")
        self.run_cli("--model", "nope", "x")  # unknown model: still nothing sent
        self.assertEqual(self.stub.requests, [])

    def test_no_probes_for_hosted_entry_and_no_tuning_for_it(self):
        self.write_models(f'[models.m]\nbase_url = "{self.stub.url}/v1"\nhosted = true\ncontext_window = 8192\n')
        self.stub.queue(OPENAI_PATH, oa_text("hi"))
        code, out, err = self.run_cli("--model", "m", "hello")
        self.assertEqual(code, 0)
        self.assertEqual([r["path"] for r in self.stub.requests], [OPENAI_PATH])  # no probe GETs
        self.assertIn("Tuned for your model: 8k context, text tool mode", err)

    def test_tuning_line_and_details(self):
        self.write_models(f'[models.m]\nbase_url = "{self.stub.url}/v1"\ncontext_window = 32768\n')
        self.stub.get_json["/props"] = props(32768)
        self.stub.queue(OPENAI_PATH, oa_text("hi"), oa_text("hi"))
        code, _, err = self.run_cli("--model", "m", "hello")
        self.assertIn("Tuned for your model: 32k context, text tool mode", err)
        self.assertNotIn("[tuning]", err)  # details only under --show-tuning
        code, _, err = self.run_cli("--model", "m", "--show-tuning", "hello")
        self.assertIn("[tuning] engine: llama.cpp", err)
        self.assertIn("[tuning] input budget: 28,672 tokens", err)

    def test_ollama_end_to_end_small_model(self):
        self.write_models(f'[models.o]\nprotocol = "ollama"\nbase_url = "{self.stub.url}/v1"\nmodel = "m"\n')
        self.stub.get_json["/api/tags"] = ollama_tags()
        self.stub.queue("/api/show", ollama_show(model_max=4096))
        self.stub.queue(OLLAMA_CHAT, ollama_text("fine"))
        code, out, err = self.run_cli("--model", "o", "hello")
        self.assertEqual((code, out.strip()), (0, "fine"))
        self.assertIn("Tuned for your model: 4k context, text tool mode", err)
        body = self.bodies(OLLAMA_CHAT)[0]
        self.assertEqual((body["options"]["num_ctx"], body["options"]["num_predict"]), (4096, 1024))

    def test_calibrate_with_ok_then_auto_uses_the_result(self):
        self.write_models(f'[models.m]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "auto"\nprobe = false\n')
        asked = []
        self.stub.queue(OPENAI_PATH, *good_native_replies(), *[oa_text("meh") for _ in PROMPTS],
                        oa_text("fin"))
        code, out, err = self.run_cli("--model", "m", "--calibrate", "hello",
                                      ask_ok=lambda q: asked.append(q) or True)
        self.assertEqual(code, 0)
        self.assertEqual(len(asked), 1)
        self.assertIn("native tool mode", err)
        self.assertTrue((self.home / "calibration.json").is_file())
        # next run: no --calibrate, cached result picks native
        self.stub.requests.clear()
        self.stub.queue(OPENAI_PATH, oa_text("fin2"))
        code, out, err = self.run_cli("--model", "m", "hello")
        self.assertIn("native tool mode", err)
        self.assertIn("tools", self.bodies(OPENAI_PATH)[0])

    def test_auto_without_calibration_is_text(self):
        self.write_models(f'[models.m]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "auto"\n')
        self.stub.queue(OPENAI_PATH, oa_text("fin"))
        _, _, err = self.run_cli("--model", "m", "hello")
        self.assertIn("text tool mode", err)
        self.assertNotIn("tools", self.bodies(OPENAI_PATH)[0])

    def test_calibrate_and_needle_denied_without_ok(self):
        self.write_models(f'[models.m]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "auto"\ncontext_window = 8192\n')
        self.stub.queue(OPENAI_PATH, oa_text("fin"))
        code, _, err = self.run_cli("--model", "m", "--calibrate", "--probe-recall", "hello")  # no TTY: real prompt
        self.assertEqual(code, 0)
        self.assertEqual(len(self.bodies(OPENAI_PATH)), 1)  # only the run itself
        self.assertIn("calibration skipped", err)
        self.assertIn("recall probe skipped", err)
        self.assertFalse((self.home / "calibration.json").exists())

    def test_calibrate_without_task_and_hosted_refusal(self):
        self.write_models(f'[models.m]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "auto"\nhosted = true\n')
        code, _, err = self.run_cli("--model", "m", "--calibrate", ask_ok=lambda q: True)
        self.assertEqual(code, 0)
        self.assertIn("skipped for a hosted API", err)
        self.assertEqual(self.stub.requests, [])

    def test_needle_probe_with_ok_shrinks_window_on_failed_recall(self):
        self.write_models(f'[models.m]\nbase_url = "{self.stub.url}/v1"\ncontext_window = 12650\n')
        self.stub.queue(OPENAI_PATH, oa_text("no idea"), oa_text("no idea"), oa_text("fin"))
        code, _, err = self.run_cli("--model", "m", "--probe-recall", "hello", ask_ok=lambda q: True)
        self.assertEqual(code, 0, err)
        self.assertIn("Tuned for your model: 4k context", err)  # build 86: +50 for the web_search description (about 40 tokens longer, no search cap), window 12600 to 12650; build 61: save_lesson joined the fixed prompt (about 130 tokens), so the window was raised from 11900 to 12600 and the shrunk size is now 4k instead of 3k

    def test_needle_probe_unit(self):
        e = self.entry()
        provider = make_provider(e, trust_env=False)
        self.addCleanup(provider.close)
        self.stub.queue(OPENAI_PATH, oa_text("violet-otter-4172"), oa_text("violet-otter-4172"))
        r = needle_probe(provider, 2000)
        self.assertEqual(r["ok_fraction"], 0.9)
        t = with_recall(build_tuning(self.entry(context_window=8192), None), r, self.entry(context_window=8192))
        self.assertEqual(t.window, 8192)
        self.assertEqual(self.bodies(OPENAI_PATH)[1]["messages"][1]["content"].count("violet-otter-4172"), 1)

    def test_tuning_details_lists_everything(self):
        t = build_tuning(self.entry(context_window=4096), None)
        text = "\n".join(tuning_details(t))
        self.assertIn("reply room (max_tokens): 1,024 (lowered to fit the window)", text)
        self.assertNotIn("None", text)
        self.assertIn("tool mode: text (set on the model)", text)
        self.assertEqual(tuning_line(t), "Tuned for your model: 4k context, text tool mode")


if __name__ == "__main__":
    unittest.main()
