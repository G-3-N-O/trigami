"""Build 121 (2.2.0), B2: a model may have a display name. The screens show it; the entry's name stays the key everywhere."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami.registry import LABEL_MAX, RegistryError, _parse_entry, display_names, load_registry
from trigami.share import client
from trigami.share.host import ShareHost
from trigami.share.pairing import client_pair
from trigami.ui import mainmodel

from .share_harness import Rig
from .test_build121_share import raw_entry
from .test_share_client import Env
from .ui_harness import GuiCase

ROOT = Path(__file__).resolve().parent.parent
URL = "http://127.0.0.1:1/v1"


def entry(name="m", **raw):
    return _parse_entry(name, {"base_url": URL, **raw})


class RegistryTests(unittest.TestCase):
    def test_an_entry_without_one_is_as_before(self):
        self.assertEqual((entry().label, entry(label="").label), ("", ""))
        self.assertEqual(display_names({"m": entry()}), {})

    def test_text_of_up_to_60_characters(self):
        self.assertEqual(entry(label="  Glimmer Uncensored ").label, "Glimmer Uncensored")
        self.assertEqual(entry(label="é" * LABEL_MAX).label, "é" * LABEL_MAX)
        for bad in ("x" * (LABEL_MAX + 1), "a\nb", "a\x1b[31mb", "a\x00", "a\u202eb", "   ", 7, True, None, ["a"]):
            with self.subTest(bad=bad), self.assertRaises(RegistryError):
                entry(label=bad)

    def test_two_that_would_look_the_same_show_their_names(self):
        reg = {n: entry(n, **({"label": label} if label else {})) for n, label in
               {"a": "Glimmer", "b": "glimmer", "c": "Nano", "nano": "", "d": "Qwen"}.items()}
        self.assertEqual(display_names(reg), {"a": "Glimmer (a)", "b": "glimmer (b)", "c": "Nano (c)", "d": "Qwen"})


class PairingTests(Env):
    def test_the_hosts_display_names_are_written(self):
        self.rig = Rig(self, models=["glim-u", "glim"], model_labels={"glim-u": "Glimmer Uncensored", "glim": "Glimmer"})
        _res, key, main = self.pair_and_register()
        reg = load_registry(self.models)
        self.assertEqual((main.model, main.label), ("glim-u", "Glimmer Uncensored"))
        self.assertEqual({e.model: e.label for e in reg.values()}, {"glim-u": "Glimmer Uncensored", "glim": "Glimmer"})
        self.assertNotIn("Glimmer", key)  # the key is made from the model's name, never from the label

    def test_one_name_with_a_label_and_a_second_without(self):
        self.rig = Rig(self, models=["a", "b"], model_labels={"a": "The A"})
        _res, key, main = self.pair_and_register(name="mine")
        self.assertEqual((key, main.label), ("mine", "The A"))
        self.assertNotIn("label", raw_entry(self.models, client._model_key("TESTBOX", "b")))

    def test_a_host_without_labels_writes_none(self):
        _res, key, main = self.pair_and_register()
        self.assertEqual(main.label, "")
        self.assertNotIn("label", raw_entry(self.models, key))

    def test_the_app_shares_its_own_entrys_label(self):
        for raw, want in (({"label": "Big One"}, [{"name": "srv", "label": "Big One"}]), ({}, [])):
            with self.subTest(raw=raw):
                e = _parse_entry("m", {"base_url": self.rig.stub.url + "/v1", "model": "srv", **raw})
                host = ShareHost(Path(tempfile.mkdtemp(dir=self.ctmp.name)))
                (_a, port), = host.start(e, label="BOX", binds=["127.0.0.1"], port=0, wake_start=[], wake_stop=[], idle_minutes=0)
                self.addCleanup(host.stop)
                res = client_pair("127.0.0.1", port, host.service.pairing.show_code(), "PC")
                self.assertEqual(res.models, want)


class ApiTests(GuiCase):
    def view(self, name):
        return next(e for e in self.c.get("/api/models")[2]["entries"] if e["name"] == name)

    def put(self, name, **changes):
        keep = ("base_url", "protocol", "tool_mode", "model", "timeout", "max_tokens", "label")
        return self.c.put(f"/api/models/{name}", {**{k: v for k, v in self.view(name).items() if k in keep}, **changes})

    def test_the_editor_sets_changes_and_clears_it(self):
        self.assertEqual((self.view("other")["label"], self.state()["model_labels"]), ("", {}))
        self.assertEqual(self.put("other", label=" Second ")[0], 200)
        self.assertEqual((self.view("other")["label"], self.state()["model_labels"]), ("Second", {"other": "Second"}))
        self.assertEqual(self.c.post("/api/model", {"name": "other"})[0], 200)
        st = self.state()
        self.assertEqual((st["model"], st["next_model"]["name"]), ("other", "other"))  # the name is still the key
        self.assertEqual(self.c.post("/api/model", {"name": "Second"})[0], 400)
        self.assertEqual(self.put("other", label="")[0], 200)
        self.assertNotIn("label", raw_entry(self.models, "other"))

    def test_a_bad_label_is_refused_and_the_list_is_kept(self):
        before = self.models.read_text(encoding="utf-8")
        for bad in ("x" * 61, "two\nlines", 5):
            status, _h, body = self.put("other", label=bad)
            self.assertEqual(status, 400, bad)
            self.assertIn("label", body["error"])
        self.assertEqual(self.models.read_text(encoding="utf-8"), before)

    def test_the_question_before_a_backup_becomes_the_main_model_uses_it(self):
        info = mainmodel.confirm_info(entry("k", label="Kay"), {"k"}, None)
        self.assertTrue(info["message"].startswith("Make Kay your main model?"))
        self.assertTrue(mainmodel.confirm_info(entry("k"), {"k"}, None)["message"].startswith("Make k your main model?"))


class TerminalTests(unittest.TestCase):
    def tui(self, arg):
        from trigami.tui.app import TrigamiTui
        notes = []
        snap = {"models": [{"name": "box-glim", "remote": True}, {"name": "plain"}], "model": "plain", "model_labels": {"box-glim": "Glimmer"}}
        me = SimpleNamespace(notes=notes, note=lambda t, k="note": notes.append(t), refresh_status=lambda: None, run_worker=lambda *a, **k: None,
                             backend=SimpleNamespace(snapshot=lambda: snap, running=False, asked=[]))
        me.backend.api = lambda m, p, b: me.backend.asked.append(b) or {"ok": True}
        TrigamiTui._cmd_model(me, arg)
        return me

    def test_the_list_shows_it_and_both_names_switch(self):
        listing = self.tui("").notes[0]
        self.assertIn("Glimmer   [on another computer]", listing)
        self.assertIn("● plain", listing)
        for arg in ("glimmer", "Glimmer", "box-glim", "BOX-GLIM"):
            me = self.tui(arg)
            self.assertEqual(me.backend.asked, [{"name": "box-glim"}], arg)
            self.assertEqual(me.notes, ["Model for the next task: Glimmer"])
        self.assertIn("Known: Glimmer, plain", self.tui("nope").notes[0])


class PageTests(unittest.TestCase):
    def test_the_page_code(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "build121_labels.test.js")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
