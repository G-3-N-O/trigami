"""Build 69 (A4), item 90, accuracy: does the right lesson come first at a failure, and does a lesson that does not apply stay out?

Two fixed, labeled sets in tests/data/wisdom_accuracy/:
  real.json       REAL failures and REAL lessons from Basalt runs on DEVBOX (built from local copies by a script; only the labels are hand-written).
  synthetic.json  SYNTHETIC: hand-written failures in the style of real tool output; the labels were written before any threshold was tuned.
  blind.json      SYNTHETIC, out of sample: 24 paraphrases of the real lessons' failures (other languages, tools and wording) and 10 "none" traps,
                  written by someone who never saw the matching code. The first scoring, before the error families were generalized, was
                  18 of 24 first-result hits with 0 wrong showings; the families (wisdom_tuning.CONCEPTS) were then written and the set was
                  looked at while they were adjusted, so today's number is no longer a clean out-of-sample figure: treat it as a regression guard.

For each failure a fresh run looks it up the way the agent does (`WisdomRun.lookup(how="retry")`: the real error text, the program and the
arguments). Three numbers are printed so the QA doc can quote them:
  first-result hit rate   of the failures that HAVE a matching lesson, how many got a right lesson as the first result   (target: 8 of 10)
  wrong-showing rate      of all lessons shown, how many do not apply                                                      (target: under 1 in 10)
  below the floor         lessons shown with a confidence under the floor of that moment                                   (must be 0)
Run it with -s to see them.
"""
import json
from pathlib import Path

import pytest

from trigami import wisdom as W
from trigami import wisdom_tuning as T
from trigami.wisdom import Wisdom, WisdomRun

DATA = Path(__file__).parent / "data" / "wisdom_accuracy"
NOW = 1_800_000_000.0


def load(name: str) -> dict:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def bank_from_synthetic(home: Path, data: dict) -> Wisdom:
    """The lessons as the harness would have saved them: program from the command, signature from the failure that made the lesson."""
    w = Wisdom(home, clock=lambda: NOW)
    rows = []
    for L in data["lessons"]:
        assert not W.check_text(f"{L['problem']} {L['fix']}", typed=bool(L.get("typed"))), f"{L['id']} would be refused by the lesson text rules"
        trig: dict = {}
        if L.get("garbled_trigger"):
            trig = dict(L["garbled_trigger"])
        elif not L.get("typed"):
            trig = {"tool": "shell"}
            if L["program"] and len(L["program"]) >= 3 and L["program"] not in W._COMMON:  # the harness never saves python, powershell, cmd ... as a program
                trig["program"] = L["program"]
            sig = W.signature_of(L["origin_error"])
            if sig:
                trig["signature"] = sig
        x = {"id": L["id"], "scope": "global", "trigger": trig, "wrong": L["problem"], "works": L["fix"], "tags": L.get("tags", ""),
             "error": "", "created": NOW - 40 * 86400, "last_used": NOW, "source": "user" if L.get("typed") else "retry", "status": "verified"}
        W.sign(x)
        rows.append(x)
    w._put_many(rows)
    w.repair_triggers(force=True)  # item 66: what first start does for lessons saved before this build
    return w


def bank_from_real(home: Path, data: dict, scoped: bool = False) -> Wisdom:
    """scoped=False: every lesson global (the planned "Yes, all" migration). scoped=True: each lesson with the scope it was really saved with."""
    w = Wisdom(home, clock=lambda: NOW)
    rows = []
    for L in data["lessons"]:
        x = {"id": L["id"], "scope": (L["scope"] if scoped else "global"), "trigger": L["trig"], "wrong": L["problem"], "works": L["fix"], "tags": L["tags"], "error": L["error"],
             "created": NOW - 40 * 86400, "last_used": NOW, "source": "retry", "status": "verified"}
        W.sign(x)  # the user approved them (Basalt saved them pending)
        rows.append(x)
    w._put_many(rows)
    w.repair_triggers(force=True)
    return w


def score(w: Wisdom, failures: list[dict], project: str | None = None) -> dict:
    """`project`: None looks every failure up in the one project "proj"; "own" in the project each failure happened in (real.json "project");
    any other text in that project for all of them."""
    pos = [f for f in failures if f["expect"]]
    neg = [f for f in failures if not f["expect"]]
    hits, shown, wrong, below = 0, 0, 0, 0
    detail = []
    for f in failures:
        run = WisdomRun(w, (f["project"] if project == "own" else project or "proj"), set(), clock=lambda: NOW)
        run.run_id = ""  # lookups only: nothing is written
        rows = run.lookup(tool=f.get("tool", "shell"), command=f.get("command", ""), error=f["error"], how="retry")
        ids = [r["id"] for r in rows if r.get("source") != "builtin"]
        for r in rows:
            if r.get("source") == "builtin":
                continue
            shown += 1
            if r["id"] not in f["expect"]:
                wrong += 1
            if r["conf"] < T.FLOOR_FAILURE:
                below += 1
        if f["expect"] and ids and ids[0] in f["expect"]:
            hits += 1
        detail.append((f["id"], f["expect"], ids, [round(r["conf"], 2) for r in rows if r.get("source") != "builtin"]))
    return {"positives": len(pos), "negatives": len(neg), "hits": hits, "shown": shown, "wrong": wrong, "below_floor": below, "detail": detail,
            "hit_rate": hits / len(pos) if pos else None, "wrong_rate": wrong / shown if shown else 0.0}


def report(label: str, s: dict) -> None:
    hr = "n/a" if s["hit_rate"] is None else f"{s['hits']} of {s['positives']} ({s['hit_rate']:.0%})"
    print(f"\n[{label}] first-result hit rate: {hr}; wrong-showing rate: {s['wrong']} of {s['shown']} shown ({s['wrong_rate']:.0%}); "
          f"below the floor: {s['below_floor']}; failures with a matching lesson: {s['positives']}, with none: {s['negatives']}")
    for fid, expect, got, confs in s["detail"]:
        ok = "ok " if (expect and got and got[0] in expect) or (not expect and not got) else "BAD"
        print(f"   {ok} {fid}: expected {expect or 'none'}, shown {got or 'nothing'} {confs or ''}")


class TestSynthetic:
    def test_first_result_hit_rate_wrong_showing_rate_and_the_floor(self, tmp_path):
        s = score(bank_from_synthetic(tmp_path, load("synthetic.json")), load("synthetic.json")["failures"])
        report("SYNTHETIC set", s)
        assert s["positives"] >= 20 and s["negatives"] >= 20
        assert s["below_floor"] == 0
        assert s["hit_rate"] >= 0.8, "at least 8 of 10 failures that have a matching lesson get it as the first result"
        assert s["wrong_rate"] < 0.1, "fewer than 1 in 10 showings is a lesson that does not apply"

    def test_a_failure_nothing_fits_shows_nothing_at_all(self, tmp_path):
        data = load("synthetic.json")
        w = bank_from_synthetic(tmp_path, data)
        run = WisdomRun(w, "proj", set())
        for f in data["failures"]:
            if not f["expect"]:
                rows = run.lookup(tool=f["tool"], command=f["command"], error=f["error"], how="retry")
                assert not [r for r in rows if r.get("source") != "builtin"], (f["id"], [r["id"] for r in rows])
                run.shown.clear()


class TestSyntheticHeldOut:
    def test_the_held_out_set_run_once_without_tuning(self, tmp_path):
        data = load("synthetic_heldout.json")
        s = score(bank_from_synthetic(tmp_path, data), data["failures"])
        report("SYNTHETIC HELD-OUT set", s)
        assert s["below_floor"] == 0
        assert s["hit_rate"] >= 0.8
        assert s["wrong_rate"] < 0.1


class TestBlind:
    def test_the_blind_paraphrases_and_traps(self, tmp_path):
        data = load("blind.json")
        s = score(bank_from_real(tmp_path, data), data["failures"])
        report("BLIND set (synthetic paraphrases)", s)
        assert s["positives"] == 24 and s["negatives"] == 10
        assert s["below_floor"] == 0
        assert s["hits"] >= 22, "at least 22 of the 24 paraphrased failures get a right lesson first"
        assert s["wrong_rate"] < 0.1, "fewer than 1 in 10 showings is a lesson that does not apply"
        for fid, expect, got, _c in s["detail"]:
            if not expect:
                assert not got, (fid, got)  # the traps share a word with a lesson but are another failure: nothing is shown


class TestReal:
    def test_the_real_set_and_what_it_says(self, tmp_path):
        data = load("real.json")
        s = score(bank_from_real(tmp_path, data), data["failures"])
        report(f"REAL set ({len(data['failures'])} failures, {len(data['lessons'])} lessons)", s)
        assert s["positives"] == 10 and s["negatives"] == 9, "the true count of labeled failures: 7 from the skills runs, 12 from the build 68 baseline (8 reconstructed, 4 recorded)"
        assert s["below_floor"] == 0
        # nothing is shown for a real failure that no lesson is about
        for fid, expect, got, _c in s["detail"]:
            if not expect:
                assert not got, (fid, got)
        assert s["hits"] >= 8, "the target: at least 8 of the 10 real failures that have a matching lesson get it first (all lessons global)"
        assert s["wrong_rate"] < 0.1

    def test_the_real_set_with_the_scopes_the_lessons_were_saved_with(self, tmp_path):
        """Each lesson keeps the project it was learned in and each failure is looked up in its own project: what quant sees today."""
        data = load("real.json")
        s = score(bank_from_real(tmp_path, data, scoped=True), data["failures"], project="own")
        report("REAL set, current scopes, each failure in its own project", s)
        assert s["hits"] >= 8 and s["wrong_rate"] < 0.1 and s["below_floor"] == 0

    def test_a_lesson_learned_in_another_project_is_invisible_until_widened(self, tmp_path):
        """The gap the scope migration closes: looked up from a project that did not learn them, scoped lessons give nothing."""
        data = load("real.json")
        s = score(bank_from_real(tmp_path, data, scoped=True), data["failures"], project="some-other-project")
        report("REAL set, current scopes, looked up from ANOTHER project", s)
        assert s["hits"] == 0 and s["shown"] == 0

    def test_the_exact_onoff_task_gets_no_lesson_anywhere(self, tmp_path):
        """build 68 baseline: "Reply with exactly: onoff-ok" was shown 3 lessons. Cause (shown_log, how "top"): the constant block listed the
        top lessons for every task. Now: no constant block lessons, no start-of-task note, no per-question search, with the real lessons in the bank."""
        from trigami.wisdom_retrieve import search_before_answer
        data = load("real.json")
        w = bank_from_real(tmp_path, data)
        run = WisdomRun(w, "proj", set(), clock=lambda: NOW)
        run.run_id = ""
        task = "Reply with exactly: onoff-ok"
        assert run.block() == ""
        assert run.question_note(task) == ""
        assert search_before_answer(w, task, "proj", set(), {}) == []
        assert run.used == set() or not run.used

    def test_one_shared_concept_alone_shows_nothing(self, tmp_path):
        """"No module named X" must not surface every import lesson: a single shared concept needs a shared word (or a second concept) too."""
        data = load("real.json")
        w = bank_from_real(tmp_path, data)
        run = WisdomRun(w, "proj", set(), clock=lambda: NOW)
        run.run_id = ""
        rows = run.lookup(tool="shell", command="python tool.py", error="exit code 1\nModuleNotFoundError: No module named 'zzqxjk'", how="retry")
        assert not rows, [r["id"] for r in rows]

    def test_how_often_a_lesson_was_shown_never_raises_its_rank(self):
        from trigami import wisdom_index as I
        base = {"id": "a", "trigger": {"tool": "shell"}, "problem": "p", "fix": "f", "helped": 1, "unhelped": 0, "shown": 0}
        m = I.Matcher([base, dict(base, id="b", shown=500)], now=NOW)
        ea, eb = m.by_id["a"], m.by_id["b"]
        assert m.rank_key(ea, 0.7, False)[:2] == m.rank_key(eb, 0.7, False)[:2]
        worse = I.Matcher([dict(base, id="c", helped=1, unhelped=5, shown=900), dict(base, id="d", helped=4, unhelped=0, shown=4)], now=NOW)
        assert worse.rank_key(worse.by_id["d"], 0.7, False) > worse.rank_key(worse.by_id["c"], 0.7, False)


class TestRealTasks:
    def test_what_the_five_baseline_prompts_get_at_the_start(self, tmp_path):
        """The five build 68 baseline prompts, each against the lessons the bank held before that run: how many get a lesson at the start and
        whether it is the one that fits (labels in real.json "tasks")."""
        data = load("real.json")
        by_id = {x["id"]: x for x in data["lessons"]}
        shown_total, wrong, hits, wanted = 0, 0, 0, 0
        for t in data["tasks"]:
            w = Wisdom(tmp_path / t["id"], clock=lambda: NOW)
            rows = []
            for lid in t["bank"]:
                L = by_id.get(lid)
                if L is None:
                    continue  # a lesson that was retired or not in the local copies
                x = {"id": lid, "scope": "global", "trigger": {"tool": "shell", "learned_in": "*"}, "wrong": L["problem"], "works": L["fix"], "tags": L["tags"], "error": L["error"],
                     "created": NOW - 40 * 86400, "last_used": NOW, "source": "retry", "status": "verified"}
                W.sign(x)
                rows.append(x)
            w._put_many(rows)
            w.repair_triggers(force=True)
            run = WisdomRun(w, "proj", set(), clock=lambda: NOW)
            run.run_id = ""
            note = run.question_note(t["prompt"])
            got = sorted(run.used)
            shown_total += len(got)
            wrong += len([i for i in got if i not in t["expect"]])
            wanted += len(t["expect"])
            hits += len([i for i in got if i in t["expect"]])
            print(f"   {t['id']}: bank {len(t['bank'])}, preloaded {got or 'nothing'}, expected {t['expect'] or 'nothing'}")
            assert len(got) <= T.PRELOAD_MAX_LESSONS
            assert (note == "") == (not got)
        print(f"\n[REAL tasks] preloaded {shown_total} lessons in 5 tasks; fit: {hits} of {wanted} wanted; did not apply: {wrong}")
        assert wrong == 0, "nothing that does not apply is put in front of the model at the start"
