"""Build 65 (worker E): picture memory through the share.

A paired entry gets reference pictures only when `own_hardware = true` was set for THAT pairing (`own_hardware_for`), from this
computer's screen. A tray picture and a reference picture reach a scripted OpenAI-style vision server through a real share host.
Everything is loopback with scripted servers; nothing touches a real engine or another machine."""

from __future__ import annotations

import base64
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.share_harness import CHAT, FakeSecrets, Rig
from tests.test_build64_pictures import solid_png
from tests.ui_harness import GuiCase
from trigami import memory_pictures as mp
from trigami.agent import Agent
from trigami.config import Settings
from trigami.registry import ModelEntry, load_registry
from trigami.session import open_session
from trigami.share import client
from trigami.share.chatfilter import MAX_IMAGE_URL, ChatRefused, sanitize_chat
from trigami.share.pairing import client_pair
from trigami.ui.store import ENTRY_KEYS, read_raw_registry, write_registry
from ._pro import needs_pro

REMOTE = "trigami.ui.console_link.request_is_remote"
LAN = "https://10.0.0.54:8765/v1"


OK = dict(own_hardware=True, own_hardware_for="devbox-ab12", own_hardware_fp="aa")


def allowed(entry):
    """references_allowed with the app's own home: a fresh temp home in which Trigami has recorded the flag, as the screen does."""
    import shutil
    import tempfile
    from pathlib import Path
    from trigami import tripwire
    home = Path(tempfile.mkdtemp(prefix="trigami-pics-"))
    try:
        if getattr(entry, "own_hardware", False):
            tripwire.bless(home, "model", entry.name, tripwire.model_hash(entry), "1")
        return mp.references_allowed(entry, home)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def paired(**kw) -> ModelEntry:
    base = dict(name="basalt", base_url=LAN, pair="devbox-ab12", vision=True)
    base.update(kw)
    return ModelEntry(**base)


class AllowedTests(unittest.TestCase):
    def setUp(self):
        records = {"devbox-ab12": {"fingerprint": "aa"}, "devbox-zz99": {"fingerprint": "bb"}}
        p = mock.patch("trigami.share.client.client_store", lambda home=None: SimpleNamespace(host=records.get))
        p.start()
        self.addCleanup(p.stop)

    def test_the_certificate_must_be_the_one_the_flag_was_set_for(self):
        self.assertTrue(allowed(paired(own_hardware=True, own_hardware_for="devbox-ab12", own_hardware_fp="aa")))
        self.assertFalse(allowed(paired(own_hardware=True, own_hardware_for="devbox-ab12", own_hardware_fp="bb")))  # re-paired, new cert
        self.assertFalse(allowed(paired(own_hardware=True, own_hardware_for="devbox-ab12")))  # no certificate bound
        self.assertFalse(allowed(paired(pair="gone-1", own_hardware=True, own_hardware_for="gone-1", own_hardware_fp="aa")))  # no pairing left

    def test_a_paired_entry_needs_the_flag_set_for_this_pair(self):
        self.assertFalse(allowed(paired()))  # no flag
        self.assertFalse(allowed(paired(own_hardware=True)))  # a flag nobody bound to a pairing (hand-written)
        self.assertTrue(allowed(paired(**OK)))
        self.assertFalse(allowed(paired(own_hardware=True, own_hardware_for="other-pair", own_hardware_fp="aa")))  # set for another pair
        self.assertFalse(allowed(paired(**{**OK, "own_hardware": False})))
        self.assertFalse(allowed(paired(pair="devbox-zz99", **OK)))  # moved to another pair

    def test_hosted_and_cloud_proxy_names_never_qualify(self):
        ok = OK
        self.assertFalse(allowed(paired(hosted=True, **ok)))
        self.assertFalse(allowed(paired(base_url="https://api.openai.com/v1", **ok)))
        self.assertFalse(allowed(paired(model="gpt-oss:cloud", **ok)))
        self.assertFalse(allowed(paired(name="x-cloud", **ok)))

    def test_loopback_and_unpaired_lan_behave_as_before(self):
        self.assertTrue(allowed(ModelEntry(name="m", base_url="http://127.0.0.1:9/v1")))
        self.assertFalse(allowed(ModelEntry(name="m", base_url="http://192.168.1.5:9/v1")))
        self.assertTrue(allowed(ModelEntry(name="m", base_url="http://192.168.1.5:9/v1", own_hardware=True, own_hardware_for="192.168.1.5")))
        self.assertFalse(allowed(ModelEntry(name="m", base_url="http://192.168.1.5:9/v1", own_hardware=True)))  # build 66: bound to its host
        self.assertFalse(allowed(ModelEntry(name="m", base_url="http://192.168.1.5:9/v1", own_hardware=True, own_hardware_for="10.0.0.1")))


class FilterTests(unittest.TestCase):
    def test_inline_images_pass_the_share_filter_and_links_do_not(self):
        url = "data:image/png;base64," + base64.b64encode(solid_png()).decode()
        body = {"messages": [{"role": "user", "content": [{"type": "text", "text": "hi"},
                                                           {"type": "image_url", "image_url": {"url": url}}]}]}
        out = sanitize_chat(body, "m")
        self.assertEqual(out["messages"][0]["content"][1]["image_url"]["url"], url)
        body["messages"][0]["content"][1]["image_url"]["url"] = "https://example.com/x.png"
        with self.assertRaises(ChatRefused):
            sanitize_chat(body, "m")
        body["messages"][0]["content"][1]["image_url"]["url"] = "data:image/png;base64," + "A" * (MAX_IMAGE_URL + 1)
        with self.assertRaises(ChatRefused):
            sanitize_chat(body, "m")


class ShareEnd2End(unittest.TestCase):
    """A real share host on loopback in front of a scripted vision server, and a Trigami client entry paired to it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.home, self.ws, self.models = root / "home", root / "ws", root / "models.toml"
        self.home.mkdir()
        self.ws.mkdir()
        env = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        client.use_secret_store(FakeSecrets())
        self.addCleanup(client.use_secret_store, None)
        pil = mock.patch.object(mp, "_pillow", lambda: False)
        pil.start()
        self.addCleanup(pil.stop)
        self.rig = Rig(self)
        res = client_pair("127.0.0.1", self.rig.port, self.rig.svc.pairing.show_code(), "CLIENTBOX")
        self.key = client.register_pairing(res, host="127.0.0.1", port=self.rig.port, models_path=self.models, name="shared")
        self.pair_id = load_registry(self.models)[self.key].pair
        self.fp = client.client_store().host(self.pair_id)["fingerprint"]
        mp.save_picture(self.home, solid_png(40, 30), "Luna", "pet")

    def set_flag(self, **fields):
        data = read_raw_registry(self.models)
        data["models"][self.key].update({"vision": True, **fields})
        write_registry(self.models, data)
        from trigami import tripwire  # build 66: what the models screen does when the user sets the flag
        tripwire.use_registry(self.home, self.models)
        if fields.get("own_hardware") is True:
            tripwire.bless(self.home, "model", self.key, tripwire.model_hash({"name": self.key, **data["models"][self.key]}), "1")

    def run_chat(self, task="is this Luna in the picture?"):
        reg = load_registry(self.models)
        entry = reg[self.key]
        s = open_session(entry=entry, registry=reg, reg_path=self.models, workspace=self.ws, home=self.home,
                         settings=Settings(), confirm=lambda t, a, r: False, fallback=False)
        self.addCleanup(s.close)
        self.rig.stub.requests.clear()
        self.rig.stub.script["/v1/chat/completions"] = [CHAT]
        agent = Agent(s.provider, s.executor, tool_mode="native")
        names = mp.give_references(s, agent, task)
        tray = "data:image/png;base64," + base64.b64encode(solid_png(20, 20)).decode()
        agent.attach_pictures([("the picture the user attached", tray)])
        agent.run(task)
        sent = [r for r in self.rig.stub.requests if r["path"].endswith("/chat/completions")]
        self.assertEqual(len(sent), 1)
        return names, sent[0]["body"], tray

    @staticmethod
    def images(body):
        out = []
        for m in body["messages"]:
            if isinstance(m.get("content"), list):
                out += [p["image_url"]["url"] for p in m["content"] if p.get("type") == "image_url"]
        return out

    def test_the_share_is_local_for_provider_purposes(self):
        from trigami import memory_db
        reg = load_registry(self.models)
        s = open_session(entry=reg[self.key], registry=reg, reg_path=self.models, workspace=self.ws, home=self.home,
                         settings=Settings(), confirm=lambda t, a, r: False, fallback=False)
        self.addCleanup(s.close)
        self.assertTrue(memory_db.provider_is_local(s.entry, s.provider))

    def test_tray_and_reference_pictures_arrive_with_the_flag_for_this_pair(self):
        self.set_flag(own_hardware=True, own_hardware_for=self.pair_id, own_hardware_fp=self.fp)
        names, body, tray = self.run_chat()
        self.assertEqual(names, ["Luna"])
        imgs = self.images(body)
        self.assertEqual(len(imgs), 2)
        self.assertIn(tray, imgs)  # the tray picture
        self.assertTrue(any(i != tray and i.startswith("data:image/png;base64,") for i in imgs))  # the reference
        self.assertIn("Reference: Luna", str(body["messages"]))

    def test_without_the_flag_only_the_tray_picture_goes(self):
        self.set_flag()
        names, body, tray = self.run_chat()
        self.assertEqual(names, [])
        self.assertEqual(self.images(body), [tray])
        self.assertNotIn("Reference: Luna", str(body["messages"]))

    def test_a_flag_set_for_another_pair_sends_no_reference(self):
        self.set_flag(own_hardware=True, own_hardware_for="someone-else")
        names, body, tray = self.run_chat()
        self.assertEqual(names, [])
        self.assertEqual(self.images(body), [tray])

    def test_unpair_and_pair_again_with_another_certificate_under_the_same_id_sends_no_reference(self):
        self.set_flag(own_hardware=True, own_hardware_for=self.pair_id, own_hardware_fp=self.fp)
        self.assertEqual(load_registry(self.models)[self.key].own_hardware_fp, self.fp)
        client.unpair_host(self.pair_id)
        rig2 = Rig(self)  # another host (another certificate) that reports the same name, so the same pair id is reused
        res = client_pair("127.0.0.1", rig2.port, rig2.svc.pairing.show_code(), "CLIENTBOX")
        client.register_pairing(res, host="127.0.0.1", port=rig2.port, models_path=self.models, name="shared2")
        self.assertEqual(load_registry(self.models)["shared2"].pair, self.pair_id)  # the id came back
        self.assertNotEqual(client.client_store().host(self.pair_id)["fingerprint"], self.fp)
        self.assertFalse(allowed(load_registry(self.models)[self.key]))
        entry = load_registry(self.models)[self.key]
        reg = load_registry(self.models)
        s = open_session(entry=entry, registry=reg, reg_path=self.models, workspace=self.ws, home=self.home,
                         settings=Settings(), confirm=lambda t, a, r: False, fallback=False)
        self.addCleanup(s.close)
        agent = Agent(s.provider, s.executor, tool_mode="native")
        self.assertEqual(mp.give_references(s, agent, "is this Luna?"), [])

    def test_a_flag_with_no_binding_sends_no_reference(self):
        self.set_flag(own_hardware=True)
        names, body, _tray = self.run_chat()
        self.assertEqual(names, [])
        self.assertEqual(len(self.images(body)), 1)


class FlagRouteTests(GuiCase):
    """The flag is set from this computer's screen only, is bound to the pairing, and goes when the pairing changes."""

    def setUp(self):
        super().setUp()
        from trigami.share.store import ClientStore
        self.cs = ClientStore(self.home, FakeSecrets())
        for pid, fp in (("devbox-ab12", "aa"), ("devbox-zz99", "bb")):
            self.cs.save(pid, {"name": pid, "fingerprint": fp}, "t")
        p = mock.patch("trigami.share.client.client_store", lambda home=None: self.cs)
        p.start()
        self.addCleanup(p.stop)

    def body(self, **over):
        body = {"base_url": "https://10.0.0.54:8765/v1", "protocol": "openai", "model": "m", "pair": "devbox-ab12", "vision": True}
        body.update(over)
        return body

    def put(self, name, body, remote=False):
        with mock.patch(REMOTE, return_value=remote):
            return self.c.put(f"/api/models/{name}", body)[0]

    def view(self, name="shared"):
        _s, _h, out = self.c.get("/api/models")
        return next(e for e in out["entries"] if e["name"] == name)

    @needs_pro
    def test_another_device_cannot_set_or_clear_it(self):
        self.assertEqual(self.put("shared", self.body(), remote=False), 200)
        self.assertEqual(self.put("shared", self.body(own_hardware=True), remote=True), 403)
        self.assertEqual(self.put("fresh", self.body(own_hardware=True), remote=True), 403)
        self.assertIs(self.view()["own_hardware"], False)
        self.assertEqual(self.put("shared", self.body(own_hardware=True), remote=False), 200)
        v = self.view()
        self.assertTrue(v["own_hardware"] and v["own_hardware_ok"])
        self.assertEqual(self.put("shared", self.body(own_hardware=False), remote=True), 403)
        self.assertEqual(self.put("shared", self.body(timeout=99), remote=True), 200)  # an unrelated edit keeps it
        self.assertTrue(self.view()["own_hardware_ok"])

    def test_the_models_list_names_the_paired_host(self):
        """Build 66, item 30: the name comes from this computer's pairings (ClientStore), so the chip can say "on DEVBOX"."""
        self.cs.save("devbox-ab12", {"name": "DEVBOX", "fingerprint": "aa"}, "t")
        self.assertEqual(self.put("shared", self.body(), remote=False), 200)
        self.assertEqual(self.view()["pair_name"], "DEVBOX")

    def test_a_request_cannot_write_the_binding_itself(self):
        self.assertEqual(self.put("shared", self.body(own_hardware=True, own_hardware_for="anything"), remote=False), 400)

    def test_the_flag_is_bound_to_the_pair_and_a_new_pair_clears_it(self):
        self.assertEqual(self.put("shared", self.body(own_hardware=True), remote=False), 200)
        reg = load_registry(self.models)["shared"]
        self.assertEqual((reg.own_hardware_for, reg.own_hardware_fp), ("devbox-ab12", "aa"))
        self.assertTrue(allowed(reg))
        self.assertEqual(self.put("shared", self.body(pair="devbox-zz99"), remote=True), 403)  # moving a flagged entry: this screen only
        self.assertEqual(self.put("shared", self.body(pair="devbox-zz99"), remote=False), 200)  # the editor leaves the flag out
        v = self.view()
        self.assertFalse(v["own_hardware"] or v["own_hardware_ok"])
        reg = load_registry(self.models)["shared"]
        self.assertEqual((reg.own_hardware, reg.own_hardware_for, reg.own_hardware_fp), (False, "", ""))
        self.assertFalse(allowed(reg))

    def test_a_stale_flag_does_not_count_and_the_view_says_so(self):
        data = read_raw_registry(self.models)
        data["models"]["old"] = {"base_url": "https://10.0.0.54:8765/v1", "pair": "devbox-ab12", "own_hardware": True,
                                 "own_hardware_for": "gone-pair", "own_hardware_fp": "aa"}
        write_registry(self.models, data)
        self.assertEqual(self.put("old", self.body(timeout=50), remote=False), 200)  # a save that leaves the flag out keeps it as is
        v = self.view("old")
        self.assertTrue(v["own_hardware"])
        self.assertFalse(v["own_hardware_ok"])

    @needs_pro
    def test_toggling_on_again_re_confirms_a_build_64_or_stale_flag_from_this_screen_only(self):
        data = read_raw_registry(self.models)
        data["models"]["old"] = {"base_url": "https://10.0.0.54:8765/v1", "pair": "devbox-ab12", "own_hardware": True}  # build 64: no binding
        write_registry(self.models, data)
        self.assertFalse(self.view("old")["own_hardware_ok"])
        self.assertEqual(self.put("old", self.body(own_hardware=True), remote=True), 403)  # another device never can
        self.assertFalse(self.view("old")["own_hardware_ok"])
        self.assertEqual(self.put("old", self.body(own_hardware=True), remote=False), 200)  # this screen does
        self.assertTrue(self.view("old")["own_hardware_ok"])
        self.assertTrue(allowed(load_registry(self.models)["old"]))
        # the host is paired again with another certificate under the same id: the flag is void until re-confirmed here
        self.cs.save("devbox-ab12", {"name": "devbox-ab12", "fingerprint": "cc"}, "t")
        self.assertFalse(self.view("old")["own_hardware_ok"])
        self.assertFalse(allowed(load_registry(self.models)["old"]))
        self.assertEqual(self.put("old", self.body(own_hardware=True), remote=True), 403)
        self.assertEqual(self.put("old", self.body(own_hardware=True), remote=False), 200)
        self.assertTrue(allowed(load_registry(self.models)["old"]))
        self.assertEqual(self.put("old", self.body(own_hardware=True, timeout=7), remote=True), 200)  # valid binding: unrelated remote edit is fine

    def test_the_settings_show_the_flag_and_the_warning_for_paired_entries(self):
        js = (Path(__file__).resolve().parents[1] / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("Reference pictures will be sent to ", js)
        self.assertIn(" for this model. Only turn this on if that computer is yours.", js)
        self.assertIn("own_hardware", ENTRY_KEYS)
        self.assertNotIn("own_hardware_for", ENTRY_KEYS)
        self.assertNotIn("own_hardware_fp", ENTRY_KEYS)


if __name__ == "__main__":
    unittest.main()
