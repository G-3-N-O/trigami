"""Build 66 (1.12.1), section E of docs/designs/SKILL_DRAFT_DESIGN_1.12.1.md: what is ON and what is OFF by default, on a fresh install AND on a
home left by 1.10.2, 1.11.0 and 1.12.0 (the owner: "lessons and skills should be turned on by default in trigami if there's even a way to
switch on and off").

The old homes are real: tests/fixtures/old_homes/<version>/ holds what that version's own code wrote (1.10.2: lessons/bank.json and
state.json; 1.11.0 and 1.12.0: the SQLite databases as SQL text, made by running the old code from `git archive` of the version commit;
the full-text index is left out and rebuilt by the code; config.toml as that version saved it).

ON: Wisdom (lessons used and learned), Memory and recall, skills offered, "Draft skills after multi-step tasks", the after-task
self-review, "Let Trigami approve its own lessons" at Safe ones only, the when-stuck ladder.
OFF: remote approval, turning machines on from other devices, own_hardware, trusted cameras (empty), bot bypass.
Private mode switches the learning features off for that chat."""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from trigami import memory_pictures
from trigami import skills_draft as SD
from trigami.config import Settings, global_config_path, load_settings
from trigami.registry import ModelEntry
from trigami.remote import store as remote_store
from trigami.session import make_agent, open_session, tune_session
from trigami.skills import SkillStore
from trigami.wisdom import Wisdom

FIX = Path(__file__).resolve().parent / "fixtures" / "old_homes"
BODY = "When to use: the log folder grows large.\nSteps\n1. Open the log folder.\n2. Move the old files.\nHow to check: it is smaller.\n"
VERSIONS = ("v1102", "v1110", "v1120")


def shipped_draft_default() -> str:
    """The default as the code ships it: read in a fresh interpreter, because tests/conftest.py switches it off for the other tests."""
    out = subprocess.run([sys.executable, "-c", "import trigami.skills_draft as s; print(s.DEFAULT_MODE)"], capture_output=True, text=True, timeout=60)
    return out.stdout.strip()


def old_home(tmp_path: Path, version: str | None) -> Path:
    """A home as that version left it (None: a fresh install, nothing there)."""
    home = tmp_path / "home"
    home.mkdir()
    if version is None:
        return home
    src = FIX / version
    shutil.copy(src / "config.toml", global_config_path(home))
    if version == "v1102":
        (home / "lessons").mkdir()
        for n in ("bank.json", "state.json"):
            shutil.copy(src / n, home / "lessons" / n)
        return home
    places = {"v1110": {"wisdom.sql": "wisdom.sqlite3", "memory.sql": "memory.sqlite3"},
              "v1120": {"wisdom.sql": "lessons/wisdom.sqlite3", "memory.sql": "lessons/memory/memory.sqlite3"}}[version]
    for sql, dest in places.items():
        target = home / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(target))
        con.executescript((src / sql).read_text(encoding="utf-8"))
        con.commit()
        con.close()
    return home


@pytest.fixture(params=(None, *VERSIONS), ids=("fresh", *VERSIONS))
def home(request, tmp_path, monkeypatch):
    monkeypatch.setattr(SD, "DEFAULT_MODE", shipped_draft_default())  # the real default, not conftest's override
    return old_home(tmp_path, request.param)


def make_session(home: Path, tmp_path: Path, *, private=False, ctx=65536, origin="ui"):
    root = tmp_path / "wsroot"
    (root / "ws").mkdir(parents=True, exist_ok=True)
    entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1", context_window=ctx, tool_mode="text")
    s = open_session(entry=entry, registry={"m": entry}, reg_path=root / "models.toml", workspace=root / "ws", home=home,
                    settings=load_settings(root / "ws", home) if not private else Settings(private_mode=True),
                    confirm=lambda t, a, r: False, fallback=False, recall=True)
    agent = make_agent(s, tune_session(s, trust_env=False), max_steps=10, compact_at=80, origin=origin)
    return s, agent


# ---- the shipped numbers ---------------------------------------------------------------------------------------------------------
def test_the_draft_default_is_on_in_the_code_as_shipped():
    assert shipped_draft_default() == "on"
    assert SD.DEFAULT_MODE in ("on", "off")  # (conftest.py may have switched it off for this process; the line above is the real check)


# ---- ON: Wisdom, self-review, auto-approval at Safe, the draft pass --------------------------------------------------------------------
def test_wisdom_review_auto_approve_and_the_draft_pass_are_on(home):
    w = Wisdom(home)
    s = w.settings()
    assert w.enabled is True
    assert s["enabled"] is True and s["self_review"] is True and s["auto_approve"] == "safe", s
    assert s.get("tampered", False) is False
    assert SD.get_mode(home) == "on"


def test_an_old_home_keeps_its_lesson_after_the_upgrade(tmp_path):
    h = old_home(tmp_path, "v1102")
    w = Wisdom(h)  # the first open moves bank.json into the database
    mine = [x for x in w.all() if "robocopy" in str(x.get("wrong") or x.get("problem") or "")]
    assert mine and w.enabled is True


# ---- ON: a normal run gets lessons, recall, skills, the ladder; the step recorder behind the draft pass ----------------------------------
def test_a_normal_run_has_lessons_recall_the_ladder_and_the_recorder(home, tmp_path):
    ok, why = SkillStore(home).add_user("rotate-logs", "Rotate the log folder", BODY, local=True)
    assert ok, why  # skills are offered (hints and skill_view) as soon as a verified skill is in scope
    s, agent = make_session(home, tmp_path)
    try:
        specs = s.toolbox.specs
        wr = agent.wisdom_run
        assert wr is not None and wr.active and not wr.private
        assert "save_lesson" in specs and "recall" in specs and "skill_view" in specs
        assert wr.skills is not None and wr.learn is not None
        assert "skill_propose" not in specs  # the model is not asked; the draft pass does it
        assert agent.ladder is not None  # the when-stuck ladder
        assert s.tools_off == () and not getattr(s, "tools_off", ())  # no tool switch is off
    finally:
        s.close()


# ---- Private mode switches the learning features off for that chat -------------------------------------------------------------------
def test_private_mode_switches_learning_off(home, tmp_path):
    SkillStore(home).add_user("rotate-logs", "Rotate the log folder", BODY, local=True)
    s, agent = make_session(home, tmp_path, private=True)
    try:
        specs, wr = s.toolbox.specs, agent.wisdom_run
        assert "save_lesson" not in specs and "recall" not in specs and "remember_picture" not in specs
        assert wr.private is True and wr.learn is None  # no step recorder: no skill draft
        assert "skill_propose" not in specs
        from trigami.wisdom_learn import review_wanted
        assert review_wanted(wr) is False
    finally:
        s.close()
    # even a run that would otherwise qualify makes no draft job in Private mode
    from tests.test_build66_skill_draft import finished, job_for
    assert job_for(finished(home, private=True)) is None


# ---- OFF by default -----------------------------------------------------------------------------------------------------------------
def test_the_things_that_stay_off_are_off(home):
    assert remote_store.read_settings(home) == {"allow_remote_enable": False}  # turning machines on from other devices
    assert remote_store.read_wisdom_setting(home) is False  # approving lessons and skills from other devices
    assert ModelEntry(name="x", base_url="http://127.0.0.1:1/v1").own_hardware is False
    assert memory_pictures.list_cameras(home) == []  # trusted cameras: none
    st = load_settings(home / "ws", home)
    assert st.bot_bypass is False and st.private_mode is False and st.remote is False and st.remote_allow_auto is False
    assert Settings().bot_bypass is False and Settings().private_mode is False


def test_the_defaults_survive_a_setting_being_read_back_from_the_files(home):
    """Reading must not write a value that changes a default (the settings helpers only write when the user changes something)."""
    w = Wisdom(home)
    before = json.dumps(w.settings(), sort_keys=True, default=str)
    Wisdom(home).settings()
    SD.get_mode(home)
    assert json.dumps(Wisdom(home).settings(), sort_keys=True, default=str) == before


# ---- the user's own choice is never overwritten by an upgrade ---------------------------------------------------------------------------
def test_a_choice_the_user_made_stays_after_reopening(tmp_path):
    h = old_home(tmp_path, "v1120")
    w = Wisdom(h)
    w.set_setting("auto_approve", "off")
    w.set_setting("self_review", False)
    w.set_enabled(False)
    SD.set_mode(h, "ask")
    again = Wisdom(h)
    assert again.enabled is False and again.settings()["auto_approve"] == "off" and again.settings()["self_review"] is False
    assert SD.get_mode(h) == "ask"
