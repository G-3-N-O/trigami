"""Build 69, R7-A: the outside "origins sealed" marker is named by the lessons folder (not the database id) and signs the database id."""

from __future__ import annotations

import sqlite3

from trigami import wisdom
from trigami.wisdom import Wisdom
from tests.test_build69_f4a import NOW, _typed


def _sql(w, *stmts):
    con = sqlite3.connect(str(w.dir / "wisdom.sqlite3"))
    for st in stmts:
        con.execute(st)
    con.commit()
    con.close()


def _db_id(w):
    con = sqlite3.connect(str(w.dir / "wisdom.sqlite3"))
    try:
        return con.execute("SELECT value FROM meta WHERE key='db_id'").fetchone()[0]
    finally:
        con.close()


def _with_lesson(tmp_path, n=1):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    x = _typed(n)
    w._put(x)
    return w, x


def test_marker_name_does_not_use_the_db_id(tmp_path):
    w, _ = _with_lesson(tmp_path)
    assert _db_id(w) not in w.outside_mark_path().name


def test_changed_db_id_is_tampered(tmp_path):
    w, x = _with_lesson(tmp_path)
    _sql(w, "UPDATE meta SET value='" + "ab" * 8 + "' WHERE key='db_id'")
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert w2.origin_tampered and w2.settings()["origin_tampered"]


def test_deleted_db_id_is_tampered(tmp_path):
    w, x = _with_lesson(tmp_path)
    _sql(w, "DELETE FROM meta WHERE key='db_id'")
    assert Wisdom(tmp_path, clock=lambda: NOW).origin_tampered


def test_deleted_marker_is_tampered_and_not_resealed(tmp_path):
    w, x = _with_lesson(tmp_path)
    _sql(w, "DELETE FROM meta WHERE key='b69_origin_sealed'", f"DELETE FROM lesson_origin WHERE id='{x['id']}'")
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert w2.origin_tampered and not w2.origin_ok(w2.get(x["id"]))


def test_forged_lesson_scenario_with_db_id_and_marker_removed(tmp_path):
    w, x = _with_lesson(tmp_path)
    _sql(w, "DELETE FROM meta WHERE key='b69_origin_sealed'", "DELETE FROM meta WHERE key='db_id'", "DELETE FROM lesson_origin")
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert w2.origin_tampered and not w2.origin_ok(w2.get(x["id"]))
    w3 = Wisdom(tmp_path, clock=lambda: NOW)   # a second open does not bless it either
    assert w3.origin_tampered and not w3.origin_ok(w3.get(x["id"]))


def test_clean_upgrade_from_1_12_3_seals_once(tmp_path):
    w, x = _with_lesson(tmp_path)
    _sql(w, "DELETE FROM meta WHERE key='b69_origin_sealed'", "DELETE FROM lesson_origin")
    w.outside_mark_path().unlink()
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_tampered and w2.origin_ok(w2.get(x["id"])) and w2.outside_mark_path().exists()


def test_dev_install_marker_named_by_db_id_migrates_without_resealing(tmp_path):
    w, x = _with_lesson(tmp_path)
    dev = w.outside_mark_path().with_name(f"origin-{_db_id(w)}.sealed")
    dev.write_text(wisdom._sealed_mark(), encoding="utf-8")
    w.outside_mark_path().unlink()
    _sql(w, f"DELETE FROM lesson_origin WHERE id='{x['id']}'")
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_tampered and w2.outside_mark_path().exists() and not dev.exists()
    assert not w2.origin_ok(w2.get(x["id"]))   # nothing was blessed by the move


def test_legacy_lessons_folder_marker_migrates_once(tmp_path):
    w, x = _with_lesson(tmp_path)
    w.outside_mark_path().unlink()
    (w.dir / ".origin_sealed").write_text(wisdom._sealed_mark(), encoding="utf-8")
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_tampered and w2.outside_mark_path().exists() and not (w.dir / ".origin_sealed").exists()


# -- build 69, R8-A: the marker is named from the plain path, and a folder that is a link is never sealed
import hashlib
import os
import subprocess

import pytest


def _junction(dst, src):
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], capture_output=True, text=True)
    if r.returncode != 0 or not os.path.isdir(dst):
        pytest.skip("cannot create a junction here")


def _need_new_folders_through(link):
    """Skip when this volume refuses to create a FOLDER through a junction. Seen since build 100 on a development PC (Windows 11 build
    26300, C: drive): mkdir through a junction fails with WinError 183 ("already exists") even from cmd, while files and E:
    work. The harness code is not at fault (the same call from cmd fails), so the test is skipped there, not weakened."""
    probe = link / "t9-probe"
    try:
        os.mkdir(probe)
    except OSError as e:
        pytest.skip(f"this volume cannot create a folder through a junction ({e.__class__.__name__}: {e})")
    os.rmdir(probe)


def test_normal_path_seals_and_reopens_quietly(tmp_path):
    w, x = _with_lesson(tmp_path)
    assert not w.origin_tampered and w.origin_ok(w.get(x["id"]))
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_tampered and w2.origin_ok(w2.get(x["id"]))
    assert w2.outside_mark_path().name == "origin-" + hashlib.sha256(os.path.normcase(os.path.abspath(w.dir)).encode()).hexdigest()[:32] + ".sealed"


def test_junction_swap_with_mark_deleted_is_flagged_not_sealed(tmp_path):
    w, x = _with_lesson(tmp_path)
    name = w.outside_mark_path().name
    os.rename(w.dir, tmp_path / "lessons_x")
    _junction(tmp_path / "lessons", tmp_path / "lessons_x")
    con = sqlite3.connect(str(tmp_path / "lessons_x" / "wisdom.sqlite3"))
    con.execute("DELETE FROM meta WHERE key='b69_origin_sealed'")
    con.execute("DELETE FROM lesson_origin")
    con.commit()
    con.close()
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert w2.outside_mark_path().name == name
    assert w2.origin_tampered and not w2.origin_ok(w2.get(x["id"]))


def test_lessons_folder_that_is_a_junction_is_flagged_not_sealed(tmp_path):
    real = tmp_path / "elsewhere"
    real.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    _junction(home / "lessons", real)
    w = Wisdom(home, clock=lambda: NOW)
    x = _typed(1)
    w._put(x)
    _sql(w, "DELETE FROM meta WHERE key='b69_origin_sealed'", "DELETE FROM lesson_origin")
    w2 = Wisdom(home, clock=lambda: NOW)
    assert w2.origin_tampered and not w2.origin_ok(w2.get(x["id"]))


def test_home_that_is_a_junction_is_flagged_not_sealed(tmp_path):
    real = tmp_path / "realhome"
    real.mkdir()
    link = tmp_path / "linkhome"
    _junction(link, real)
    _need_new_folders_through(link)
    w = Wisdom(link, clock=lambda: NOW)
    x = _typed(1)
    w._put(x)
    _sql(w, "DELETE FROM meta WHERE key='b69_origin_sealed'", "DELETE FROM lesson_origin")
    w2 = Wisdom(link, clock=lambda: NOW)
    assert w2.origin_tampered and not w2.origin_ok(w2.get(x["id"]))


def test_marker_under_old_resolved_name_is_still_found(tmp_path):
    w, x = _with_lesson(tmp_path)
    new = w.outside_mark_path()
    old = new.with_name("origin-" + hashlib.sha256(str(w.dir.resolve()).lower().encode()).hexdigest()[:32] + ".sealed")
    if old == new:
        pytest.skip("old and new names are the same here")
    new.rename(old)
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_tampered and w2.origin_ok(w2.get(x["id"])) and new.exists()
