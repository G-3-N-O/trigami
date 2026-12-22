"""Using a model on another computer: registry key, pinned provider, token handling, status,
connection test, `trigami pair` and discovery. Local only (stub engine + listener on 127.0.0.1)."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.providers import ProviderError, make_provider
from trigami.registry import RegistryError, load_registry
from trigami.share import certs, client
from trigami.share.cli import pair_main
from trigami.share.discovery import DiscoveryUnavailable, advertise, find_hosts
from trigami.share.pairing import client_pair

from .share_harness import CHAT, FakeSecrets, Rig
from .stub_server import Sse


class Env(unittest.TestCase):
    """A host rig plus a separate client home, a fake secret store and a registry file."""

    def setUp(self):
        self.ctmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.ctmp.cleanup)
        self.chome = Path(self.ctmp.name) / "client-home"
        self.models = Path(self.ctmp.name) / "models.toml"
        self.secrets = FakeSecrets()
        p = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.chome)})
        p.start()
        self.addCleanup(p.stop)
        client.use_secret_store(self.secrets)
        self.addCleanup(client.use_secret_store, None)
        self.rig = Rig(self)

    def pair_and_register(self, name=None):
        code = self.rig.svc.pairing.show_code()
        res = client_pair("127.0.0.1", self.rig.port, code, "CLIENTBOX")
        key = client.register_pairing(res, host="127.0.0.1", port=self.rig.port, models_path=self.models, name=name)
        return res, key, load_registry(self.models)[key]


class RegistryTests(unittest.TestCase):
    def parse(self, body: str):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "models.toml"
            p.write_text(body, encoding="utf-8")
            return load_registry(p)

    def test_pair_key(self):
        reg = self.parse('[models.a]\nbase_url = "https://100.64.0.5:8765/v1"\npair = "devbox"\nprobe = true\n')
        e = reg["a"]
        self.assertEqual(e.pair, "devbox")
        self.assertFalse(e.probe)
        self.assertEqual(e.engine, "none")
        self.assertFalse(e.hosted)

    def test_pair_needs_https_and_a_sane_id(self):
        with self.assertRaises(RegistryError):
            self.parse('[models.a]\nbase_url = "http://100.64.0.5:8765/v1"\npair = "devbox"\n')
        with self.assertRaises(RegistryError):
            self.parse('[models.a]\nbase_url = "https://h/v1"\npair = "../etc"\n')
        with self.assertRaises(RegistryError):
            self.parse('[models.a]\nbase_url = "https://h/v1"\npair = "x"\nprotocol = "ollama"\n')


class PairedProviderTests(Env):
    def test_chat_and_streaming_through_the_pinned_provider(self):
        _res, _key, entry = self.pair_and_register()
        self.assertEqual(entry.model, "stub-model")
        self.assertTrue(entry.base_url.startswith("https://127.0.0.1:"))
        provider = make_provider(entry)
        self.addCleanup(provider.close)
        self.rig.stub.queue("/v1/chat/completions", CHAT)
        turn = provider.chat([{"role": "user", "content": "hi"}], None)
        self.assertEqual(turn.text, "OK")
        frames = [("", {"choices": [{"delta": {"content": "str"}}]}),
                  ("", {"choices": [{"delta": {"content": "eam"}, "finish_reason": "stop"}]}), ("", "[DONE]")]
        self.rig.stub.queue("/v1/chat/completions", Sse(frames))
        seen = []
        turn = provider.chat([{"role": "user", "content": "hi"}], None, on_delta=seen.append)
        self.assertEqual(turn.text, "stream")
        self.assertEqual("".join(seen), "stream")

    def failing(self, name, *replies):
        """A paired provider with one kept reply, and the engine's next answers."""
        from trigami.providers.continuity import Run
        _res, _key, entry = self.pair_and_register(name)
        provider, run = make_provider(entry), Run()
        self.addCleanup(provider.close)
        thought = {"choices": [{"message": {"role": "assistant", "content": "OK", "reasoning_content": "sentinel"}, "finish_reason": "stop"}]}
        self.rig.stub.queue("/v1/chat/completions", thought)
        with run.call([]):
            turn = provider.chat([], None)
        message = {"role": "assistant", "content": turn.text}
        run.attach(turn, message)
        self.rig.stub.requests.clear()
        self.rig.stub.queue("/v1/chat/completions", *replies)

        def ask(**kw):
            with run.call([message]):
                return provider.chat([message], None, **kw)
        return ask, lambda: ["sentinel" in json.dumps(r["body"]) for r in self.rig.stub.requests if r["body"]]

    def test_an_engine_error_with_kept_reasoning_is_still_understood(self):
        from trigami.providers.base import FORMAT_ERROR
        peg = "The model produced output that does not match the expected peg-native format"
        for kw in ({}, {"on_delta": lambda _t: None}):
            with self.subTest(kw=kw):
                ask, carried = self.failing(f"m{len(kw)}", (500, {"error": {"message": peg}}))
                with self.assertRaises(ProviderError) as cm:
                    ask(**kw)
                self.assertTrue(FORMAT_ERROR.search(str(cm.exception)), str(cm.exception))
                self.assertEqual(carried(), [True])

    def test_an_engine_that_refuses_kept_reasoning_is_asked_again_without_it(self):
        for status in (400, 422):
            with self.subTest(status=status):
                ask, carried = self.failing(f"m{status}", (status, {"error": {"message": "extra fields not permitted"}}), CHAT)
                self.assertEqual(ask().text, "OK")
                self.assertEqual(carried(), [True, False])

    def test_a_paired_model_can_be_asked_for_a_tool_call_only(self):
        from trigami.providers.base import tool_needed
        _res, _key, entry = self.pair_and_register()
        provider = make_provider(entry)
        self.addCleanup(provider.close)
        tools = [{"name": "f", "description": "d", "parameters": {"type": "object", "properties": {}}}]
        messages = [{"role": "user", "content": "hi"}]

        def sent():
            out = [r["body"].get("tool_choice") for r in self.rig.stub.requests if r["body"]]
            self.rig.stub.requests.clear()
            return out
        self.rig.stub.queue("/v1/chat/completions", CHAT, CHAT, CHAT, (400, {"error": {"message": "tool_choice: not supported"}}), CHAT, CHAT)
        sent()
        with tool_needed():
            provider.chat(messages, tools)
            provider.chat(messages, None)  # nothing to choose from
        provider.chat(messages, tools)
        self.assertEqual(sent(), ["required", None, None])
        with tool_needed():
            self.assertEqual(provider.chat(messages, tools).text, "OK")  # refused by the engine behind the other computer
            provider.chat(messages, tools)
        self.assertEqual(sent(), ["required", None, None])

    def test_a_quoted_reply_never_reaches_the_error_message(self):
        _res, _key, entry = self.pair_and_register()
        provider = make_provider(entry)
        self.addCleanup(provider.close)
        self.rig.stub.queue("/v1/chat/completions", (500, {"error": {"message": "Failed to parse input at pos 7: <think>sentinel"}}))
        with self.assertRaises(ProviderError) as cm:
            provider.chat([{"role": "user", "content": "hi"}], None)
        self.assertNotIn("sentinel", str(cm.exception))
        self.assertIn("at pos 7", str(cm.exception))

    def test_empty_token_says_not_paired_before_sending(self):
        _res, _key, entry = self.pair_and_register()
        self.secrets.data.clear()
        provider = make_provider(entry)
        with self.assertRaises(ProviderError) as cm:
            provider.chat([{"role": "user", "content": "hi"}], None)
        self.assertIn("no saved token", str(cm.exception))
        self.assertNotIn("not reachable", str(cm.exception))
        self.assertEqual(client.remote_status(entry)["state"], "unpaired")
        self.assertFalse(client.test_connection(entry)["ok"])
        provider.close()

    def test_token_lives_only_in_the_secret_store(self):
        res, _key, entry = self.pair_and_register()
        self.assertEqual(list(self.secrets.data.values()), [res.token])
        out, err, logs = io.StringIO(), io.StringIO(), io.StringIO()
        handler = logging.StreamHandler(logs)
        root = logging.getLogger()
        root.addHandler(handler)
        old = root.level
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, old)
        self.rig.stub.queue("/v1/chat/completions", CHAT)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            provider = make_provider(entry)
            provider.chat([{"role": "user", "content": "hi"}], None)
            client.remote_status(entry)
            provider.close()
        for text in (out.getvalue(), err.getvalue(), logs.getvalue()):
            self.assertNotIn(res.token, text)
        files = [f for f in self.chome.rglob("*") if f.is_file()]
        files += list(self.models.parent.glob("models.toml*"))
        self.assertTrue(files)
        for f in files:
            self.assertNotIn(res.token.encode(), f.read_bytes(), str(f))
        for f in self.rig.store.dir.iterdir():  # the host keeps only a hash
            self.assertNotIn(res.token.encode(), f.read_bytes(), str(f))

    def test_unpaired_by_the_host_reads_plainly(self):
        res, _key, entry = self.pair_and_register()
        self.rig.store.unpair(res.device_id)
        provider = make_provider(entry)
        self.addCleanup(provider.close)
        with self.assertRaises(ProviderError) as cm:
            provider.chat([{"role": "user", "content": "hi"}], None)
        self.assertIn("was unpaired", str(cm.exception))
        with self.assertRaises(ProviderError) as cm:
            provider.chat([{"role": "user", "content": "hi"}], None, on_delta=lambda s: None)
        self.assertIn("was unpaired", str(cm.exception))
        self.assertIn("unpaired", client.remote_status(entry)["state"])

    def test_host_off_reads_plainly(self):
        _res, _key, entry = self.pair_and_register()
        self.rig.svc.stop()
        provider = make_provider(entry)
        self.addCleanup(provider.close)
        with self.assertRaises(ProviderError) as cm:
            provider.chat([{"role": "user", "content": "hi"}], None)
        self.assertIn("is off or not reachable", str(cm.exception))
        self.assertEqual(client.remote_status(entry)["state"], "unreachable")

    def test_changed_identity_is_refused(self):
        _res, _key, entry = self.pair_and_register()
        hosts = self.chome / "share" / "hosts.json"
        data = json.loads(hosts.read_text())
        other, _k = certs.generate("other", ["127.0.0.1"])
        for h in data["hosts"].values():
            h["cert_pem"] = other
        hosts.write_text(json.dumps(data))
        provider = make_provider(entry)
        self.addCleanup(provider.close)
        with self.assertRaises(ProviderError) as cm:
            provider.chat([{"role": "user", "content": "hi"}], None)
        self.assertIn("identity changed", str(cm.exception))

    def test_forgotten_host_is_a_plain_error(self):
        _res, _key, entry = self.pair_and_register()
        client.unpair_host(entry.pair)
        provider = make_provider(entry)
        self.addCleanup(provider.close)
        with self.assertRaises(ProviderError) as cm:
            provider.chat([{"role": "user", "content": "hi"}], None)
        self.assertIn("no longer paired", str(cm.exception))

    def test_status_text_and_connection_test(self):
        _res, _key, entry = self.pair_and_register()
        st = client.remote_status(entry)
        self.assertTrue(st["ok"])
        self.assertEqual(st["text"], "Using TESTBOX's model")
        self.rig.stub.get_json.clear()
        self.assertEqual(client.remote_status(entry)["state"], "off")
        self.rig.svc.wake.waking = True
        self.assertEqual(client.remote_status(entry)["text"], "TESTBOX's model is waking up...")
        self.rig.svc.wake.waking = False
        self.rig.stub.get_json["/v1/models"] = {"data": []}
        self.rig.stub.queue("/v1/chat/completions", CHAT)
        out = client.test_connection(entry)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["tokens"], 20)
        self.assertGreater(out["tps"], 0)
        self.assertIn("tokens per second", out["detail"])

    def test_registry_name_clash_leaves_nothing_behind(self):
        self.pair_and_register(name="shared")
        code = self.rig.svc.pairing.show_code()
        res = client_pair("127.0.0.1", self.rig.port, code, "AGAIN")
        with self.assertRaises(client.ShareError):
            client.register_pairing(res, host="127.0.0.1", port=self.rig.port, models_path=self.models, name="shared")
        self.assertEqual(len(client.client_store().hosts()), 1)
        self.assertEqual(len(self.secrets.data), 1)


class PairCliTests(Env):
    def test_pair_command_end_to_end(self):
        code = self.rig.svc.pairing.show_code()
        self.rig.stub.queue("/v1/chat/completions", CHAT)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = pair_main(["127.0.0.1", "--port", str(self.rig.port), "--code", code, "--models", str(self.models),
                            "--device-name", "CLI"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("tokens per second", out.getvalue())
        self.assertIn("Added model", out.getvalue())
        self.assertEqual([d["name"] for d in self.rig.store.devices()], ["CLI"])

    def test_wrong_code_exits_2_with_a_plain_message(self):
        self.rig.svc.pairing.show_code()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = pair_main(["127.0.0.1", "--port", str(self.rig.port), "--code", "000000", "--models", str(self.models)])
        self.assertEqual(rc, 2)
        self.assertIn("Pairing failed", err.getvalue())
        self.assertFalse(self.models.exists())

    def test_find_with_a_fake_backend(self):
        port = self.rig.port

        class Fake:
            def browse(self, timeout):
                return [{"name": "DEVBOX", "address": "127.0.0.1", "port": port, "id": "AAAA-BBBB"}]
        code = self.rig.svc.pairing.show_code()
        self.rig.stub.queue("/v1/chat/completions", CHAT)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = pair_main(["--find", "--code", code, "--models", str(self.models)], backend=Fake())
        self.assertEqual(rc, 0)
        self.assertIn("DEVBOX", out.getvalue())


class DiscoveryTests(unittest.TestCase):
    def test_find_hosts_uses_the_backend(self):
        class B:
            def browse(self, t):
                return [{"name": "x", "address": "10.0.0.2", "port": 1, "id": ""}]
        self.assertEqual(find_hosts(backend=B())[0]["address"], "10.0.0.2")

    def test_missing_zeroconf_is_a_plain_error(self):
        with mock.patch.dict("sys.modules", {"zeroconf": None}):
            with self.assertRaises(DiscoveryUnavailable):
                find_hosts()

    def test_loopback_hosts_are_never_advertised(self):
        class B:
            def advertise(self, *a):
                raise AssertionError("must not advertise")
        self.assertIsNone(advertise("x", ["127.0.0.1"], 1, "AAAA-BBBB", backend=B()))


if __name__ == "__main__":
    unittest.main()
