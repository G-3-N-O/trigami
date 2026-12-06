"""Build 40: working well with llama.cpp-style engines and strict model templates.

The failures behind these tests were seen in the engine comparison of 2026-11-03 (llama.cpp b12069 with
Devstral-Small-2-24B and Qwen3.5-9B). The real chat templates of those models are rendered with jinja2
(tests/chat_templates.py), so no model, GPU or network is needed. Tests that need jinja2 skip without it."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from trigami.agent import _SCHEMA_REFUSED
from trigami.providers import make_provider, roles
from trigami.providers.base import ProviderError, error_text, gist, http_error, is_role_order_error, transport_message
from trigami.registry import ModelEntry

from . import chat_templates as ct
from .stub_server import OPENAI_PATH, StubServer, oa_calls, oa_text
from .test_agent import Base
from .ui_harness import GuiCase, SseReader, wait_for

# The exact body llama.cpp b12069 sent for Devstral (from the engine log), long enough that a 300-character cut hides the cause.
JINJA_BODY = json.dumps({"error": {"code": 500, "message": (
    "\n------------\nWhile executing CallExpression at line 189, column 32 in source:\n"
    "...== 0) %}↵            {{- raise_exception('After the optional system message, con...\n"
    "                                           ^\nError: Jinja Exception: After the optional system message, "
    "conversation roles must alternate user and assistant roles except for tool calls and results."), "type": "server_error"}})


class ErrorTextTests(unittest.TestCase):
    def test_the_recorded_template_error_keeps_its_cause(self):
        err = str(http_error("mx-llama-devstral", 500, JINJA_BODY, ""))
        self.assertIn("HTTP 500", err)
        self.assertIn("roles must alternate", err)
        self.assertIn("chat template", err)  # the hint
        self.assertLess(len(err), 700)
        self.assertTrue(is_role_order_error(err))

    def test_json_messages_are_unwrapped(self):
        self.assertEqual(error_text('{"error": {"message": "no VRAM left"}}'), "no VRAM left")
        self.assertEqual(error_text('{"error": "model not found"}'), "model not found")
        self.assertEqual(error_text('{"detail": "bad"}'), "bad")
        self.assertEqual(error_text("plain words"), "plain words")
        self.assertEqual(error_text(""), "")

    def test_gist_keeps_both_ends_and_a_key_is_never_shown(self):
        long = "start " + "x" * 2000 + " the cause at the end"
        g = gist(long)
        self.assertTrue(g.startswith("start"))
        self.assertTrue(g.endswith("the cause at the end"))
        self.assertLess(len(g), 460)
        self.assertNotIn("sk-secret-1234", str(http_error("m", 500, '{"error": "bad sk-secret-1234"}', "sk-secret-1234")))

    def test_an_authentication_failure_still_hides_the_body(self):
        self.assertNotIn("secret", str(http_error("m", 401, "secret detail", "")))

    def test_timeouts_say_how_long_and_what_to_try(self):
        msg = transport_message("mx-llama", httpx.ReadTimeout("x"), 600)
        self.assertIn("no reply within 600 s", msg)
        self.assertIn("smaller context", msg)
        self.assertIn("could not connect", transport_message("m", httpx.ConnectError("x")))
        self.assertIn("did not accept the connection within 5 s", transport_message("m", httpx.ConnectTimeout("x"), 5))
        self.assertIn("dropped", transport_message("m", httpx.RemoteProtocolError("x")))


class SchemaRefusalTests(unittest.TestCase):
    def test_a_template_error_is_not_a_schema_refusal(self):
        self.assertFalse(_SCHEMA_REFUSED.search(str(http_error("m", 500, JINJA_BODY, ""))))

    def test_other_server_trouble_is_not_a_schema_refusal(self):
        for body in ('{"error": {"message": "no VRAM is left for the expert cache"}}',
                     '{"error": "out of memory"}', '{"error": "slot unavailable"}'):
            self.assertFalse(_SCHEMA_REFUSED.search(str(http_error("m", 500, body, ""))), body)

    def test_real_refusals_still_count(self):
        for status, body in ((400, '{"error": {"message": "JSON schema conversion failed: unsupported"}}'),
                             (400, '{"error": "invalid response_format"}'),
                             (422, '{"detail": "format must be a string"}'),
                             (500, '{"error": {"message": "failed to build grammar from schema"}}'),
                             (501, '{"error": "not implemented"}'), (415, ""), (400, ""), (422, "")):
            self.assertTrue(_SCHEMA_REFUSED.search(str(http_error("m", status, body, ""))), (status, body))


class RolesTests(unittest.TestCase):
    def test_two_user_messages_become_one(self):
        out = roles.merge_adjacent([{"role": "system", "content": "s"}, {"role": "user", "content": "a"},
                                    {"role": "user", "content": "b"}])
        self.assertEqual([m["role"] for m in out], ["system", "user"])
        self.assertEqual(out[1]["content"], "a\n\nb")

    def test_tool_calls_and_pictures_are_left_alone(self):
        msgs = [{"role": "user", "content": "a"}, {"role": "user", "content": [{"type": "text", "text": "pic"}]},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]},
                {"role": "assistant", "content": "x"}]
        self.assertEqual(roles.merge_adjacent(msgs), msgs)

    def test_a_user_message_after_tool_results_goes_into_the_last_result(self):
        msgs = [{"role": "user", "content": "task"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]},
                {"role": "tool", "tool_call_id": "1", "content": "result"},
                {"role": "user", "content": "nudge"}]
        out = roles.fold_user_into_tool(msgs)
        self.assertEqual([m["role"] for m in out], ["user", "assistant", "tool"])
        self.assertEqual(out[-1]["content"], "result\n\nnudge")
        self.assertEqual(msgs[-1]["content"], "nudge")  # the history itself is not changed


@unittest.skipUnless(ct.available(), "needs jinja2")
class RealTemplateTests(Base):
    """The agent talks to a stub that refuses a request the way llama.cpp does when the model's real template would."""

    def setUp(self):
        super().setUp()
        self.devstral = ct.load("devstral-small-2.jinja")
        self.stub.render_check = lambda body: ct.refusal(self.devstral, body)
        self.addCleanup(setattr, self.stub, "render_check", None)

    def _all_requests_alternate(self):
        for r in self.stub.requests:
            self.assertEqual(ct.roles_ok(r["body"]["messages"]), "", json.dumps(r["body"]["messages"])[-600:])

    def test_the_templates_in_the_fixtures_load_and_the_checker_catches_the_old_bug(self):
        bad = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "a"},
                            {"role": "user", "content": "b"}]}
        self.assertIn("roles must alternate", ct.refusal(self.devstral, bad))
        self.assertIn("breaks the alternation", ct.roles_ok(bad["messages"]))
        ok = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "a"}]}
        self.assertEqual(ct.refusal(self.devstral, ok), "")
        qwen = ct.load("qwen3.5-9b.jinja")
        self.assertEqual(ct.refusal(qwen, ok), "")

    def test_text_mode_a_nudge_after_a_final_answer_keeps_the_roles_alternating(self):
        write = '```json\n{"tool": "write_file", "args": {"path": "tool.py", "content": "print(1)"}}\n```'
        run = '```json\n{"tool": "shell", "args": {"command": "echo ran"}}\n```'
        self.stub.queue(OPENAI_PATH, oa_text(write), oa_text("Done, I wrote tool.py."), oa_text(run), oa_text("It printed ran."))
        self.confirm_answer = True
        res = self.make_agent(tool_mode="text").run("write tool.py")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(res.final, "It printed ran.")
        self.assertEqual(len(self.stub.requests), 4)  # no request was refused
        self._all_requests_alternate()
        # the "done" the harness sent back is in the history as the assistant's turn
        sent = self.stub.requests[2]["body"]["messages"]
        self.assertEqual(sent[-2], {"role": "assistant", "content": "Done, I wrote tool.py."})

    def test_a_silent_end_in_text_mode_also_keeps_the_roles_alternating(self):
        self.stub.queue(OPENAI_PATH, oa_text(""), oa_text("Done: nothing to change."))
        res = self.make_agent(tool_mode="text").run("check a.txt")
        self.assertEqual(res.status, "done", res.final)
        self._all_requests_alternate()

    def test_native_mode_survives_a_strict_template(self):
        # After tool results the harness may add a user message (anchor, nudge). The Devstral template refuses
        # that; the provider learns it from the first refusal, resends in the strict order and keeps doing so.
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("c1", "write_file", {"path": "tool.py", "content": "print(1)"})),
            oa_text("Done, I wrote tool.py."),
            oa_calls(("c2", "shell", {"command": "echo ran"})),
            oa_text("It printed ran."),
        )
        self.confirm_answer = True
        agent = self.make_agent(tool_mode="native")
        res = agent.run("write tool.py")
        self.assertEqual(res.status, "done", res.final)
        self.assertEqual(res.final, "It printed ran.")
        accepted = [r for r in self.stub.requests if not ct.refusal(self.devstral, r["body"])]
        self.assertEqual(len(accepted), 4)
        self.assertEqual(len(self.stub.requests), 4 + (1 if agent.provider.strict_roles else 0))
        for r in accepted:
            self.assertEqual(ct.roles_ok(r["body"]["messages"]), "")

    def test_the_provider_resends_once_and_remembers(self):
        entry = ModelEntry("stub", f"{self.stub.url}/v1", model="m")
        p = make_provider(entry, trust_env=False)
        self.addCleanup(p.close)
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"},
                {"role": "assistant", "content": None,
                 "tool_calls": [{"id": "1", "type": "function", "function": {"name": "t", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "result"},
                {"role": "user", "content": "nudge"}]
        self.stub.queue(OPENAI_PATH, oa_text("ok"), oa_text("ok again"))
        self.assertEqual(p.chat(msgs, None).text, "ok")
        self.assertEqual(len(self.stub.requests), 2)  # refused once, then accepted in the strict order
        self.assertTrue(p.strict_roles)
        self.assertEqual(p.chat(msgs, None).text, "ok again")
        self.assertEqual(len(self.stub.requests), 3)  # the second call needed no retry

    def test_a_template_error_does_not_switch_constrained_output_off(self):
        # The old rule treated any 500 as "the server refused the schema". A template error must be reported as it is.
        self.stub.render_check = lambda body: "Error: Jinja Exception: something else is wrong with this template"
        entry = ModelEntry("stub", f"{self.stub.url}/v1", model="m", constrain="always")
        p = make_provider(entry, trust_env=False)
        self.addCleanup(p.close)
        with self.assertRaises(ProviderError) as cm:
            p.chat([{"role": "user", "content": "hi"}], None, schema={"type": "object"})
        self.assertIn("something else is wrong", str(cm.exception))
        self.assertFalse(_SCHEMA_REFUSED.search(str(cm.exception)))


class TimeoutTests(unittest.TestCase):
    def test_a_silent_server_is_asked_once_and_the_error_says_what_happened(self):
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        stub.first_byte_delay = 1.5
        stub.queue(OPENAI_PATH, oa_text("late"), oa_text("later"))
        entry = ModelEntry("slow", f"{stub.url}/v1", model="m", timeout=0.4)
        p = make_provider(entry, trust_env=False)
        self.addCleanup(p.close)
        with self.assertRaises(ProviderError) as cm:
            p.chat([{"role": "user", "content": "hi"}], None, on_delta=lambda t: None)
        self.assertIn("no reply within 0.4 s", str(cm.exception))
        self.assertEqual(len([r for r in stub.requests if r["path"] == OPENAI_PATH]), 1)  # not asked again without streaming

    def test_an_error_inside_a_stream_keeps_the_servers_words(self):
        from .stub_server import Sse
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        stub.queue(OPENAI_PATH, Sse([("", {"choices": [{"index": 0, "delta": {"content": "par"}, "finish_reason": None}]}),
                                      ("", {"error": {"message": "CUDA out of memory"}})]))
        p = make_provider(ModelEntry("s", f"{stub.url}/v1", model="m"), trust_env=False)
        self.addCleanup(p.close)
        with self.assertRaises(ProviderError) as cm:
            p.chat([{"role": "user", "content": "hi"}], None, on_delta=lambda t: None)
        self.assertIn("CUDA out of memory", str(cm.exception))

    def test_a_long_template_error_still_triggers_the_strict_retry(self):
        filler = "x " * 400
        body = json.dumps({"error": {"message": "start " + filler + " roles must alternate " + filler + " end"}})
        self.assertTrue(is_role_order_error(str(http_error("m", 500, body, ""))))


class EngineProbeTests(unittest.TestCase):
    def test_llamacpp_props_with_a_strict_template_turn_strict_roles_on(self):
        from trigami import tuning
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        template = Path(__file__).parent.joinpath("fixtures", "templates", "devstral-small-2.jinja").read_text(encoding="utf-8")
        stub.get_json["/props"] = {"default_generation_settings": {"n_ctx": 12288, "params": {}}, "total_slots": 4,
                                   "model_path": "C:/models/Devstral-Small-2-24B-Q4_K_M.gguf", "chat_template": template}
        entry = ModelEntry("d", f"{stub.url}/v1", model="devstral", engine="llamacpp", context_window=12288)
        probe = tuning.probe_server(entry, trust_env=False)
        self.assertEqual((probe.engine, probe.window, probe.quant, probe.strict_roles), ("llamacpp", 12288, "Q4_K_M", True))
        t = tuning.build_tuning(entry, probe)
        self.assertTrue(t.strict_roles)
        provider = make_provider(entry, trust_env=False)
        self.addCleanup(provider.close)
        provider.apply_tuning(t)
        self.assertTrue(provider.strict_roles)

    def test_a_template_that_allows_any_order_leaves_it_off(self):
        from trigami import tuning
        stub = StubServer().start()
        self.addCleanup(stub.stop)
        template = Path(__file__).parent.joinpath("fixtures", "templates", "qwen3.5-9b.jinja").read_text(encoding="utf-8")
        stub.get_json["/props"] = {"default_generation_settings": {"n_ctx": 32768}, "chat_template": template,
                                   "model_path": "Qwen3.5-9B-Q4_K_M.gguf"}
        entry = ModelEntry("q", f"{stub.url}/v1", model="qwen", engine="llamacpp")
        self.assertFalse(tuning.probe_server(entry, trust_env=False).strict_roles)


class ContextByMemoryTests(unittest.TestCase):
    """Devstral-Small-2-24B Q4_K_M on one 16 GB card (RTX 5060 Ti, 16311 MiB), numbers from the GGUF header and the
    measured runs: 24K spilled into RAM (5.6 tokens per second), 12K stayed in video memory (27.5)."""
    MODEL = {"id": "devstral-small-2-24b", "name": "Devstral Small 2 24B", "context_max": 393216, "moe": False,
             "active_fraction": 1.0, "engines": ["llamacpp"], "source": {"name": "x"}, "license": "x"}
    QUANT = {"id": "Q4_K_M", "label": "Q4_K_M", "rule": "standard", "file_bytes": 14334446752,
             "kv_bytes_per_token": 163840}  # 40 layers x 8 KV heads x 128 x 2 (K and V) x 2 bytes (f16)

    def scan(self, mib=16311):
        return {"os": {"system": "windows"}, "ram": {"total": 64 << 30, "free": 32 << 30}, "disks": [],
                "gpus": [{"index": 0, "name": "NVIDIA GeForce RTX 5060 Ti", "vram_total": mib * 1024 * 1024, "unified": False}]}

    def test_twelve_k_fits_a_16_gb_card_and_twenty_four_k_does_not(self):
        from trigami.setup import fit
        self.assertEqual(fit.evaluate(self.MODEL, self.QUANT, self.scan(), 12288, kv_quant="q8_0", _suggest=False)["fit"], "gpu")
        spill = fit.evaluate(self.MODEL, self.QUANT, self.scan(), 24576, kv_quant="q8_0")
        self.assertEqual(spill["fit"], "offload")
        self.assertEqual(spill["suggest_ctx"], 12288)
        self.assertTrue(any("12K" in w for w in spill["warnings"]))

    def test_best_context_steps_down_with_the_card(self):
        from trigami.setup import fit
        self.assertEqual(fit.best_context(self.MODEL, self.QUANT, self.scan(), kv_quant="q8_0"), 12288)
        self.assertEqual(fit.best_context(self.MODEL, self.QUANT, self.scan(24576), kv_quant="q8_0"), 32768)
        self.assertIsNone(fit.best_context(self.MODEL, self.QUANT, self.scan(8192), kv_quant="q8_0"))  # does not fit at all

    def test_the_download_plan_and_the_registered_entry_use_that_context(self):
        from trigami.setup import register, rig
        cat = {"engines": [{"id": "llamacpp", "name": "llama.cpp", "registry": {"protocol": "openai", "base_url": "http://127.0.0.1:8080/v1", "engine": "llamacpp"}}],
               "models": [dict(self.MODEL, quants=[dict(self.QUANT, download={})])]}
        pick = {"source": "catalog", "model": "devstral-small-2-24b", "quant": "Q4_K_M", "engine": "llamacpp"}
        plan = rig.download_plan(cat, self.scan(), pick)
        cmd = plan["commands"][0]
        self.assertIn("-c 12288", cmd)
        for flag in ("--jinja", "-ngl 99", "--cache-type-k q8_0", "--cache-type-v q8_0", "-fa on"):
            self.assertIn(flag, cmd)
        _name, entry = register.build_entry(pick, cat, scan=self.scan())
        self.assertEqual(entry["context_window"], 12288)
        _name, entry = register.build_entry(dict(pick, ctx=16384), cat, scan=self.scan())
        self.assertEqual(entry["context_window"], 16384)  # what the user asked for wins
        _name, entry = register.build_entry(pick, cat)  # no scan: the old default
        self.assertEqual(entry["context_window"], 32768)


class ExtensionsAndExportTests(unittest.TestCase):
    def test_the_extensions_page_says_whether_this_pc_can_confine_extension_code(self):
        from unittest import mock

        from trigami import sandbox
        from trigami.ui import extensions_api
        with mock.patch.object(sandbox, "availability", lambda: sandbox.Availability(True, "windows", "")):
            c = extensions_api.confinement_status()
        self.assertTrue(c["ok"])
        self.assertIn("can confine", c["text"])
        with mock.patch.object(sandbox, "availability", lambda: sandbox.Availability(False, "macos", "not available on macOS yet")):
            c = extensions_api.confinement_status()
        self.assertFalse(c["ok"])
        self.assertIn("cannot confine", c["text"])
        self.assertIn("not locks", c["text"])

    @unittest.skipUnless((Path(__file__).resolve().parent.parent / "docs" / "release").exists(), "docs/release is not in the public export")
    def test_the_public_export_leaves_out_the_licensing_back_end(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "make_public_export", Path(__file__).parent.parent / "docs" / "release" / "make_public_export.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for path in ("supabase/functions/activate/index.ts", "supabase/sync_plans.py", "tools/licensing/issue.py",
                     "docs/LICENSING.md", "docs/LICENSING_SETUP.md"):
            self.assertTrue(mod.excluded(path, False), path)
        for path in ("trigami/licensing/keys.py", "trigami/licensing/plans.json", "README.md", "docs/guide/troubleshooting.md"):
            self.assertFalse(mod.excluded(path, False), path)  # the app imports trigami/licensing, so it ships


class MkdirRuleTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "proj"
        (self.root / "sub").mkdir(parents=True)
        (self.root / "file.txt").write_text("x", encoding="utf-8")

    def ok(self, cmd):
        from trigami.projectrule import is_project_command
        return is_project_command(cmd, self.root)

    def test_mkdir_of_a_new_folder_inside_the_project_runs_without_a_card(self):
        for cmd in ("mkdir calc_app2", "md calc_app2", "mkdir -p calc_app2/tests", "mkdir sub/more", "mkdir -Force calc_app2",
                    'mkdir "calc_app2"', "cd sub; mkdir inner", "mkdir calc_app2 && python --version"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.ok(cmd))

    def test_everything_else_about_mkdir_still_asks(self):
        for cmd in ("mkdir ..", "mkdir ../outside", "mkdir C:/elsewhere", "mkdir /abs", "mkdir ~/x", "mkdir a b", "mkdir",
                    "mkdir *", "mkdir .git", "mkdir .vscode/tasks", "mkdir file.txt", "mkdir -x foo", "mkdir calc_app2 | more",
                    "mkdir calc_app2 > out.txt", "mkdir $env:TEMP", "mkdir %TEMP%", "mkdir ."):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.ok(cmd))


class SecondWarningTests(GuiCase):
    """The Extensions page shows the second warning of a code extension (no OS sandbox / no network block on this PC)
    and its confirm button posts the acknowledgement that the store keeps per version."""

    def setUp(self):
        from unittest import mock

        from trigami import sandbox
        super().setUp()
        from .test_extension_process import write
        write(self.home, "demo")
        p = mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(False, "test", "no sandbox here"))
        p.start()
        self.addCleanup(p.stop)

    def row(self):
        return {r["name"]: r for r in self.c.get("/api/extensions")[2]["extensions"]}["demo"]

    def test_the_card_shows_the_warning_and_confirm_clears_it_for_this_version_only(self):
        row = self.row()
        self.assertEqual(row["second_warning"]["kind"], "unconfined")
        self.assertIn("no operating-system sandbox", row["second_warning"]["text"])
        s, _h, _b = self.c.post("/api/extensions/demo/acknowledge", {"kind": "unconfined", "digest": row["digest"]})
        self.assertEqual(s, 400)  # needs confirmed
        s, _h, _b = self.c.post("/api/extensions/demo/acknowledge", {"kind": "unconfined", "confirmed": True, "digest": "0" * 64})
        self.assertEqual(s, 409)  # not the version that was shown
        s, _h, _b = self.c.post("/api/extensions/demo/acknowledge", {"kind": "network_open", "confirmed": True, "digest": row["digest"]})
        self.assertEqual(s, 409)  # not the warning this extension needs
        s, _h, body = self.c.post("/api/extensions/demo/acknowledge", {"kind": "unconfined", "confirmed": True, "digest": row["digest"]})
        self.assertEqual(s, 200)
        self.assertIsNone({r["name"]: r for r in body["extensions"]}["demo"]["second_warning"])
        (self.home / "extensions" / "demo" / "main.py").write_text("# changed\n", encoding="utf-8")
        self.assertEqual(self.row()["second_warning"]["kind"], "unconfined")  # changed code asks again

    def test_builtin_and_theme_only_extensions_have_no_second_warning(self):
        rows = {r["name"]: r for r in self.c.get("/api/extensions")[2]["extensions"]}
        self.assertIsNone(rows["word-count"]["second_warning"])
        self.assertIsNone(rows["aurora"]["second_warning"])


class SecondCopyTests(unittest.TestCase):
    def test_a_second_copy_that_cannot_listen_says_the_first_is_already_running(self):
        import io
        import os
        from unittest import mock

        from trigami.ui import launch
        live = {"pid": os.getppid() or 1, "port": 1, "focus_nonce": "n"}
        out = io.StringIO()
        with mock.patch.object(launch, "read_lock", lambda home: live), \
                mock.patch.object(launch, "try_focus", lambda lock: False), \
                mock.patch.object(launch, "pid_alive", lambda pid: True), \
                mock.patch.object(launch, "start_instance", side_effect=launch.LaunchError("cannot listen on 0.0.0.0:8780: in use")):
            rc = launch.main(["--host", "0.0.0.0", "--port", "8780"], out=out)
        self.assertEqual(rc, 0)
        self.assertIn("already running", out.getvalue())
        with mock.patch.object(launch, "read_lock", lambda home: None), \
                mock.patch.object(launch, "start_instance", side_effect=launch.LaunchError("cannot listen on 0.0.0.0:8780: in use")):
            self.assertEqual(launch.main(["--port", "8780"], out=io.StringIO()), 2)  # no live first copy: still an error


class ResumeModelTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.reader = SseReader(self.inst)
        self.addCleanup(self.reader.close)
        wait_for(lambda: self.reader.events("hello"))

    def test_a_resume_and_the_saved_chat_use_the_model_the_run_used(self):
        # Build 87: the loopback stub counts as a model that costs nothing, which never ends a run at its step limit; this test needs that end.
        p = mock.patch("trigami.growth.is_unmetered", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        # The window has "stub" selected, the run asks for "other". Before build 40 the resumed run (and the chat
        # record) went to "stub": in the engine comparison a llama.cpp run resumed on Basalt.
        self.stub.queue(
            OPENAI_PATH,
            oa_calls(("p1", "plan", {"action": "set", "steps": "read a\nreport"})),
            oa_calls(("r1", "read_file", {"path": "a.txt"})),
            oa_calls(("r2", "read_file", {"path": "a.txt"})),
            oa_calls(("p2", "plan", {"action": "done", "step": 1})),
            oa_calls(("r3", "read_file", {"path": "a.txt"})),
            oa_calls(("p3", "plan", {"action": "done", "step": 2})),
            oa_text("Report: a.txt says hello."),
        )
        s, _h, body = self.c.post("/api/run", {"task": "read a.txt and report", "max_steps": 2, "model": "other"})
        self.assertEqual(s, 200, body)
        wait_for(lambda: any(e["data"]["status"] == "done" for e in self.reader.events("run_end")), timeout=40)
        ends = [e["data"] for e in self.reader.events("run_end")]
        self.assertGreater(len(ends), 1)  # it did resume
        self.assertEqual({d["model"] for d in ends}, {"other"})
        sent = {r["body"]["model"] for r in self.stub.requests if r["path"] == OPENAI_PATH}
        self.assertEqual(sent, {"other-model"})


if __name__ == "__main__":
    unittest.main()
