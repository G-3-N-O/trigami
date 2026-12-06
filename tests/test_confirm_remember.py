"""The approval card's "Don't ask again for this rule during this run" and "Allow all for this run", the
path-like token rule that stopped firing on format strings, and the Braveheart-reset notice."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from trigami.guard import _pathlike
from trigami.ui.broker import ConfirmBroker


class _Stage:
    """Runs the broker's ask on a thread and answers it from the test."""

    def __init__(self):
        self.published = []
        self.broker = ConfirmBroker(lambda kind, payload: self.published.append((kind, payload)), timeout_s=5.0)

    def ask(self, rule: str, tool: str = "shell"):
        out = {}

        def go():
            out["ok"] = self.broker._ask("run1", lambda: False, tool, "cmd", "why", rule, False, None)
        t = threading.Thread(target=go)
        t.start()
        return t, out

    def last_card(self):
        cards = [p for k, p in self.published if k == "confirm"]
        return cards[-1] if cards else None


class RememberRuleTests(unittest.TestCase):
    def test_a_remembered_rule_is_not_asked_again_in_the_same_run(self):
        # Launch 2.0 (S8): an unlocked rule; a locked card (locked.*) is never remembered (tests/test_launch_injection_gap.py).
        st = _Stage()
        t, out = st.ask("shell.not_allowlisted")
        for _ in range(200):
            if st.last_card():
                break
            threading.Event().wait(0.01)
        st.broker.answer(st.last_card()["id"], True, remember_rule=True)
        t.join(5)
        self.assertTrue(out["ok"])
        cards_before = len([1 for k, _p in st.published if k == "confirm"])
        t2, out2 = st.ask("shell.not_allowlisted")
        t2.join(5)
        self.assertTrue(out2["ok"])
        self.assertEqual(len([1 for k, _p in st.published if k == "confirm"]), cards_before)  # no new card
        # Another rule still asks.
        t3, out3 = st.ask("shell.ask_mode")
        for _ in range(200):
            if len([1 for k, _p in st.published if k == "confirm"]) > cards_before:
                break
            threading.Event().wait(0.01)
        st.broker.answer(st.last_card()["id"], False)
        t3.join(5)
        self.assertFalse(out3["ok"])
        # A new run asks again.
        st.broker.reset_run()
        t4, out4 = st.ask("shell.not_allowlisted")
        for _ in range(200):
            if len([1 for k, _p in st.published if k == "confirm"]) > cards_before + 1:
                break
            threading.Event().wait(0.01)
        st.broker.answer(st.last_card()["id"], False)
        t4.join(5)
        self.assertFalse(out4["ok"])

    def test_allow_all_for_this_run_answers_every_later_card_yes(self):
        st = _Stage()
        t, out = st.ask("shell.ask_mode")
        for _ in range(200):
            if st.last_card():
                break
            threading.Event().wait(0.01)
        st.broker.answer(st.last_card()["id"], True, allow_all_run=True)
        t.join(5)
        self.assertTrue(out["ok"])
        n = len([1 for k, _p in st.published if k == "confirm"])
        t2, out2 = st.ask("file.overwrite", tool="write_file")  # launch 2.0 (S8): allow-all answers unlocked cards only, never a locked.* one
        t2.join(5)
        self.assertTrue(out2["ok"])
        self.assertEqual(len([1 for k, _p in st.published if k == "confirm"]), n)

    def test_a_denied_answer_remembers_nothing(self):
        st = _Stage()
        t, out = st.ask("shell.ask_mode")
        for _ in range(200):
            if st.last_card():
                break
            threading.Event().wait(0.01)
        st.broker.answer(st.last_card()["id"], False, remember_rule=True, allow_all_run=True)
        t.join(5)
        self.assertFalse(out["ok"])
        self.assertFalse(st.broker.auto_all)
        self.assertEqual(st.broker.auto_rules, set())


class PathLikeTests(unittest.TestCase):
    def test_format_strings_and_bare_names_are_not_paths(self):
        for tok in ("'{0}: {1}'", "{0}:", "12:30", "ab:cd", "$c.Replace", "Select-Object", "$i++"):
            self.assertFalse(_pathlike(tok), tok)

    def test_real_paths_are(self):
        for tok in ("C:/x", "C:" + chr(92) + "Users", "./a", "../b", "~/x", "/etc/passwd", "sub/dir", "C:", "D:", "a.txt", "$name.ps1"):
            self.assertTrue(_pathlike(tok), tok)


class BraveheartResetNoticeTests(unittest.TestCase):
    def test_flag_round_trip(self):
        from trigami.ui.state import GuiApp
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "home"
            home.mkdir()
            ws = Path(d) / "ws"
            ws.mkdir()
            app = GuiApp(home=home, models_arg=None, model=None, workspace=ws, trust_env=False, token="t" * 20)
            app.set_braveheart(True)
            self.assertTrue((home / "braveheart.on").exists())
            app.set_braveheart(False)
            self.assertFalse((home / "braveheart.on").exists())

    def test_restart_notice_clears_when_turned_on_again(self):
        """The page said both 'BRAVEHEART IS ON' and 'turned off when Trigami restarted' after a restart followed
        by turning it back on (seen 2026-11-01). Turning it on drops the stale notice and tells open pages."""
        from trigami.ui.state import BRAVEHEART_RESTART_NOTICE, GuiApp
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "home"
            home.mkdir()
            ws = Path(d) / "ws"
            ws.mkdir()
            app = GuiApp(home=home, models_arg=None, model=None, workspace=ws, trust_env=False, token="t" * 20)
            app.integrity.append("some other warning")
            app.integrity.append(BRAVEHEART_RESTART_NOTICE)
            published = []
            app.bus.publish = lambda kind, payload: published.append((kind, payload))
            app.set_braveheart(True)
            self.assertEqual(app.integrity, ["some other warning"])
            self.assertEqual(published[-1][0], "banner")
            self.assertEqual(published[-1][1]["integrity"], ["some other warning"])


if __name__ == "__main__":
    unittest.main()
