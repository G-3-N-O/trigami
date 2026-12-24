"""Build 121 (2.2.0): what a security review of the shared models asked for (the holds of a computer that is removed are in
test_share_ui.py). Local only: a stub engine and a listener on 127.0.0.1."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami.registry import RegistryError, _parse_entry, clean_label, load_registry
from trigami.share import client
from trigami.ui.store import ApiError, read_raw_registry, write_registry

from .share_harness import Rig
from .test_build121_switch import engine_wake
from .test_share_client import Env
from .ui_harness import GuiCase

URL = "http://127.0.0.1:1/v1"
ROCKET, LONE = "Rocket \U0001f680", "half \ud83d"


class ModelsFileTests(unittest.TestCase):
    """1: an emoji in a display name must not make the whole file unreadable."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "models.toml"

    def test_every_kind_of_character_is_read_back_as_it_was(self):
        for text in (ROCKET, "Glimmer é \u4e2d", 'a "quote" and \\ back', "tab\there", "\x7f", "line\nbreak"):
            with self.subTest(text=text):
                data = {"models": {"m": {"base_url": URL, "system_prompt": text, "wake_start": ["engine", text]}}}
                write_registry(self.path, data, allow_invalid=True)
                self.assertEqual(read_raw_registry(self.path), data)
                self.assertTrue(self.path.read_text(encoding="utf-8").isascii())

    def test_the_policy_file_writer_handles_an_emoji_too(self):
        import tomllib
        from trigami.config import Settings, dump_toml, toml_text
        self.assertEqual(tomllib.loads("v = " + toml_text("a\U0001f680\u00e9\"\\b"))["v"], "a\U0001f680\u00e9\"\\b")
        self.assertIn("\\U0001f680", toml_text(ROCKET))
        text = dump_toml(Settings(private_words=(ROCKET,)))
        self.assertEqual(tomllib.loads(text)["private_words"], [ROCKET])

    def test_a_label_with_an_emoji(self):
        write_registry(self.path, {"models": {"m": {"base_url": URL, "label": ROCKET}, "n\U0001f680": {"base_url": URL}}}, allow_invalid=True)
        self.assertEqual(list(read_raw_registry(self.path)["models"]), ["m", "n\U0001f680"])
        write_registry(self.path, {"models": {"m": {"base_url": URL, "label": ROCKET}}})
        self.assertEqual(load_registry(self.path)["m"].label, ROCKET)

    def test_a_file_that_cannot_be_read_back_is_never_saved(self):
        write_registry(self.path, {"models": {"m": {"base_url": URL}}})
        before = self.path.read_bytes()
        for allow_invalid in (False, True):  # True: how a model is deleted from a list with a problem
            with self.subTest(allow_invalid=allow_invalid), self.assertRaises(ApiError) as e:
                write_registry(self.path, {"models": {"m": {"base_url": URL, "model": LONE}}}, allow_invalid=allow_invalid)
            self.assertEqual(e.exception.status, 400)
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual([p.name for p in self.path.parent.glob(".*tmp*")], [])


class PairingKeyTests(Env):
    """2: two names of one host never share a key; 3 is in test_build121_share.py."""

    def models_after(self, names, name=None):
        self.rig = Rig(self, models=names)
        _res, key, main = self.pair_and_register(name=name)
        self.assertEqual(main.model, names[0])  # the default is never replaced
        return key, {n: e.model for n, e in load_registry(self.models).items()}

    def test_names_that_differ_in_punctuation(self):
        key, got = self.models_after(["glim 8", "glim/8", "glim-8"])
        self.assertEqual((key, got), ("TESTBOX-glim-8", {"TESTBOX-glim-8": "glim 8", "TESTBOX-glim-8-2": "glim/8", "TESTBOX-glim-8-3": "glim-8"}))

    def test_names_that_are_the_same_after_64_characters(self):
        names = ["x" * 70 + end for end in "abc"]
        _key, got = self.models_after(names)
        self.assertEqual(sorted(got.values()), names)
        self.assertEqual({len(k) for k in got}, {64})

    def test_a_chosen_name_that_is_a_made_one(self):
        key, got = self.models_after(["base", "plus"], name="TESTBOX-plus")
        self.assertEqual((key, got), ("TESTBOX-plus", {"TESTBOX-plus": "base", "TESTBOX-plus-2": "plus"}))

    def test_the_number_never_meets_a_taken_one(self):
        self.assertEqual(client._free_key("a", {"a", "a-2", "b"}), "a-3")
        self.assertEqual(client._free_key("a", set()), "a")
        long = "x" * 64
        self.assertEqual(client._free_key(long, {long, "x" * 62 + "-2"}), "x" * 62 + "-3")


class StopTests(unittest.TestCase):
    """4: a hold counts while this host's engine is loaded and was started by it."""

    def test_a_hold_on_a_model_that_is_not_loaded_is_not_busy(self):
        w = engine_wake()
        w.hold()
        self.assertTrue(w.stop_now())
        self.assertEqual(w.held, 1)  # the run goes on, and its next request loads the model

    def test_nor_on_one_that_died(self):
        w = engine_wake()
        w.begin()
        w.end()
        w.hold()
        w._proc = SimpleNamespace(poll=lambda: 1, terminate=lambda: None)
        w.eng.up = False
        self.assertTrue(w.stop_now())

    def test_nor_on_an_engine_that_someone_else_started(self):
        w = engine_wake()
        w.eng.up = True
        w.hold()
        self.assertTrue(w.stop_now())  # nothing of ours to free, as before
        self.assertTrue(w.eng.up)

    def test_a_loaded_one_is_kept(self):
        for proc in (SimpleNamespace(poll=lambda: None), SimpleNamespace(poll=lambda: 0), None):  # the start command may be a script that ended
            with self.subTest(proc=proc):
                w = engine_wake()
                w.begin()
                w.end()
                w.hold()
                w._proc = proc
                self.assertFalse(w.stop_now())
                self.assertTrue(w.eng.up)

    def test_a_model_that_is_loading_for_a_held_run_is_kept(self):
        """Asked at each step of the load: once the start command runs (it does not answer yet), and right after it answers."""
        for answers in (False, True):
            with self.subTest(answers=answers):
                gate, asked = threading.Event(), threading.Event()

                def sleep(_s):
                    asked.set()
                    gate.wait(10)
                    w.eng.up = True
                w = engine_wake(sleep=sleep)
                spawn = w._spawn

                def slow(argv):
                    p = spawn(argv)
                    w.eng.up = False
                    return p
                w._spawn = slow
                w.hold()
                t = threading.Thread(target=w.begin, daemon=True)
                t.start()
                self.assertTrue(asked.wait(10))
                if answers:
                    w.eng.up = True
                got = []
                s = threading.Thread(target=lambda: got.append(w.stop_now()), daemon=True)
                s.start()  # it waits for the one who loads
                gate.set()
                t.join(10)
                s.join(10)
                self.assertEqual((got, w.eng.up), ([False], True))
                w.end()


class UnseenLabelTests(unittest.TestCase):
    """6: a name nobody can see, or one that looks like another, is no display name."""

    def test_invisible_and_filler_characters(self):
        for c in "\u200b\u200c\u200d\u2060\ufeff\u00ad\u034f\u115f\u1160\u17b4\u180b\u180e\u2800\u3164\uffa0\ufe0e\U0001d159\U000e0100\U000e0041\ud83d":
            with self.subTest(c=f"U+{ord(c):04X}"):
                self.assertEqual(clean_label(f"Glim{c}mer"), "")
                self.assertEqual(clean_label(c * 3), "")
                with self.assertRaises(RegistryError):
                    _parse_entry("m", {"base_url": URL, "label": f"Glimmer{c}"})

    def test_emoji_with_the_picture_selector_are_fine(self):
        for text in ("Cloud \u2601\ufe0f", "\u2764\ufe0f Heart", "Sun \u2600\ufe0f 8B"):
            self.assertEqual(clean_label(text), text)

    def test_a_bad_label_in_the_file_costs_no_model(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "models.toml"
            path.write_text(f'[models.a]\nbase_url = "{URL}"\nlabel = "Glim\\u200bmer"\n\n[models.b]\nbase_url = "{URL}"\nlabel = "Fine"\n', encoding="utf-8")
            reg = load_registry(path)
            self.assertEqual((sorted(reg), reg["a"].label, reg["b"].label), (["a", "b"], "", "Fine"))
            with self.assertRaises(RegistryError):
                load_registry(path, strict=True)
            with self.assertRaises(ApiError) as caught:  # the edit form still refuses it, saying why
                write_registry(path, read_raw_registry(path))
            self.assertIn("label", str(caught.exception))

    def test_ordinary_names_in_any_language_stay(self):
        for text in ("Glimmer Uncensored", "Gl\u00edmmer", "\u4e2d\u6587 8B", "\ud55c\uad6d\uc5b4", "\u0627\u0644\u0639\u0631\u0628\u064a\u0629", ROCKET):
            self.assertEqual(clean_label(text), text)


class WhereTests(GuiCase):
    """6: the page is told which computer a paired model runs on."""

    def test_the_state_names_the_computer(self):
        client.client_store(self.home).save("pcbox", {"name": "PCBOX", "address": "127.0.0.1", "port": 1, "cert_pem": "", "fingerprint": ""}, "")
        data = read_raw_registry(self.models)
        data["models"]["far"] = {"base_url": "https://127.0.0.1:1/v1", "pair": "pcbox"}
        data["models"]["lost"] = {"base_url": "https://127.0.0.1:1/v1", "pair": "forgotten"}
        write_registry(self.models, data)
        got = {m["name"]: m.get("computer") for m in self.state()["models"]}
        self.assertEqual(got, {"stub": None, "other": None, "far": "PCBOX", "lost": ""})
        shown = {m["name"]: m.get("pair_name") for m in self.c.get("/api/models")[2]["entries"]}
        self.assertEqual((shown["far"], shown["lost"]), ("PCBOX", ""))


if __name__ == "__main__":
    unittest.main()
