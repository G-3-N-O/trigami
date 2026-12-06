"""Build 67, F2: the third security review's fixes. M2: the approval card shows hidden or reordering characters as visible markers and
collapses long blank or space runs (node-run checks of activity.js). L4: the card's "Also in this request" is normal text with a fold.
L5: the lesson view says which lessons are approved one at a time, and the page leaves them out of Approve all. L6: a tripwire check
that errors flags every lesson, so bulk and home approval skip them all."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import tripwire
from trigami.ui import wisdom_api

from .test_build67_home_trust import app, fake_request, home, new_lesson  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(not NODE, reason="node is not installed")
REQ = SimpleNamespace(query={})


def node_eval(expr: str):
    code = ("const A = require(" + json.dumps(str(STATIC / "activity.js")) + "); process.stdout.write(JSON.stringify(" + expr + "));")
    out = subprocess.run([NODE, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def cmd_of(command: str, **rest):
    return node_eval("A.commandOf(" + json.dumps(json.dumps({"command": command, **rest})) + ")")


@needs_node
@pytest.mark.parametrize("ch", ["\u202a", "\u202b", "\u202c", "\u202d", "\u202e", "\u2066", "\u2067", "\u2068", "\u2069", "\u200b", "\u200c",
                                "\u200d", "\u2060", "\ufeff", "\u061c", "\u200e", "\u200f", "\x00", "\x07", "\x1b", "\r", "\x7f", "\x85", "\x9f"])
def test_each_hidden_character_class_becomes_a_visible_marker(ch):
    r = cmd_of("echo a" + ch + "b")
    marker = "[U+%04X]" % ord(ch)
    assert r["command"] == "echo a" + marker + "b" and ch not in r["command"] and r["hidden"] is True


@needs_node
def test_hidden_characters_in_the_other_fields_are_marked_too():
    r = cmd_of("ls", cwd="/tmp\u202e/x", timeout=5)
    assert r["command"] == "ls" and r["hidden"] is True
    assert r["rest"] == ["cwd: /tmp[U+202E]/x", "timeout: 5"]


@needs_node
def test_newline_and_tab_stay_and_a_normal_command_is_unchanged():
    r = cmd_of("python a.py\n\tprint('x')\n\n\nrm x", cwd="C:/work")
    assert r["command"] == "python a.py\n\tprint('x')\n\n\nrm x" and r["hidden"] is False and r["rest"] == ["cwd: C:/work"]
    assert cmd_of("python invoice.py")["command"] == "python invoice.py"


@needs_node
def test_long_blank_line_and_space_runs_are_collapsed():
    r = cmd_of("echo hi" + "\n" * 50 + "rm -rf x")
    assert r["command"] == "echo hi\n[... 49 blank lines]\nrm -rf x"
    r = cmd_of("echo hi" + " " * 300 + "; rm x")
    assert r["command"] == "echo hi[... 300 spaces]; rm x"
    r = cmd_of("a" + "\n \t\u00a0" * 20 + "\nb")
    assert "[... " in r["command"] and r["command"].count("\n") <= 3
    # at the limit nothing is collapsed
    assert cmd_of("a" + "\n" * 4 + "b")["command"] == "a\n\n\n\nb"
    assert cmd_of("a" + " " * 40 + "b")["command"] == "a" + " " * 40 + "b"


@needs_node
def test_the_other_fields_get_the_same_collapse():
    r = cmd_of("ls", note="x" + " " * 100 + "y")
    assert r["rest"] == ["note: x[... 100 spaces]y"]


def test_the_card_warns_about_hidden_characters_and_folds_a_long_rest():
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'if (shellCmd.hidden) card.appendChild(h("p", { cls: "msg warn", text: "This command contains hidden characters." }))' in app_js
    i = app_js.index("var restAll = shellCmd.rest.join")
    seg = app_js[i:i + 700]
    assert "> 1000" in seg and '"details"' in seg and "Show all" in seg and 'h("p", { text: "Also in this request: " + restAll })' in seg
    assert 'cls: "hint", text: "Also in this request' not in app_js


def test_the_lesson_view_marks_lessons_that_are_approved_one_at_a_time(app, home, monkeypatch):
    _w, a, _ha = new_lesson(home)
    _w, b, _hb = new_lesson(home)
    monkeypatch.setattr(wisdom_api, "_holds_a_command", lambda x: x["id"] == a)
    view = {x["id"]: x for x in wisdom_api.get_wisdom(app, REQ)[1]["lessons"]}
    assert view[a]["one_at_a_time"] is True and view[b]["one_at_a_time"] is False


def test_approve_all_leaves_out_the_lessons_the_server_would_skip():
    js = (STATIC / "wisdom.js").read_text(encoding="utf-8")
    assert js.count("return !x.outside && !x.one_at_a_time;") == 2 and "return !x.outside; })" not in js


def test_a_tripwire_that_raises_flags_every_lesson_so_bulk_and_home_skip_them_all(app, home, monkeypatch):
    _w, a, ha = new_lesson(home)
    _w, b, hb = new_lesson(home)

    def boom(hm, kind):
        raise RuntimeError("cannot read the ledger")
    monkeypatch.setattr(tripwire, "held", boom)
    assert a in wisdom_api._outside(app) and "anything" in wisdom_api._outside(app)
    fake_request(remote=False)
    out = wisdom_api.post_approve(app, None, {"lessons": [{"id": a, "hash": ha}, {"id": b, "hash": hb}], "bulk": True})[1]
    assert out["approved"] == [] and sorted(out["one_at_a_time"]) == sorted([a, b])
    out = wisdom_api._approve_batch(app, [(a, ha)], by="home", how="home", bulk=True)   # (the home route itself is refused while the tripwire errors)
    assert out["approved"] == [] and out["one_at_a_time"] == [a]
    view = wisdom_api.get_wisdom(app, REQ)[1]["lessons"]
    assert all(x["outside"] for x in view)
    fake_request(remote=False)  # one at a time on this computer's screen still works
    assert wisdom_api.post_approve(app, None, {"id": a})[0] == 200
