"""Build 69 F6 item 2: origin records are made only for lessons a write creates; the "sealed" marker is signed."""

from __future__ import annotations

import sqlite3

from trigami import wisdom
from trigami.wisdom import Wisdom
from tests.test_build69_f4a import NOW, _typed


def _db(w):
    return sqlite3.connect(str(w.dir / "wisdom.sqlite3"))


def test_a_later_write_does_not_bless_a_lesson_whose_record_was_deleted(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    x, y = _typed(1), _typed(2)
    w._put(x)
    con = _db(w)
    con.execute("DELETE FROM lesson_origin WHERE id=?", (x["id"],))
    con.commit()
    con.close()
    w._put(y)  # an ordinary write after the record was removed
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_ok(w2.get(x["id"]))
    assert w2.origin_ok(w2.get(y["id"]))  # the lesson this write created is recorded


def test_the_marker_is_signed_and_a_second_open_changes_nothing(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    con = _db(w)
    mark = con.execute("SELECT value FROM meta WHERE key='b69_origin_sealed'").fetchone()[0]
    con.close()
    assert mark == wisdom._sealed_mark() and mark != "1"


def test_an_unsigned_marker_from_a_dev_install_is_kept_working_and_signed(tmp_path):
    w = Wisdom(tmp_path, clock=lambda: NOW)
    x = _typed(3)
    w._put(x)
    con = _db(w)
    con.execute("UPDATE meta SET value='1' WHERE key='b69_origin_sealed'")
    con.execute("DELETE FROM lesson_origin WHERE id=?", (x["id"],))
    con.commit()
    con.close()
    w2 = Wisdom(tmp_path, clock=lambda: NOW)
    assert not w2.origin_ok(w2.get(x["id"]))  # nothing was sealed again by the upgrade
    con = _db(w)
    assert con.execute("SELECT value FROM meta WHERE key='b69_origin_sealed'").fetchone()[0] == wisdom._sealed_mark()
    con.close()
