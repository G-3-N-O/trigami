"""Build 70 item E: cheap security Lows (NEXT_BUILD items 93, 95, 96)."""
import builtins
import os
import time
from types import SimpleNamespace

import pytest

from trigami import fallback, memory_db, wisdom
from trigami.policy import Policy
from trigami.tools import Toolbox
from trigami.ui import runner as runner_mod
from trigami.ui.runner import Runner


def _rig(tmp_path, turns):
    fake = SimpleNamespace(app=SimpleNamespace(chats=SimpleNamespace(record={"id": "c", "turns": turns}), _eyes_cloud_ok=False), chat_record=None)
    tb = Toolbox(tmp_path)
    tb.desktop_provider = SimpleNamespace()
    return fake, SimpleNamespace(toolbox=tb, policy=Policy(tmp_path))


def test_import_failure_in_the_screen_chat_check_fails_closed(tmp_path, monkeypatch):
    fake, s = _rig(tmp_path, [{"task": "t", "final": "f", "desktop": True}])
    real = builtins.__import__

    def boom(name, globals=None, locals=None, fromlist=(), level=0):
        if name.endswith("eyes") or name.endswith("eyes.model") or (fromlist and "model" in fromlist and level and name == "eyes"):
            raise ImportError("broken")
        return real(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", boom)
    # a cloud main model is refused (cloud-ness cannot be told, so it counts as cloud) ...
    with pytest.raises(runner_mod._ScreenChatRefused):
        Runner._apply_chat_desktop_read(fake, s, object())
    # ... and the run is marked as a screen read either way
    assert s.toolbox.desktop_read is True
    assert "this computer's screen" in s.policy.ext_read_hosts


def test_a_broken_chat_record_lookup_fails_closed_without_a_model_entry(tmp_path):
    fake, s = _rig(tmp_path, [])
    fake.app.chats = None  # reading the record raises
    Runner._apply_chat_desktop_read(fake, s, None)
    assert s.toolbox.desktop_read is True
    assert "this computer's screen" in s.policy.ext_read_hosts


def test_backfill_skips_desktop_turns(tmp_path, monkeypatch):
    from trigami.history import HistoryStore
    store = HistoryStore(tmp_path)
    rec = {"id": "chat1", "workspace": "", "updated": time.time(),
           "turns": [{"task": "plainword", "final": "plainanswer"}, {"task": "screenword", "final": "screenanswer", "desktop": True}]}
    monkeypatch.setattr(HistoryStore, "load", lambda self, stem: rec)
    store.dir.mkdir(parents=True, exist_ok=True)
    (store.dir / "chat1.json").write_text("{}", encoding="utf-8")
    seen = []
    monkeypatch.setattr(memory_db, "_upsert_turn", lambda con, cid, i, *a, **k: seen.append(i))
    import sqlite3
    con = sqlite3.connect(str(tmp_path / "m.db"), isolation_level=None)
    con.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    monkeypatch.setattr(memory_db, "_meta", lambda c, k: None)
    monkeypatch.setattr(memory_db, "_set_meta", lambda c, k, v: None)
    monkeypatch.setattr(memory_db, "_project_settings", lambda r, h: SimpleNamespace(private_mode=False, private_words=()))
    memory_db._backfill(con, tmp_path)
    assert seen == [0]


@pytest.mark.parametrize("line", [
    "+ This happened before: x secret",
    "> > This happened before: x secret",
    "1. - This happened before: x secret",
    "- 1. What worked before: x secret",
    "This happened before： x secret",
    "- **What worked before**： x secret",
    "> - + What worked before: x secret",
])
def test_scrubber_catches_more_lesson_line_forms(line):
    out = fallback._scrub_wisdom_text("keep this\n" + line + "\nand this")
    assert "secret" not in out and "keep this" in out and "and this" in out


def test_scrubber_leaves_ordinary_text():
    t = "This happened afterwards: fine\n- a plain bullet"
    assert fallback._scrub_wisdom_text(t) == t


def test_a_linked_lessons_folder_reports_origin_redirected(tmp_path, monkeypatch):
    # (a real junction is covered by test_build69_r7a_origin; here the link check is forced so the test does not depend on mklink)
    monkeypatch.setattr(wisdom, "_OUTSIDE_DIR", tmp_path / "outside")
    monkeypatch.setattr(wisdom.Wisdom, "_redirected", lambda self: True)
    w = wisdom.Wisdom(tmp_path / "home")
    w._seal_existing_once()
    st = w.settings()
    assert st["origin_tampered"] is True and st["origin_redirected"] is True
    assert not w.outside_mark_path().exists()  # still never sealed
    from trigami.ui import wisdom_api
    assert "origin_redirected" in open(wisdom_api.__file__, encoding="utf-8").read()
    js = os.path.join(os.path.dirname(wisdom_api.__file__), "static", "wisdom.js")
    assert "does not seal lessons there" in open(js, encoding="utf-8").read()


def test_a_plain_folder_is_not_redirected(tmp_path, monkeypatch):
    monkeypatch.setattr(wisdom, "_OUTSIDE_DIR", tmp_path / "outside")
    st = wisdom.Wisdom(tmp_path / "home").settings()
    assert st["origin_redirected"] is False
