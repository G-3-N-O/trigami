"""The GUI routes for sharing and pairing (docs/GUI_API.md). One GUI instance plays both roles on
loopback: it shares its stub model, then pairs with itself as the "other computer"."""

from __future__ import annotations

import json
import socket

from trigami.share import client
from trigami.share.pairing import client_pair
from trigami.ui.share_api import share_host

from .share_harness import CHAT, MODELS, FakeSecrets
from .ui_harness import GuiCase


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ShareUiTests(GuiCase):
    def setUp(self):
        super().setUp()
        self.secrets = FakeSecrets()
        client.use_secret_store(self.secrets)
        self.addCleanup(client.use_secret_store, None)
        self.stub.get_json["/v1/models"] = MODELS
        self.addCleanup(self.stub.get_json.clear)
        self.port = free_port()

    def start_share(self):
        s, _h, b = self.c.put("/api/share", {"model": "stub", "bind": ["127.0.0.1"], "port": self.port, "label": "UITEST"})
        self.assertEqual(s, 200, b)
        s, _h, b = self.c.post("/api/share/start")
        self.assertEqual(s, 200, b)
        self.addCleanup(lambda: self.c.post("/api/share/stop"))
        return b

    def test_view_before_starting(self):
        s, _h, b = self.c.get("/api/share")
        self.assertEqual(s, 200)
        self.assertTrue(b["available"])
        self.assertFalse(b["running"])
        self.assertEqual(sorted(b["models"]), ["other", "stub"])
        self.assertIn("never runs the AI's tools", b["note"])

    def test_start_shows_code_firewall_line_and_stops(self):
        b = self.start_share()
        self.assertTrue(b["running"])
        self.assertEqual(len(b["pairing"]["code"]), 6)
        self.assertIn("New-NetFirewallRule", b["firewall"])
        self.assertIn("-Profile Private", b["firewall"])
        self.assertEqual(b["listening"][0]["port"], self.port)
        s, _h, b = self.c.post("/api/share/stop")
        self.assertFalse(b["running"])

    def test_bad_settings_are_plain_400s(self):
        for body in ({"bind": ["0.0.0.0"]}, {"bind": []}, {"port": 0}, {"wake_start": "rm -rf /"}, {"bogus": 1}):
            s, _h, b = self.c.put("/api/share", body)
            self.assertEqual(s, 400, body)
        s, _h, b = self.c.post("/api/share/start")
        self.assertEqual(s, 400)  # no model or address chosen yet

    def test_pair_use_status_test_and_forget(self):
        b = self.start_share()
        code = b["pairing"]["code"]
        s, _h, r = self.c.post("/api/pair", {"host": "127.0.0.1", "port": self.port, "code": "000000" if code != "000000" else "111111"})
        self.assertEqual(s, 400)
        self.assertIn("Pairing failed", r["error"])
        self.stub.queue("/v1/chat/completions", CHAT)
        s, _h, r = self.c.post("/api/pair", {"host": "127.0.0.1", "port": self.port, "code": code, "name": "shared-stub"})
        self.assertEqual(s, 200, r)
        self.assertTrue(r["test"]["ok"], r)
        s, _h, models = self.c.get("/api/models")
        entry = [e for e in models["entries"] if e["name"] == "shared-stub"][0]
        self.assertTrue(entry["pair"])
        self.assertFalse(entry["local"])
        self.assertTrue([m for m in self.state()["models"] if m["name"] == "shared-stub"][0]["remote"])
        s, _h, st = self.c.get("/api/pair/status/shared-stub")
        self.assertEqual((s, st["text"]), (200, "Using UITEST's model"))
        self.assertEqual(self.c.get("/api/pair/status/stub")[0], 404)
        s, _h, t = self.c.post("/api/models/shared-stub/test", {})
        self.assertTrue(t["needs_confirm"])
        self.stub.queue("/v1/chat/completions", CHAT)
        s, _h, t = self.c.post("/api/models/shared-stub/test", {"confirmed": True})
        self.assertTrue(t["ok"], t)
        # No response, the registry file and the whole home hold the token.
        token = next(iter(self.secrets.data.values()))
        for text in (json.dumps(models), json.dumps(self.state()), self.models.read_text(encoding="utf-8")):
            self.assertNotIn(token, text)
        for f in self.home.rglob("*"):
            if f.is_file():
                self.assertNotIn(token.encode(), f.read_bytes(), str(f))
        # The host lists the device; unpairing it makes the model say so.
        s, _h, view = self.c.get("/api/share")
        self.assertEqual(len(view["devices"]), 1)
        s, _h, view = self.c.delete("/api/share/devices/" + view["devices"][0]["id"])
        self.assertEqual(view["devices"], [])
        s, _h, st = self.c.get("/api/pair/status/shared-stub")
        self.assertEqual(st["state"], "unpaired")
        # Deleting the model forgets the pin and the token on this computer.
        self.assertEqual(self.c.delete("/api/models/shared-stub")[0], 200)
        self.assertEqual(self.secrets.data, {})
        self.assertEqual(client.client_store(self.home).hosts(), {})
        self.assertEqual(self.c.delete("/api/share/devices/nope")[0], 404)

    def test_the_holds_of_a_removed_computer_end_and_those_of_the_others_stay(self):
        self.start_share()  # build 121
        svc = share_host(self.inst.app).service
        gone, stays, off = (client_pair("127.0.0.1", self.port, svc.pairing.show_code(), n).device_id for n in ("GONE", "STAYS", "OFF"))
        for device, run in ((gone, "r1"), (gone, "r2"), (stays, "r1")):
            self.assertTrue(svc.holds.on(device, run))
        self.assertEqual(svc.wake.held, 3)
        self.assertEqual(self.c.delete("/api/share/devices/" + gone)[0], 200)
        self.assertEqual(svc.wake.held, 1)
        self.assertEqual(self.c.delete("/api/share/devices/nope")[0], 404)
        self.assertEqual(svc.wake.held, 1)
        self.assertEqual(self.c.post("/api/share/stop")[0], 200)
        self.assertEqual(self.c.delete("/api/share/devices/" + off)[0], 200)  # also while the share is off

    def test_editing_a_paired_entry_keeps_its_pair_key(self):
        b = self.start_share()
        self.stub.queue("/v1/chat/completions", CHAT)
        s, _h, r = self.c.post("/api/pair", {"host": "127.0.0.1", "port": self.port, "code": b["pairing"]["code"], "name": "p"})
        entry = [e for e in self.c.get("/api/models")[2]["entries"] if e["name"] == "p"][0]
        body = {k: entry[k] for k in ("base_url", "protocol", "model", "pair", "timeout", "max_tokens")}
        self.assertEqual(self.c.put("/api/models/p", body)[0], 200)
        self.assertEqual([e for e in self.c.get("/api/models")[2]["entries"] if e["name"] == "p"][0]["pair"], entry["pair"])
        self.assertEqual(self.c.put("/api/models/p2", {**body, "pair": "../x"})[0], 400)

    def test_pair_input_checks(self):
        for body in ({}, {"host": "a b"}, {"host": "x/y"}, {"host": "127.0.0.1", "port": 0}, {"host": "127.0.0.1", "port": "8"}):
            self.assertEqual(self.c.post("/api/pair", body)[0], 400, body)

    def test_hosts_without_zeroconf_is_a_plain_message(self):
        from unittest import mock
        with mock.patch.dict("sys.modules", {"zeroconf": None}):
            s, _h, b = self.c.get("/api/pair/hosts")
        self.assertEqual(s, 200)
        self.assertFalse(b["available"])
        self.assertIn("type an address", b["message"])


class ModelsScreenScriptTests(GuiCase):
    def test_models_screen_builds_the_share_and_pair_boxes_itself(self):
        s, _h, js = self.c.get("/app.js")
        text = "\n".join(js.decode("utf-8").splitlines())
        start = text.index("function renderModelsScreen")
        body = text[start:text.index("\n  }\n", start)]
        for needle in ("var pairBox", "secPair(pairBox", "secShare(shareBox"):
            self.assertIn(needle, body)
