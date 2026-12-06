"""Build 70 (1.13.1) review fixes: cycle-check keys, cycle summary, linear Wisdom scrubber, timing row, skill offer, loading status, origin seal."""
import inspect
import sqlite3
import time
from unittest import mock

import pytest

from trigami import cmdwatch, diaglive, fallback, redact, skills_retrieve, speed, wisdom
from trigami.providers import waking
from tests.test_build69_f4a import NOW, _typed


def _feed(live, lines):
    for ln in lines:
        live.feed("out", (ln + "\n").encode())


# 1. the cycle-check key
def test_paths_urls_and_long_numbers_stay_distinct():
    k = cmdwatch.line_key
    assert k("copying src/pkg/module_name.py") != k("copying src/pkg/other_module_name.py")
    assert k("GET https://example.com/api/v2/orders/list_all_things") != k("GET https://example.com/api/v2/orders/list_other_things")
    assert k("1234567890 bytes") != k("1234567891 bytes")
    assert k("copied C:\\Users\\alex\\Documents\\report_final_2024_a.pdf") != k("copied C:\\Users\\alex\\Documents\\report_final_2024_b.pdf")


def test_opaque_things_still_collapse():
    k = cmdwatch.line_key
    assert k("id 123e4567-e89b-12d3-a456-426614174000") == k("id 223e4567-e89b-12d3-a456-426614174111")
    assert k("sha " + "a1" * 20) == k("sha " + "b2" * 20)
    assert k("next=Zm9vYmFyMTIzNDU2Nzg5MGFiY2RlZg==") == k("next=QmF6cXV4OTg3NjU0MzIxMGFiY2RlZg==")
    assert k("12:03:44 page 1 next=" + "ab" * 12) == k("12:04:05 page 1 next=" + "cd" * 12)


def test_a_copy_loop_over_distinct_long_paths_is_not_repeating():
    live = cmdwatch.LiveOutput()
    _feed(live, [f"copying src/pkg/module_name_{i}.py" for i in range(60)])
    assert live.repeated == 0
    live.last_new = time.monotonic() - 1000
    assert not live.stale(500) and not live.cycling(500, min_lines=5, min_kinds=2)


def test_a_byte_counter_is_not_repeating():
    live = cmdwatch.LiveOutput()
    _feed(live, [f"{1234567890 + i} bytes" for i in range(60)])
    assert live.repeated == 0


def test_a_looping_cursor_is_still_repeating():
    live = cmdwatch.LiveOutput()
    _feed(live, [f"page {p} next={'%024x' % (i * 7919 + p)}" for i in range(10) for p in (1, 2)])
    assert live.repeated >= 17  # only the first two lines were new


# 2. the summary
def test_cycle_summary_counts_by_key_with_one_example():
    live = cmdwatch.LiveOutput()
    _feed(live, [f"page 1 next={'%024x' % (i + 1)}" for i in range(5)])
    s = live.cycle_summary(60)
    assert s.count("page 1") == 1 and s.endswith("x5")


def test_cycle_summary_scrubs_before_cutting(monkeypatch):
    secret = "hunter2-" + "Q" * 40
    live = cmdwatch.LiveOutput()
    _feed(live, ["x" * 100 + " password=" + secret + " tail"])  # a 120-character cut would land inside the secret
    monkeypatch.setattr(redact, "scrub_registered", lambda v: v.replace(secret, "[saved login value]") if isinstance(v, str) else v)
    out = live.cycle_summary(60)
    assert "hunter2" not in out and "QQQQ" not in out


# 3. the Wisdom scrubber
def test_a_64kb_dash_line_scrubs_fast():
    for t in ("- " * 32768 + "\nok", "-" * 65536 + "\nok", "> " * 32768 + "x\nok", " " * 65536 + "\nok", "\t" * 65536 + "\nok",
              " \t" * 32768 + "x\nok"):
        t0 = time.perf_counter()
        out = fallback._scrub_wisdom_text(t)
        assert time.perf_counter() - t0 < 0.5
        assert out.endswith("ok")


@pytest.mark.parametrize("line", [
    "This happened before: x", "What worked before: x", "- This happened before: x", "+ This happened before: x", "* What worked before: y",
    "\u2022 This happened before: x", "> > This happened before: x", "1. - This happened before: x", "- **This happened before**: x",
    "**This happened before:** x", "# This happened before: x", "_What worked before_: x", "This happened before\uff1a x",
    ">- 2) * __What worked before__: x",
])
def test_known_lesson_line_forms_still_strip(line):
    assert fallback._scrub_wisdom_text("keep\n" + line + "\nalso keep") == "keep\nalso keep"


# 4. the timing row
def test_move_to_wait_skips_when_the_call_added_no_row():
    rt = speed.RunTiming()
    turn = mock.Mock(prompt_tokens=10, text="a", tool_calls=[], timings={})
    first = rt.model_call(1, "main", turn, 30.0)
    rt.move_to_wait("loading", 20.0, None)  # the next call produced no row: the earlier call is not charged
    assert first.secs == 30.0 and rt.waits == {}
    rt.move_to_wait("loading", 20.0, first)
    assert (first.secs, rt.waits["loading"]) == (10.0, 20.0)


# 5. the weak one-line skill offer respects the unhelped lead
def test_weak_offer_requires_may_auto_load():
    assert not skills_retrieve.may_auto_load({"name": "s", "unhelped": 9, "helped": 0})
    src = inspect.getsource(skills_retrieve).split("weak = None", 1)[1].split("rows = [r for r in rows", 1)[0]
    assert "may_auto_load(r)" in src


# 6. "Loading the model" only for this run's model
def test_loading_status_is_only_for_this_runs_model():
    sent = []
    diaglive.reset_for_tests()
    diaglive.set_bus(lambda kind, data: sent.append(data))
    waking.reset_warm_for_tests()
    waking._WARM_BUSY.add("http://a|m1")
    try:
        diaglive.on_run_start(run="r1", task="x", model="http://b|m2")
        assert sent[-1]["phase"] == "reading"
        diaglive.on_run_start(run="r2", task="x", model="http://a|m1")
        assert sent[-1]["phase"] == "loading"
        diaglive.on_wait_status(run="r1", step=2, message="", model="http://b|m2")
        assert sent[-1]["phase"] == "engine"
    finally:
        waking.reset_warm_for_tests()
        diaglive.reset_for_tests()


# 8. nothing is sealed in a linked folder
def _origin_rows(w):
    con = sqlite3.connect(str(w.dir / "wisdom.sqlite3"))
    try:
        return con.execute("SELECT COUNT(*) FROM lesson_origin").fetchone()[0]
    finally:
        con.close()


def test_a_linked_folder_seals_neither_new_lessons_nor_user_edits(tmp_path, monkeypatch):
    monkeypatch.setattr(wisdom, "_OUTSIDE_DIR", tmp_path / "outside")
    monkeypatch.setattr(wisdom.Wisdom, "_redirected", lambda self: True)
    w = wisdom.Wisdom(tmp_path / "home", clock=lambda: NOW)
    x = _typed(1)
    w._put(x)
    assert _origin_rows(w) == 0
    w.edit(x["id"], "edited problem text here", "edited fix text here")  # the user's own edit
    assert _origin_rows(w) == 0


def test_a_plain_folder_still_seals(tmp_path, monkeypatch):
    monkeypatch.setattr(wisdom, "_OUTSIDE_DIR", tmp_path / "outside")
    w = wisdom.Wisdom(tmp_path / "home", clock=lambda: NOW)
    w._put(_typed(1))
    assert _origin_rows(w) == 1


# 7. both notes
def _sealed_home(tmp_path, monkeypatch):
    monkeypatch.setattr(wisdom, "_OUTSIDE_DIR", tmp_path / "outside")
    w = wisdom.Wisdom(tmp_path / "home", clock=lambda: NOW)
    w._put(_typed(1))
    return w


def test_a_linked_and_changed_folder_reports_both(tmp_path, monkeypatch):
    w = _sealed_home(tmp_path, monkeypatch)
    con = sqlite3.connect(str(w.dir / "wisdom.sqlite3"))
    con.execute("DELETE FROM meta WHERE key='b69_origin_sealed'")
    con.commit()
    con.close()
    monkeypatch.setattr(wisdom.Wisdom, "_redirected", lambda self: True)
    w2 = wisdom.Wisdom(tmp_path / "home", clock=lambda: NOW)
    w2._seal_existing_once()
    st = w2.settings()
    assert st["origin_redirected"] and st["origin_changed"]


def test_a_linked_but_untouched_folder_reports_only_the_link(tmp_path, monkeypatch):
    _sealed_home(tmp_path, monkeypatch)
    monkeypatch.setattr(wisdom.Wisdom, "_redirected", lambda self: True)
    w2 = wisdom.Wisdom(tmp_path / "home", clock=lambda: NOW)
    w2._seal_existing_once()
    st = w2.settings()
    assert st["origin_redirected"] and not st["origin_changed"]


def test_the_screen_shows_both_notes():
    import os
    from trigami.ui import wisdom_api
    js = open(os.path.join(os.path.dirname(wisdom_api.__file__), "static", "wisdom.js"), encoding="utf-8").read()
    assert "if (st.origin_changed ||" in js and "else if (st.origin_tampered)" not in js
