"""Build 121 (2.2.0), sharing: the host says which tool format its model uses, and one engine may answer to several names."""

from __future__ import annotations

import unittest
from unittest import mock

from trigami.providers import make_provider
from trigami.registry import _parse_entry, load_registry
from trigami.share import service
from trigami.share.chatfilter import ChatRefused
from trigami.share.host import ShareHost
from trigami.share.pairing import client_pair, read_models
from trigami.share.store import ShareError

from .share_harness import CHAT, Rig
from .test_share_client import Env


def raw_entry(path, key):
    import tomllib
    return tomllib.loads(path.read_text(encoding="utf-8"))["models"][key]


class ToolFormatTests(Env):
    def pair_with(self, **service_kwargs):
        self.rig = Rig(self, **service_kwargs)
        res, key, entry = self.pair_and_register()
        with self.rig.http(res.token) as h:
            status = h.get("/status").json()
        return res, raw_entry(self.models, key), entry, status

    def test_the_hosts_tool_format_is_advertised_and_written(self):
        for mode in ("native", "text", "auto"):
            with self.subTest(mode=mode):
                self.models.unlink(missing_ok=True)
                res, raw, entry, status = self.pair_with(tool_mode=mode)
                self.assertEqual((res.tool_mode, raw["tool_mode"], entry.tool_mode, status["tool_mode"]), (mode,) * 4)

    def test_a_host_that_says_nothing_or_nonsense_writes_nothing(self):
        for kw in ({}, {"tool_mode": "xml"}):
            with self.subTest(kw=kw):
                self.models.unlink(missing_ok=True)
                res, raw, entry, status = self.pair_with(**kw)
                self.assertEqual(res.tool_mode, "")
                self.assertNotIn("tool_mode", raw)
                self.assertNotIn("tool_mode", status)
                self.assertEqual(entry.tool_mode, "text")  # the default, as before

    def test_an_unknown_value_from_a_newer_host_is_dropped(self):
        self.rig = Rig(self)
        self.rig.svc.tool_mode = "grammar-v9"  # a host from the future
        res, key, _entry = self.pair_and_register()
        self.assertEqual(res.tool_mode, "")
        self.assertNotIn("tool_mode", raw_entry(self.models, key))

    def test_the_app_shares_its_own_entrys_format(self):
        entry = _parse_entry("m", {"base_url": self.rig.stub.url + "/v1", "tool_mode": "native"})
        host = ShareHost(self.rig.home / "owner")
        (_a, port), = host.start(entry, label="BOX", binds=["127.0.0.1"], port=0, wake_start=[], wake_stop=[], idle_minutes=0)
        self.addCleanup(host.stop)
        res = client_pair("127.0.0.1", port, host.service.pairing.show_code(), "PC")
        self.assertEqual(res.tool_mode, "native")


class SeveralNamesTests(Env):
    """One loaded engine, two choices: the caller's `model` is only ever matched against the host's own list."""

    def setUp(self):
        super().setUp()
        self.heard = []

        def on_chat(body, name):
            self.heard.append(name)
            return {**body, "lora": [{"id": 0, "scale": 1.0 if name == "plus" else 0.0}]}
        self.rig = Rig(self, models=["base", "plus"], model_labels={"plus": "Base Plus"}, on_chat=on_chat)

    def ask(self, h, **body):
        self.rig.stub.requests.clear()
        self.rig.stub.queue("/v1/chat/completions", CHAT)
        self.assertEqual(h.post("/v1/chat/completions", json={"messages": [], **body}).status_code, 200)
        return next(r["body"] for r in self.rig.stub.requests if r["body"])

    def test_the_callback_hears_only_names_from_the_hosts_list(self):
        res = self.rig.pair()
        with self.rig.http(res.token) as h:
            self.assertEqual(self.ask(h, model="plus")["model"], "plus")
            for odd in ("base", "PLUS", "plus ", "../../etc", 7, ["plus"], {"a": 1}, None):
                self.assertEqual(self.ask(h, model=odd)["model"], "base", odd)
            sent = self.ask(h)
            self.assertEqual((sent["model"], sent["lora"]), ("base", [{"id": 0, "scale": 0.0}]))
            self.assertEqual(self.ask(h, model="plus", lora=[{"id": 0, "scale": 9}])["lora"][0]["scale"], 1.0)  # the host's, not the caller's
        self.assertEqual(set(self.heard), {"base", "plus"})

    def test_the_callback_may_refuse(self):
        def no(_body, _name):
            raise ChatRefused("not today")
        self.rig.svc.on_chat = no
        with self.rig.http(self.rig.pair().token) as h:
            r = h.post("/v1/chat/completions", json={"messages": []})
        self.assertEqual((r.status_code, r.json()["error"]), (400, "not today"))

    def test_status_and_the_model_list_name_them(self):
        with self.rig.http(self.rig.pair().token) as h:
            status, listed = h.get("/status").json(), h.get("/v1/models").json()
        self.assertEqual((status["model"], status["models"]), ("base", [{"name": "base"}, {"name": "plus", "label": "Base Plus"}]))
        self.assertEqual([(m["id"], m.get("label")) for m in listed["data"]], [("base", None), ("plus", "Base Plus")])

    def test_pairing_adds_one_entry_per_name(self):
        res, key, entry = self.pair_and_register()
        self.assertEqual(entry.model, "base")
        reg = load_registry(self.models)
        other = next(e for n, e in reg.items() if n != key)
        self.assertEqual((other.model, other.pair, other.base_url), ("plus", entry.pair, entry.base_url))
        provider = make_provider(other)
        self.addCleanup(provider.close)
        self.rig.stub.queue("/v1/chat/completions", CHAT)
        provider.chat([{"role": "user", "content": "hi"}], None)
        self.assertEqual(self.heard, ["plus"])

    def test_a_clash_on_the_default_name_leaves_nothing_behind(self):
        self.models.write_text('[models.TESTBOX-base]\nbase_url = "http://127.0.0.1:1/v1"\n', encoding="utf-8")
        with self.assertRaises(ShareError):
            self.pair_and_register()
        self.assertEqual(list(load_registry(self.models)), ["TESTBOX-base"])
        self.assertEqual(self.secrets.data, {})

    def test_an_extra_name_that_exists_gets_a_number(self):
        self.models.write_text('[models.TESTBOX-plus]\nbase_url = "http://127.0.0.1:1/v1"\n', encoding="utf-8")
        self.pair_and_register()
        self.pair_and_register(name="again")  # pairing again: the default gets the name the person chose, the other one the next number
        reg = load_registry(self.models)
        self.assertEqual({n: e.model for n, e in reg.items() if e.pair},
                         {"TESTBOX-base": "base", "TESTBOX-plus-2": "plus", "again": "base", "TESTBOX-plus-3": "plus"})
        self.assertEqual((reg["TESTBOX-plus"].base_url, reg["TESTBOX-plus"].pair), ("http://127.0.0.1:1/v1", ""))  # the person's own entry is as it was
        self.assertEqual(reg["TESTBOX-plus-3"].pair, reg["again"].pair)

    def test_bad_lists_are_refused(self):
        for bad in ([], ["a", "a"], ["a\n"], ["x" * 101], [1], "ab", [f"m{i}" for i in range(9)]):
            with self.subTest(bad=bad), self.assertRaises(ShareError):
                service.check_model_names(bad)

    def test_the_client_reads_a_hostile_list_safely(self):
        self.assertEqual(read_models("x"), [])
        got = read_models([{"name": "a", "label": "\u202eevil"}, {"name": "a"}, {"name": "b\x00"}, 5, {"label": "x"}, {"name": "c", "label": " C "}])
        self.assertEqual(got, [{"name": "a"}, {"name": "c", "label": "C"}])
        self.assertEqual(len(read_models([{"name": str(i)} for i in range(50)])), 8)


class OneNameTests(Env):
    def test_a_single_name_host_is_as_before(self):
        res, key, entry = self.pair_and_register()
        self.assertEqual(res.models, [])
        self.assertEqual(list(load_registry(self.models)), [key])
        self.assertEqual(entry.model, "stub-model")

    def test_a_host_that_replaces_the_filter_still_works(self):
        """The live hosts wrap `service.sanitize_chat(body, model)` and call ShareService(...) themselves."""
        original, seen = service.sanitize_chat, []

        def wrapped(body, model):
            seen.append(model)
            return {**original(body, model), "reasoning_effort": "medium"}
        with mock.patch.object(service, "sanitize_chat", wrapped):
            with self.rig.http(self.rig.pair().token) as h:
                self.rig.stub.queue("/v1/chat/completions", CHAT)
                self.assertEqual(h.post("/v1/chat/completions", json={"messages": [], "model": "other"}).status_code, 200)
        self.assertEqual(seen, ["stub-model"])
        self.assertEqual([r["body"]["reasoning_effort"] for r in self.rig.stub.requests if r["body"]], ["medium"])


if __name__ == "__main__":
    unittest.main()
