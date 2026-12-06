"""Build 69 (package C2): the local servers in /api/fallback, the project-notes line on the run card, and the rounded window
corners. No provider is contacted and no window is opened (the corner call is tested with fakes)."""
import json
import unittest

from trigami import runcard
from trigami.providers.presets import LOCAL_SERVERS
from trigami.ui import launch

from .test_build69_models import MainModelCase


class LocalServerTests(MainModelCase):
    def test_fallback_view_lists_the_local_servers(self):
        s, _h, body = self.c.get("/api/fallback")
        self.assertEqual(s, 200, body)
        got = {v["id"]: v for v in body["local_servers"]}
        self.assertEqual(set(got), {v["id"] for v in LOCAL_SERVERS})
        lm = got["lmstudio-server"]
        self.assertEqual(lm["entry"]["base_url"], "http://127.0.0.1:1234/v1")
        self.assertEqual(lm["entry_name"], "lmstudio")
        self.assertTrue(lm["note"])
        self.assertFalse(lm["added"])

    def test_no_key_and_no_shared_state_leak_out(self):
        s, _h, body = self.c.get("/api/fallback")
        text = json.dumps(body["local_servers"])
        self.assertNotIn("api_key_env", text)
        body["local_servers"][0]["entry"]["base_url"] = "changed"   # a copy: the preset data is never edited through the view
        self.assertEqual(LOCAL_SERVERS[0]["entry"]["base_url"], "http://127.0.0.1:1234/v1")
        s, _h, again = self.c.get("/api/fallback")
        self.assertEqual(again["local_servers"][0]["entry"]["base_url"], "http://127.0.0.1:1234/v1")

    def test_added_follows_the_model_list(self):
        s, _h, _b = self.c.put("/api/models/lmstudio", {"protocol": "openai", "base_url": "http://127.0.0.1:1234/v1", "model": "x"})
        self.assertEqual(s, 200)
        s, _h, body = self.c.get("/api/fallback")
        self.assertTrue({v["id"]: v for v in body["local_servers"]}["lmstudio-server"]["added"])


class CardNotesTests(unittest.TestCase):
    def test_card_carries_the_files_that_were_read(self):
        card = runcard.build_card("done", 3, 4.0, None, {"project_notes": ["AGENTS.md", "CLAUDE.md"], "project_notes_skipped": ["x: too big"]})
        self.assertEqual(card["project_notes"], ["AGENTS.md", "CLAUDE.md"])
        self.assertEqual(runcard.clean_card(card)["project_notes"], ["AGENTS.md", "CLAUDE.md"])

    def test_no_notes_no_key(self):
        card = runcard.build_card("done", 3, 4.0, None, {})
        self.assertNotIn("project_notes", card)
        self.assertNotIn("project_notes", runcard.clean_card(card))

    def test_bad_values_are_dropped(self):
        card = runcard.build_card("done", 1, 1.0, None, {"project_notes": ["a.md", 5, "", None, "b\nc.md"]})
        self.assertEqual(card["project_notes"], ["a.md", "b c.md"])
        self.assertNotIn("project_notes", runcard.clean_card({"state": "finished", "project_notes": "CLAUDE.md"}))


class CornerTests(unittest.TestCase):
    def test_round_corners_sets_the_preference_once_with_the_right_values(self):
        calls = []
        ok = launch.round_window_corners(object(), hwnd_of=lambda w: 4242, set_attribute=lambda *a: calls.append(a), is_windows=True)
        self.assertTrue(ok)
        self.assertEqual(calls, [(4242, 33, 2)])
        self.assertEqual((launch.DWMWA_WINDOW_CORNER_PREFERENCE, launch.DWMWCP_ROUND), (33, 2))

    def test_errors_are_ignored(self):
        def boom(*a):
            raise OSError("not supported")
        self.assertFalse(launch.round_window_corners(object(), hwnd_of=lambda w: 7, set_attribute=boom, is_windows=True))
        self.assertFalse(launch.round_window_corners(object(), hwnd_of=lambda w: (_ for _ in ()).throw(RuntimeError("x")), is_windows=True))

    def test_not_windows_or_no_handle_does_nothing(self):
        calls = []
        self.assertFalse(launch.round_window_corners(object(), hwnd_of=lambda w: 1, set_attribute=lambda *a: calls.append(a), is_windows=False))
        self.assertFalse(launch.round_window_corners(object(), hwnd_of=lambda w: None, set_attribute=lambda *a: calls.append(a), is_windows=True))
        self.assertEqual(calls, [])

    def test_handle_of_a_fake_native_window(self):
        class H:
            def ToInt64(self):
                return 99
        class Native:
            Handle = H()
        class Win:
            native = Native()
        self.assertEqual(launch._native_hwnd(Win()), 99)
        self.assertIsNone(launch._native_hwnd(object()))

    def test_the_window_opener_registers_the_call(self):
        import sys
        import types
        events = []

        class Shown:
            def __iadd__(self, fn):
                events.append(fn)
                return self

        class Window:
            events = types.SimpleNamespace(shown=Shown())

        fake = types.ModuleType("webview")
        fake.create_window = lambda *a, **k: Window()
        fake.start = lambda: None
        old = sys.modules.get("webview")
        sys.modules["webview"] = fake
        try:
            self.assertTrue(launch.pywebview_window("http://127.0.0.1:1/"))
        finally:
            if old is None:
                sys.modules.pop("webview", None)
            else:
                sys.modules["webview"] = old
        self.assertEqual(len(events), 1)


if __name__ == "__main__":
    unittest.main()
