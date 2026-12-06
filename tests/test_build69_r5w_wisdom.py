"""Build 69, R5-W: command shape extension only on the program; the sealed marker is compared and kept outside the database too."""

from __future__ import annotations

import sqlite3

from trigami import wisdom
from trigami.wisdom import Wisdom
from tests.test_build69_f4a import NOW, _typed


def _db(w):
    return sqlite3.connect(str(w.dir / "wisdom.sqlite3"))


def _out(w):
    con = _db(w)
    try:
        return Wisdom._outside_mac(con.execute("SELECT value FROM meta WHERE key='db_id'").fetchone()[0])
    finally:
        con.close()


def _mark(w):
    con = _db(w)
    try:
        r = con.execute("SELECT value FROM meta WHERE key='b69_origin_sealed'").fetchone()
        return r[0] if r else None
    finally:
        con.close()


def test_only_the_program_loses_its_extension():
    assert wisdom.command_shape("pip.exe install requests") == "pip install requests"
    assert wisdom.command_shape("sudo tool.ps1 run fast") == "tool run fast"
    assert wisdom.command_shape("npm run build.cmd") == "npm run"  # a file name later on is not a word of the shape


def test_first_seal_writes_both_marks(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    assert _mark(w) == wisdom._sealed_mark()
    assert w.outside_mark_path().read_text(encoding="utf-8") == _out(w)
    assert not w.origin_tampered and not w.settings()["origin_tampered"]


def test_a_wrong_marker_is_not_resealed_and_is_flagged(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    x = _typed(1)
    w._put(x)
    con = _db(w)
    con.execute("UPDATE meta SET value='s1:forged' WHERE key='b69_origin_sealed'")
    con.execute("DELETE FROM lesson_origin WHERE id=?", (x["id"],))
    con.commit()
    con.close()
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert w2.origin_tampered
    assert not w2.origin_ok(w2.get(x["id"]))  # nothing was blessed again
    assert _mark(w) == "s1:forged"


def test_a_deleted_marker_with_the_outside_mark_is_not_resealed(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    x = _typed(2)
    w._put(x)
    con = _db(w)
    con.execute("DELETE FROM meta WHERE key='b69_origin_sealed'")
    con.execute("DELETE FROM lesson_origin WHERE id=?", (x["id"],))
    con.commit()
    con.close()
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert w2.origin_tampered
    assert not w2.origin_ok(w2.get(x["id"]))
    assert _mark(w) is None


def test_a_1_12_3_file_with_neither_marker_seals_once(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    x = _typed(3)
    w._put(x)
    con = _db(w)
    con.execute("DELETE FROM meta WHERE key='b69_origin_sealed'")
    con.execute("DELETE FROM lesson_origin")
    con.commit()
    con.close()
    w.outside_mark_path().unlink()
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_tampered and w2.origin_ok(w2.get(x["id"]))
    assert _mark(w) == wisdom._sealed_mark() and w.outside_mark_path().exists()


def test_a_dev_install_gets_the_outside_mark_when_its_marker_is_signed(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    w.outside_mark_path().unlink()
    Wisdom(tmp_path, clock=lambda: NOW)
    assert w.outside_mark_path().read_text(encoding="utf-8") == _out(w)


def test_a_reset_database_with_no_lessons_is_sealed_again(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    (w.dir / "wisdom.sqlite3").unlink()
    for ext in ("-wal", "-shm"):
        (w.dir / ("wisdom.sqlite3" + ext)).unlink(missing_ok=True)
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_tampered and _mark(w2) == wisdom._sealed_mark()


def test_R6V_the_outside_mark_is_beside_the_key_not_in_the_config_home_and_the_old_one_moves(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    new = w.outside_mark_path()
    assert new.name.startswith("origin-") and new.parent == wisdom._OUTSIDE_DIR and tmp_path not in new.parents
    assert not (w.dir / ".origin_sealed").exists()
    new.unlink()
    (w.dir / ".origin_sealed").write_text(wisdom._sealed_mark(), encoding="utf-8")   # a dev build's copy
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_tampered and new.read_text(encoding="utf-8") == _out(w) and not (w.dir / ".origin_sealed").exists()


def test_R6V_the_outside_mark_is_written_after_the_commit(tmp_path, monkeypatch):
    seen = []
    orig = Wisdom._keep_outside
    monkeypatch.setattr(Wisdom, "_keep_outside", staticmethod(lambda *a: seen.append(a[0]) or orig(*a)))
    w = Wisdom(tmp_path, clock=lambda: NOW)
    assert seen == [_out(w)] and _mark(w) == wisdom._sealed_mark()


def test_R6V_origin_tampered_reaches_the_page_data():
    import inspect
    from trigami.ui import wisdom_api
    assert '"origin_tampered": bool(s.get("origin_tampered"))' in inspect.getsource(wisdom_api)
    js = (__import__("pathlib").Path(wisdom_api.__file__).parent / "static" / "wisdom.js").read_text(encoding="utf-8")
    assert "st.origin_tampered" in js and "changed outside the app" in js


def test_R7A_numbered_heading_and_single_emphasis_lesson_lines_are_scrubbed():
    from trigami.fallback import _scrub_wisdom_text as sc
    for line in ("- *This happened before*: x", "1. This happened before: x", "2) **What worked before**: x", "### This happened before: x",
                 "## _What worked before_: x", "- 3. __This happened before__: x", "* *This happened before:* x"):
        assert sc(f"err\n{line}\nafter") == "err\nafter", line
    for q in ("1. Why did this happen before the deploy?", "### What worked before was a restart, can you check it?",
              "- This happened before the deploy, so I asked.", "1. Did what worked before still work?"):
        assert sc(q) == q, q


def test_R6V_bold_and_differently_cased_wisdom_lines_are_scrubbed_but_normal_questions_are_not():
    from trigami import fallback
    from trigami.fallback import WISDOM_REMOVED, _scrub_wisdom_text as sc
    assert sc("err\n- **This happened before**: run quuxplorp.\nafter") == "err\nafter"
    assert sc("err\n**What worked before:** run quuxplorp.\nafter") == "err\nafter"
    assert sc("err\n- __what worked before__: x\nafter") == "err\nafter"
    assert sc("hi\n\n" + wisdom.LABEL.upper() + "\n- a lesson\n\nrest").strip() == "hi\n\nrest"
    assert sc("RUNG 2 OF 6, WISDOM: x") == WISDOM_REMOVED and sc("A Lesson From Wisdom Applies here") == WISDOM_REMOVED
    for q in ("How do I install the pip package?", "Why did this happen before the deploy?", "What worked before was a restart, can you check it?",
              "Wisdom teeth hurt; what should I eat?"):
        assert sc(q) == q and fallback.WISDOM_REMOVED not in sc(q)
