"""Build 69 D4 items 3, 6, 8 and 9: one session per run, the card click is not a takeover, the block list, shifted keys, picture cleanup.
A fake screen, fake input, fake bar and fake card: nothing real is touched."""

import pytest

from trigami import desktop as pkg
from trigami import vault
from trigami.desktop import guard, tool
from trigami.desktop.guard import Settings

from .desktop_fakes import FakeBar, Rig


@pytest.fixture(autouse=True)
def clean_state():
    pkg._sessions.clear()
    pkg._ended.clear()
    pkg._switch_on = True
    vault.set_desktop_control_active(False)
    yield
    pkg._sessions.clear()
    pkg._ended.clear()
    pkg._switch_on = False
    vault.set_desktop_control_active(False)


def _run(r, **args):
    return tool.run(None, r.ctx, args, r.deps.ask, deps=r.deps)[0]


def test_stop_then_another_call_does_not_open_a_new_session_or_bar():
    r = Rig()
    bars = []
    r.deps.make_indicator = lambda chord: bars.append(FakeBar()) or bars[-1]
    assert "Untitled" in _run(r, action="windows")
    assert "stopped" in _run(r, action="stop").lower() and len(bars) == 1
    out = _run(r, action="windows")
    assert out == tool.ENDED_SENTENCE and len(bars) == 1 and pkg.session_for("r1") is None


def test_the_stop_button_and_the_limit_stick_for_the_run():
    r = Rig(settings=Settings(limit=2))
    bars = []
    r.deps.make_indicator = lambda chord: bars.append(r.bar) or r.bar
    _run(r, action="windows")
    _run(r, action="windows")
    assert "limit" in _run(r, action="windows").lower()
    assert _run(r, action="windows") == tool.ENDED_SENTENCE and len(bars) == 1
    r2 = Rig(run="r2")
    _run(r2, action="windows")
    r2.bar.stop = True
    assert "stopped" in _run(r2, action="windows").lower()
    r2.bar.stop = False
    assert _run(r2, action="windows") == tool.ENDED_SENTENCE


def test_end_run_and_end_all_refuse_later_calls_and_the_record_is_bounded():
    r = Rig()
    _run(r, action="windows")
    tool.end_run("r1", "run")
    assert _run(r, action="windows") == tool.ENDED_SENTENCE
    tool.end_run("never-used")  # no session was opened: a late call is still refused
    assert pkg.was_ended("never-used")
    for i in range(pkg._ENDED_KEEP + 50):
        pkg.mark_ended(f"x{i}")
    assert len(pkg._ended) <= pkg._ENDED_KEEP and pkg.was_ended(f"x{pkg._ENDED_KEEP + 49}")


def test_the_persons_click_on_the_card_moves_the_cursor_and_is_not_a_takeover():
    r = Rig()

    def answers(shown, choices):  # the person moves the mouse to the card's button and clicks it
        r.be.cur = (900, 900)
        r.be.stamp += 1
        return "once"
    r.answers = answers
    assert r.start() == ""
    r.go(action="windows")
    wid = r.wid()
    r.go(action="tree", window=wid)
    first = r.go(action="move", window=wid, x=10, y=10)
    second = r.go(action="move", window=wid, x=20, y=20)
    assert r.s.ended == "" and "mouse or keyboard" not in first + second
    assert [e[0] for e in r.inp.events].count("move") == 2


# ---- item 6: more programs that run code --------------------------------------------------------------------------------------
@pytest.mark.parametrize("image", ["pythonw", "idle", "wish", "git-gui", "conemu64", "cmder", "mobaxterm", "securecrt", "winscp", "totalcmd64", "vbe7"])
def test_code_running_programs_are_blocked_by_name(image):
    from .desktop_fakes import notepad
    assert guard.blocked(notepad(20, image=image, image_path=f"C:\\Tools\\{image}.exe", cls="SomeClass")), image


@pytest.mark.parametrize("cls", ["VirtualConsoleClass", "TMobaXtermForm", "TTOTAL_CMD", "wndclass_desked_gsk"])
def test_code_running_programs_are_blocked_by_window_class(cls):
    from .desktop_fakes import notepad
    assert guard.blocked(notepad(20, image="someprogram", cls=cls)), cls


def test_an_ordinary_program_is_still_allowed():
    from .desktop_fakes import notepad
    assert guard.blocked(notepad(20)) == ""


# ---- item 8: a key that needs Shift is refused, never sent without it -------------------------------------------------------
@pytest.mark.parametrize("spec", ["Z", "A", "!", "@", "?", "(", "_", "~", "{", "|", '"', ":"])
def test_a_key_that_needs_shift_is_refused(spec):
    keys, why = guard.parse_keys(spec)
    assert keys is None and "Shift" in why


@pytest.mark.parametrize("spec", ["a", "z", "1", "-", "=", "[", ";", "'", ",", ".", "/", "\\", "`"])
def test_a_key_that_does_not_need_shift_is_still_accepted(spec):
    assert guard.parse_keys(spec)[0] is not None


# ---- item 9: no picture stays on disk when control ends ----------------------------------------------------------------------
def test_the_saved_pictures_are_deleted_when_control_ends(tmp_path):
    r = Rig(pictures=tmp_path / "pics").ready()
    out, image = r.s.call({"action": "screenshot", "window": r.wid()})
    assert image and (tmp_path / "pics").glob("desktop-*.png") and len(list((tmp_path / "pics").glob("desktop-*.png"))) == 1
    (tmp_path / "pics" / "keep.txt").write_text("x")
    r.s.end("stop")
    assert list((tmp_path / "pics").glob("desktop-*.png")) == [] and (tmp_path / "pics" / "keep.txt").exists()


def test_the_card_names_the_full_path_of_the_program():
    r = Rig(answers=lambda shown, choices: "once").ready()
    r.go(action="move", window=r.wid(), x=5, y=5)
    assert any("C:\\Windows\\notepad.exe" in shown for shown, _ in r.cards)
