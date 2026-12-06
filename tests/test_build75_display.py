"""Build 75, item 160: the machines notice is a neutral note, and "Used a lesson" lines are cut at a word break with an ellipsis."""
from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami import session as S
from trigami.wisdom import _short

ROOT = Path(__file__).resolve().parent.parent


class _Remote:
    def __init__(self, hosts):
        self._hosts = hosts

    def snapshot(self):
        return SimpleNamespace(hosts=self._hosts, warnings=[])

    def specs_for(self, hosts):
        return {}


class _Policy:
    def register_remote(self, hosts):
        pass


class MachinesNoticeTests(unittest.TestCase):
    def _warnings(self, hosts):
        tb = SimpleNamespace(specs={})
        return S._attach_remote(_Remote(hosts), _Policy(), tb, ())

    def test_wording_is_a_plain_note(self):
        hosts = {"zed": SimpleNamespace(confirm="allow"), "alpha": SimpleNamespace(confirm="allow"),
                 "ask": SimpleNamespace(confirm="ask")}
        w = self._warnings(hosts)
        self.assertEqual(w, ("Note: commands on these machines run without asking first: alpha, zed (set on the Machines page).",))

    def test_no_notice_when_every_machine_asks(self):
        self.assertEqual(self._warnings({"a": SimpleNamespace(confirm="ask")}), ())

    def test_web_ui_shows_it_as_a_note_not_a_warning(self):
        js = (ROOT / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("Machines: Note:", js)
        self.assertLess(js.index("Machines: Note:"), js.index('addMsg("system warn"'))

    def test_tui_shows_it_as_a_note(self):
        from trigami.tui.app import TrigamiTui as T  # noqa: N814
        seen = []
        stub = SimpleNamespace(note=lambda msg, kind="note": seen.append((kind, msg)), advanced=False)
        T._ag_warning(stub, {"message": "Machines: Note: commands on these machines run without asking first: a (set on the Machines page)."})
        T._ag_warning(stub, {"message": "Machines: network machines: boom"})
        self.assertEqual([k for k, _ in seen], ["note", "warn"])


class ShortTests(unittest.TestCase):
    def test_fitting_text_is_unchanged(self):
        self.assertEqual(_short("a short one", 110), "a short one")
        self.assertEqual(_short("x" * 110, 110), "x" * 110)

    def test_cut_at_a_word_break_with_ellipsis_within_limit(self):
        text = " ".join(["lesson"] * 40)
        out = _short(text, 110)
        self.assertTrue(out.endswith("…"))
        self.assertLessEqual(len(out), 110)
        self.assertEqual(out[:-1].split(), ["lesson"] * len(out[:-1].split()))  # no partial word

    def test_cut_landing_on_a_space(self):
        out = _short("abcd efgh ijkl", 10)  # window is "abcd efgh "
        self.assertEqual(out, "abcd efgh…")
        self.assertLessEqual(len(out), 10)

    def test_one_long_word_is_hard_cut(self):
        out = _short("y" * 300, 110)
        self.assertEqual(out, "y" * 109 + "…")
        self.assertEqual(len(out), 110)

    def test_trailing_punctuation_before_the_mark_is_dropped(self):
        self.assertEqual(_short("one two, three four five six", 14), "one two…")

    def test_used_a_lesson_line(self):
        from trigami import wisdom
        line = "Remembered from an earlier task: " + _short("word " * 60, 110)
        self.assertTrue(line.endswith("word…"))
        self.assertTrue(hasattr(wisdom, "_short"))


if __name__ == "__main__":
    unittest.main()
