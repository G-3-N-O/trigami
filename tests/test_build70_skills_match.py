"""Build 70 (1.13.1), item B: a strong skill match loads the steps, a weak one is one short offer line, the rest add nothing.

The labeled set is tests/data/skills_match/labeled.json: six RECONSTRUCTED skills (real names, written descriptions) and 25 tasks. The five
build 69 prompts are IN-SAMPLE (the bars were checked against them); the 20 others were written before any bar was changed and are HELD OUT.
conftest.py patches a test key into trigami.wisdom._KEY, so nothing here touches the OS secret store. No model, no network.

Run `python -m pytest tests/test_build70_skills_match.py -s -k report` for the per-task report."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from trigami import skills as S
from trigami import skills_retrieve as SR

from .test_build65_skills_retrieve import mk, run_for

DATA = Path(__file__).resolve().parent / "data" / "skills_match" / "labeled.json"
LABELED = json.loads(DATA.read_text(encoding="utf-8"))
BODY = "# Steps\n\n1. First do the first thing.\n2. Then check the result.\n"


def build_home(home: Path) -> None:
    for s in LABELED["skills"]:
        mk(home, s["name"], s["description"], s["tags"], body=BODY)


def classify(home: Path, task: str) -> tuple[str, str | None]:
    """("loaded"|"offer"|"none", skill name) for the block the first message would get."""
    r = run_for(home)
    r.run_id = "r"
    note = r.skills.hint_note(task)
    if SR.AUTO_HEADER in note:
        return "loaded", re.search(r"\[Skill ([\w-]+), loaded automatically", note).group(1)
    if note:
        names = re.findall(r"Skill that may help: ([\w-]+) -", note) or re.findall(r"^- ([\w-]+):", note, re.M)
        return "offer", names[0] if names else None
    return "none", None


def measure(home: Path) -> dict:
    rows = []
    for t in LABELED["tasks"]:
        kind, name = classify(home, t["task"])
        rows.append({**t, "kind": kind, "got": name})
    return {"rows": rows}


def score(rows: list[dict]) -> dict:
    pos = [r for r in rows if r["expect"]]
    neg = [r for r in rows if not r["expect"]]
    return {
        "loaded_right": sum(1 for r in pos if r["kind"] == "loaded" and r["got"] == r["expect"]),
        "loaded_wrong": sum(1 for r in rows if r["kind"] == "loaded" and r["got"] != r["expect"]),
        "offered_right": sum(1 for r in pos if r["kind"] == "offer" and r["got"] == r["expect"]),
        "found_right": sum(1 for r in pos if r["kind"] != "none" and r["got"] == r["expect"]),
        "positives": len(pos),
        "negatives": len(neg),
        "false_load": sum(1 for r in neg if r["kind"] == "loaded"),
        "false_offer": sum(1 for r in neg if r["kind"] == "offer"),
    }


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    build_home(h)
    return h


class TestLabeledSet:
    def test_the_five_prompts_that_loaded_nothing_in_build_69(self, home):
        rows = [r for r in measure(home)["rows"] if r["split"] == "in_sample"]
        s = score(rows)
        assert s["found_right"] == 5 and s["loaded_right"] >= 4, rows  # loaded or offered for all 5; build 69 loaded none
        assert s["loaded_wrong"] == 0

    def test_heldout_paraphrases(self, home):
        rows = [r for r in measure(home)["rows"] if r["split"] == "heldout"]
        s = score(rows)
        assert s["loaded_wrong"] == 0, rows
        assert s["false_load"] == 0 and s["false_offer"] == 0, rows
        assert s["loaded_right"] >= 10, rows  # of 12 held-out positives
        assert s["found_right"] == 12, rows


class TestOffers:
    def test_a_weak_match_is_one_short_line_naming_the_skill_and_how_to_open_it(self, home):
        task = next(t for t in LABELED["tasks"] if t["id"] == "b69-booksite")["task"]
        r = run_for(home)
        r.run_id = "r1"
        note = r.skills.hint_note(task)
        assert SR.AUTO_HEADER not in note and SR.HINT_HEADER not in note
        assert "\n" not in note and len(note) < 330
        assert 'skill_view tool (name: "local-flask-sqlite-smoke-test")' in note
        st = S.SkillStore(home)
        assert st.get("local-flask-sqlite-smoke-test")["shown"] == 1 and st.get("local-flask-sqlite-smoke-test")["viewed"] == 0
        rec = st.run_records("r1")
        assert [(x["name"], x["mode"], x["when"]) for x in rec] == [("local-flask-sqlite-smoke-test", "offered", "start")]

    def test_a_strong_match_loads_and_counts_as_viewed_and_loaded(self, home):
        task = next(t for t in LABELED["tasks"] if t["id"] == "b69-release")["task"]
        r = run_for(home)
        r.run_id = "r2"
        note = r.skills.hint_note(task)
        assert SR.AUTO_HEADER in note and "First do the first thing" in note and "Skill that may help" not in note
        st = S.SkillStore(home)
        assert st.get("python-cli-package-release-routine")["viewed"] == 1
        assert [x["mode"] for x in st.run_records("r2")] == ["loaded"]

    def test_the_first_24_words_of_noise_no_longer_hide_the_job(self):
        from trigami import wisdom_db as db
        task = next(t for t in LABELED["tasks"] if t["id"] == "b69-release")["task"]
        assert "rebuilt" not in db.query_terms(task)  # the old cap of 24 words ended before the job was named
        assert "rebuilt" in db.query_terms(task, limit=60)

    def test_the_coverage_rule(self):
        assert SR.is_strong(6, {"match_terms": 18, "skill_terms": 14})      # a long task covering 43% of the skill
        assert not SR.is_strong(6, {"match_terms": 18, "skill_terms": 30})  # a big skill that shares only a few words
        assert not SR.is_strong(3, {"match_terms": 4, "skill_terms": 4})    # fewer than AUTO_MIN_WORDS words


def test_report(home, capsys):
    """Prints one line per task and the two score lines (use -s). Always passes."""
    rows = measure(home)["rows"]
    with capsys.disabled():
        for r in rows:
            print(f"{r['split']:9} {r['id']:14} expect={str(r['expect']):36} -> {r['kind']:6} {r['got']}")
        for split in ("in_sample", "heldout"):
            print(split, score([r for r in rows if r["split"] == split]))
