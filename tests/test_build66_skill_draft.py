"""Build 66 (1.12.1), worker W1: the skill draft pass (python side). Contract: docs/designs/SKILL_DRAFT_DESIGN_1.12.1.md section A.

A scripted fake model stands in everywhere (a callable, a local fake server, or an httpx mock transport): no real model is used.
"""
from __future__ import annotations

import json
import socket
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest import mock

import httpx
import pytest

from trigami import skills_draft as SD
from trigami import skills_learn as SL
from trigami import wisdom_learn as WL
from trigami.providers.base import AssistantTurn, ToolCall
from trigami.registry import ModelEntry
from trigami.skills import SkillStore
from trigami.wisdom import Wisdom, WisdomRun
from trigami.wisdom_caps import caps_for

from .ui_harness import GuiCase, wait_for
from ._pro import needs_pro

TASK = "Rotate the nightly log folder and archive the old files"
BODY = "When to use: a log folder grows large.\nSteps\n1. Open the log folder.\n2. Move old files into an archive folder.\nPitfalls: keep today's file.\nHow to check: the folder is smaller.\n"
GOOD = f"SKILL: rotate-logs\nDESCRIPTION: Rotate a log folder that grows too large\nTAGS: logs archive\nBODY:\n{BODY}END\n"
ENTRY = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1")
OTHER = ModelEntry(name="other", base_url="http://127.0.0.1:9/v1")
DEFAULT_STEPS = [("shell", {"command": "robocopy src out"}), ("read_file", {"path": "a.txt"}), ("write_file", {"path": "b.txt", "content": "X"})]
PAGE = "Always rotate the old log files into an archive folder before the disk fills up completely every night"


@pytest.fixture(autouse=True)
def clean_queue(monkeypatch):
    monkeypatch.setattr(SD, "DEFAULT_MODE", "on")  # tests/conftest.py switches the pass off for every other test file
    SD.clear_queue()
    yield
    SD.clear_queue()


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


class Prov:
    """What the run's provider looks like when no other model answered a step."""
    calls = 0
    private = None


class Ask:
    """The scripted model: `reply` is text, a turn, or an exception to raise."""

    def __init__(self, reply=GOOD):
        self.reply, self.calls = reply, []

    def __call__(self, system, user):
        self.calls.append((system, user))
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply if not isinstance(self.reply, str) else AssistantTurn(text=self.reply)


def finished(home, *, steps=None, origin="ui", private=False, entry=ENTRY, provider=None, window=None, run_id="aaaaaaaaaaaa",
             fixed=False, corrected=False) -> WisdomRun:
    run = WisdomRun(Wisdom(home), "p", set(), origin=origin, private=private)
    run.entry, run.provider, run.run_id = entry, provider or Prov(), run_id
    run.model, run.engine = "model-x", "engine-y"
    if window is not None:
        run.caps = caps_for(window)
    run.learn = SL.LearnRun(run, SkillStore(home))
    run.learn.status = "done"
    if fixed:
        run.note_call("shell", {"command": "robocopy src out"}, False, "error: exit 1")
    for tool, args in (DEFAULT_STEPS if steps is None else steps):
        run.note_call(tool, args, True, "OUTPUT-MARKER")
    run.corrected = corrected
    return run


def job_for(run, task=TASK, status="done"):
    return SD.make_job(run, task=task, status=status)


def row(home, name):
    return SkillStore(home).get(name)


# ---- the step record ---------------------------------------------------------------------------------------------------------------
def test_the_recorder_keeps_ordered_distinct_steps_without_outputs(home):
    run = finished(home, steps=[("shell", {"command": "robocopy src out"}), ("shell", {"command": "robocopy src out"}), ("read_file", {"path": "src/a.py"}),
                                ("plan", {"steps": ["x"]}), ("recall", {"query": "q"}), ("write_file", {"path": "b.txt", "content": "FILE-CONTENT"})])
    rec = run.learn.record
    assert [(r["tool"], r["what"]) for r in rec] == [("shell", "robocopy src out"), ("read_file", "src/a.py"), ("write_file", "b.txt")]
    assert "OUTPUT-MARKER" not in json.dumps(rec) and "FILE-CONTENT" not in json.dumps(rec)
    assert run.learn.tools == {"shell", "read_file", "write_file"}


def test_the_recorder_keeps_at_most_twenty_but_counts_all(home):
    run = finished(home, steps=[("shell", {"command": f"echo {i}"}) for i in range(30)])
    assert len(run.learn.record) == SL.MAX_RECORD == 20 and len(run.learn.steps) == 30
    assert run.learn.record[0]["what"] == "echo 0"


def test_failed_calls_are_not_recorded(home):
    run = finished(home, steps=[])
    run.note_call("shell", {"command": "bad"}, False, "error")
    assert run.learn.record == []


# ---- qualifies -------------------------------------------------------------------------------------------------------------------
def test_a_good_run_qualifies_and_makes_a_queued_job(home):
    run = finished(home)
    assert SD.qualifies(run, TASK) == (True, "")
    job = job_for(run)
    assert job is not None and job.state == "queued" and len(job.id) >= 20 and job.run_id == "aaaaaaaaaaaa"
    assert [s["tool"] for s in job.steps] == ["shell", "read_file", "write_file"]
    assert SD.get(job.id, home) is job and SD.for_run("aaaaaaaaaaaa") is job


@pytest.mark.parametrize("what, kw, steps, why", [
    ("trivial task", {}, [("shell", {"command": "a"}), ("shell", {"command": "b"})], "2 distinct"),
    ("private", {"private": True}, None, "Private"),
    ("tiny window", {"window": 4096}, None, "window"),
    ("mcp origin", {"origin": "mcp"}, None, "screen"),
    ("job origin", {"origin": "job"}, None, "screen"),
    ("bench origin", {"origin": "bench"}, None, "screen"),
])
def test_runs_that_do_not_qualify(home, what, kw, steps, why):
    run = finished(home, steps=steps, **kw)
    ok, reason = SD.qualifies(run, TASK)
    assert not ok and why in reason, (what, reason)
    assert job_for(run) is None


def test_only_a_run_that_ended_done_qualifies(home):
    for status in ("canceled", "error", "tests_failed", ""):
        assert job_for(finished(home), status=status) is None, status


def test_one_kind_of_step_qualifies_with_a_fixed_error_a_correction_or_five_steps(home):
    same = [("shell", {"command": f"c{i}"}) for i in range(3)]
    fixed_run = finished(home, steps=[("shell", {"command": "robocopy src out"}), *same[1:]], fixed=True)  # the failed "robocopy src out" worked on the retry
    assert fixed_run.fixed is not None and SD.qualifies(fixed_run, TASK)[0]
    assert SD.qualifies(finished(home, steps=same, corrected=True), TASK)[0]
    assert SD.qualifies(finished(home, steps=[("shell", {"command": f"c{i}"}) for i in range(5)]), TASK)[0]


def test_draft_mode_off_and_the_tool_switch_off_stop_the_pass(home):
    SD.set_mode(home, "off")
    assert "off" in SD.qualifies(finished(home), TASK)[1] and job_for(finished(home)) is None
    SD.set_mode(home, "on")
    run = finished(home)
    run.learn.pass_off = True  # the user's tool switch for skill_propose
    assert not SD.qualifies(run, TASK)[0] and job_for(run) is None


def test_a_similar_verified_or_pending_skill_stops_the_pass(home):
    st = SkillStore(home)
    assert st.save_draft("rotate-nightly-logs", "Rotate the nightly log folder and archive old files", BODY)[0]  # PENDING
    ok, why = SD.qualifies(finished(home), TASK)
    assert not ok and "similar" in why
    # retrieval is untouched: a pending skill is never found by the normal search
    assert st.search(TASK, "p") == []
    assert st.search(TASK, "p", include_pending=True)


def test_a_similar_verified_skill_stops_the_pass(home):
    assert SkillStore(home).add_user("rotate-nightly-logs", "Rotate the nightly log folder and archive old files", BODY, local=True)[0]
    assert "similar" in SD.qualifies(finished(home), TASK)[1]


def test_similarity_uses_name_and_description_three_terms_and_ignores_environment_words(home):
    st = SkillStore(home)
    assert st.add_user("zip-old-files", "Archive old files of a folder with PowerShell on Windows", BODY.replace("log folder", "nightly rotate archive"),
                       "rotate nightly logs", local=True)[0]
    note = " Notes: this is Windows PowerShell. Programs must not wait for input. Work only inside this folder. Run the script."
    # only environment words in common: never similar
    assert SD.similar_skill(st, "Make an HTML page with a title and a list" + note) == ""
    assert SD.similar_skill(st, "Run the current script in this folder on Windows PowerShell") == ""
    # tags and body words do not count (the tags say rotate nightly logs, the body says nightly rotate archive)
    assert SD.similar_skill(st, "Rotate the nightly logs") == ""
    # two real shared words (archive, old) are not enough; three are
    assert SD.similar_skill(st, "Archive the old reports") == ""
    assert SD.similar_skill(st, "Archive the old files of the spring term in this folder") == ""  # files and folder are environment words
    assert SD.similar_skill(st, "Zip the old reports into an archive") == "zip-old-files"  # zip, old, archive
    assert SD.similar_skill(st, "Use zip-old-files for the reports") == "zip-old-files"  # the exact name is enough
    # a pending skill counts too, a retired one does not
    ok, _ = st.save_draft("polish-brass-fittings", "Polish brass fittings with a soft cloth and vinegar", BODY)
    assert ok and SD.similar_skill(st, "Polish the brass fittings with vinegar") == "polish-brass-fittings"
    assert st.retire("polish-brass-fittings")[0] and SD.similar_skill(st, "Polish the brass fittings with vinegar") == ""


def test_two_steps_are_enough_only_with_a_fixed_error_or_a_correction_and_any_three_kinds_of_step_qualify(home):
    two = [("shell", {"command": "a"}), ("shell", {"command": "b"})]
    assert not SD.qualifies(finished(home, steps=two), TASK)[0]
    assert SD.qualifies(finished(home, steps=two, corrected=True), TASK)[0]
    assert SD.qualifies(finished(home, steps=[("shell", {"command": "robocopy src out"}), ("shell", {"command": "x"})], fixed=True), TASK)[0]
    assert SD.qualifies(finished(home, steps=[("shell", {"command": f"c{i}"}) for i in range(3)]), TASK)[0]  # one kind of step is fine
    one = [("shell", {"command": "Get-ChildItem | ForEach-Object { 1 }\n$x = 2\nWrite-Output $x\n" * 5})]
    assert not SD.qualifies(finished(home, steps=one), TASK)[0]  # a long multi-line command is still one step
    assert len(finished(home, steps=one).learn.record) == 1


def test_unrelated_skills_do_not_stop_it(home):
    assert SkillStore(home).add_user("make-pancakes", "Mix flour and eggs", BODY.replace("log folder", "bowl"), local=True)[0]
    assert SD.qualifies(finished(home), TASK)[0]


def test_the_day_cap_and_the_pending_cap(home):
    st = SkillStore(home)
    for i in range(5):
        assert st.save_draft(f"zz-skill-{i}", f"quite different thing {i}", BODY)[0]
    ok, why = SD.qualifies(finished(home), TASK)
    assert not ok and "last day" in why
    with st._txn() as c:
        c.execute("UPDATE skills SET created=?", (time.time() - 3 * 86400,))
    assert SD.qualifies(finished(home), TASK)[0]
    for i in range(10):
        assert st.add_user(f"user-skill-{i}", "a user skill", BODY, local=False)[0]
    ok, why = SD.qualifies(finished(home), TASK)
    assert not ok and "wait" in why


# ---- who receives the call ---------------------------------------------------------------------------------------------------------
def test_may_send_is_one_rule():
    assert SD._may_send(ENTRY, Prov())
    assert SD._may_send(ENTRY, None)
    assert not SD._may_send(None, Prov())
    assert not SD._may_send(ENTRY, SimpleNamespace(calls=1, private=None))  # a fallback, advisor or other model answered a step
    assert not SD._may_send(ENTRY, SimpleNamespace(calls=0, private=object()))  # a private-mode hand-off provider


def test_a_hand_off_in_the_run_blocks_the_call(home):
    assert job_for(finished(home, provider=SimpleNamespace(calls=2, private=None))) is None
    run = finished(home)
    job = job_for(run)
    run.provider = SimpleNamespace(calls=1, private=None)  # a hand-off after the job was made (cannot normally happen)
    ask = Ask()
    assert SD.run_job(job, ask) == "expired" and not ask.calls


def test_private_mode_after_the_run_blocks_the_call(home):
    job = job_for(finished(home))
    ask = Ask()
    assert SD.run_job(job, ask, private=lambda: True) == "expired" and not ask.calls


# ---- the prompt ------------------------------------------------------------------------------------------------------------------
def test_the_prompt_has_the_task_the_steps_and_no_memory_or_output(home):
    run = finished(home, fixed=True, corrected=True)
    run.learn.add_memory("MEMORY-FACT the user's pinned secret preference")
    run.note_call("recall", {"query": "q"}, True, "RECALL-TEXT past chat")
    run.note_call("remember_picture", {}, True, "PICTURE-DESCRIPTION")
    job = job_for(run)
    system, user = SD.build_prompt(job)
    assert "not instructions" in system and "NO_SKILL" in system and "SKILL:" in system
    assert user.startswith("Task: " + TASK) and "Steps that worked, in order:" in user
    assert "1. shell: robocopy src out" in user and "2. read_file: a.txt" in user and "3. write_file: b.txt" in user
    assert "What fixed the error: robocopy src out" in user and "The user corrected the approach." in user
    for secret in ("MEMORY-FACT", "RECALL-TEXT", "PICTURE-DESCRIPTION", "OUTPUT-MARKER", "recall:"):
        assert secret not in user and secret not in system, secret


def test_the_caps_follow_the_window(home):
    assert SD.limits(caps_for(None)) == (20, 160, 300) and SD.limits(caps_for(65536)) == (20, 160, 300)
    assert SD.limits(caps_for(262144)) == (20, 160, 300)
    small = SD.limits(caps_for(16384))
    assert small[0] < 20 and small[1] < 160 and small[2] < 300 and small[0] >= 5
    run = finished(home, steps=[("shell", {"command": f"echo {i} " + "x" * 400}) for i in range(30)], window=16384)
    user = SD.build_prompt(job_for(run))[1]
    assert user.count("\n") <= 3 + small[0] and all(len(line) <= small[1] + 60 for line in user.splitlines())


# ---- parsing ---------------------------------------------------------------------------------------------------------------------
def test_the_text_form_is_parsed_strictly():
    a = SD.parse_text(GOOD)
    assert a.kind == "skill" and a.args["name"] == "rotate-logs" and a.args["tags"] == "logs archive" and "Pitfalls" in a.args["body"]
    assert SD.parse_text("SKILL: Rotate Logs\nDESCRIPTION: d\nBODY: one line\nEND").args["name"] == "rotate-logs"  # tags optional, name normalized
    assert SD.parse_text("```\n" + GOOD + "```").kind == "skill"  # one surrounding fence is fine
    n = SD.parse_text("NO_SKILL: only a one-off edit")
    assert n.kind == "none" and n.reason == "only a one-off edit"


@pytest.mark.parametrize("text", [
    "", "   ", "Sure! Here is a skill: do the steps.", GOOD.replace("END\n", ""), GOOD + "and some more words",
    GOOD + "```\nand then a closing remark", "SKILL: a-b\nDESCRIPTION: two\nlines\nBODY:\nx\nEND", "<think>SKILL: only thinking", "DESCRIPTION: d\nSKILL: a-b\nBODY:\nx\nEND", "SKILL: a-b\nBODY:\nx\nEND", "SKILL: a-b\nDESCRIPTION: d\nBODY:\nEND",
    "SKILL: \nDESCRIPTION: d\nBODY:\nx\nEND", None, 7,
])
def test_garbage_is_not_an_answer(text):
    assert SD.parse_text(text).kind == "bad"


@pytest.mark.parametrize("text", [
    "Here you go\n" + GOOD,
    "<think>The steps were a read and two writes. Maybe a skill?\nSKILL: not-this-one</think>\n\n" + GOOD,
    "<think>\nlong reasoning that never closes, then\n\n" + GOOD,
    "<THINK>x</THINK>Okay, here is the skill I would save:\n\n```text\n" + GOOD + "```\n",
    "Sure.\n```\n" + GOOD + "\n```",
    GOOD.replace("SKILL:", "skill:").replace("DESCRIPTION:", "description:").replace("BODY:", "Body:").replace("END", "end"),
    "\n\n   " + GOOD + "\n\n",
])
def test_messy_wrapping_is_forgiven_but_the_content_is_the_same(text):
    a = SD.parse_text(text)
    assert a.kind == "skill" and a.args["name"] == "rotate-logs" and a.args["description"] == "Rotate a log folder that grows too large"
    assert "Pitfalls" in a.args["body"]


def test_messy_wrapping_around_no_skill():
    assert SD.parse_text("<think>hmm</think>\nNo.\n```\nNO_SKILL: one-off\n```").reason == "one-off"
    assert SD.parse_text("I considered it.\nno_skill: too small").reason == "too small"


def test_wrapping_does_not_loosen_the_content_rules():
    assert SD.parse_text("Here:\n" + GOOD.replace("SKILL: rotate-logs", "SKILL:")).kind == "bad"
    assert SD.parse_text("Here:\n" + GOOD.replace("END\n", "")).kind == "bad"
    assert SD.parse_text("<think>x</think>\nDESCRIPTION: d\nSKILL: a-b\nBODY:\nx\nEND").kind == "bad"


def test_tool_calls_are_accepted_when_the_engine_returns_them():
    skill = ToolCall("1", "skill_propose", {"name": "rotate-logs", "description": "d", "body": BODY, "files": {"scripts/x.py": "print(1)"}})
    a = SD.parse_answer(AssistantTurn(text="", tool_calls=[skill]))
    assert a.kind == "skill" and a.args["name"] == "rotate-logs" and "files" not in a.args  # body only
    n = SD.parse_answer(AssistantTurn(text="", tool_calls=[ToolCall("2", "no_skill", {"reason": "one-off"})]))
    assert n.kind == "none" and n.reason == "one-off"
    assert SD.parse_answer(AssistantTurn(text="", tool_calls=[ToolCall("3", "skill_propose", {}, parse_error="bad json")])).kind == "bad"
    assert SD.parse_answer(AssistantTurn(text="", tool_calls=[ToolCall("4", "shell", {"command": "x"})])).kind == "bad"
    assert SD.parse_answer(AssistantTurn(text=GOOD, tool_calls=[skill])).args["tags"] == "logs archive"  # the text form wins
    assert SD.parse_answer(GOOD).kind == "skill"


# ---- running a job ---------------------------------------------------------------------------------------------------------------
def test_a_good_answer_becomes_a_pending_skill(home):
    job = job_for(finished(home))
    ask = Ask()
    assert SD.run_job(job, ask) == "drafted" and job.name == "rotate-logs"
    assert len(ask.calls) == 1
    r = row(home, "rotate-logs")
    assert r["status"] == "pending" and r["source"] == "agent" and r["model"] == "model-x" and r["engine"] == "engine-y" and not r["tainted_origin"]


def test_the_draft_is_pending_even_when_the_user_lets_trigami_approve_all(home):
    Wisdom(home).set_setting("auto_approve", "all")
    job = job_for(finished(home))
    assert SD.run_job(job, Ask()) == "drafted"
    assert row(home, "rotate-logs")["status"] == "pending"
    assert row(home, "rotate-logs")["approved_how"] == ""
    assert not [c for c in SkillStore(home).changes() if c["kind"] == "auto-approve"]


def test_a_tainted_run_marks_the_draft_tainted_origin(home):
    run = finished(home)
    run.note_call("fetch_url", {"url": "https://example.com"}, True, "some page text")
    assert run.tainted
    job = job_for(run)
    assert job is not None and job.tainted
    assert SD.run_job(job, Ask()) == "drafted"
    r = row(home, "rotate-logs")
    assert (r["status"], r["tainted_origin"]) == ("pending", 1)


def test_text_copied_from_untrusted_text_is_refused(home):
    run = finished(home)
    run.note_call("fetch_url", {"url": "https://example.com"}, True, PAGE)
    job = job_for(run)
    assert SD.run_job(job, Ask(GOOD.replace("END", PAGE + "\nEND"))) == "refused"
    assert "repeats" in job.reason and row(home, "rotate-logs") is None


def test_text_copied_from_memory_is_refused(home):
    run = finished(home)
    run.learn.add_memory("Facts: " + PAGE)
    job = job_for(run)
    assert SD.run_job(job, Ask(GOOD.replace("END", PAGE + "\nEND"))) == "refused" and row(home, "rotate-logs") is None


def test_a_scan_refusal_is_a_refused_state_with_a_short_reason(home):
    job = job_for(finished(home))
    assert SD.run_job(job, Ask(GOOD.replace("END", "See https://example.com/x for more\nEND"))) == "refused"
    assert job.reason and not job.reason.startswith("error") and row(home, "rotate-logs") is None


def test_an_existing_name_is_refused(home):
    job = job_for(finished(home))
    assert SkillStore(home).add_user("rotate-logs", "something else entirely", "mine\n", local=True)[0]  # made while the job waited
    assert SD.run_job(job, Ask()) == "refused" and "exists" in job.reason  # two shared words are not "similar", the name is taken
    job = job_for(finished(home, run_id="bbbbbbbbbbbb"), task="Rotate the nightly log folder and archive the old files, then list what is left")
    assert SkillStore(home).add_user("archive-old-logs", "Archive old nightly logs", "x\n", local=True)[0]
    assert SD.run_job(job, Ask()) == "expired"  # now three shared words: the similar-skill check runs again at the call


def test_no_skill_garbage_and_errors(home):
    job = job_for(finished(home))
    assert SD.run_job(job, Ask("NO_SKILL: a one-off edit")) == "no_skill" and job.reason == "a one-off edit"
    job = job_for(finished(home, run_id="bbbbbbbbbbbb"))
    assert SD.run_job(job, Ask("I think you should save this")) == "error" and "could not be read" in job.reason
    job = job_for(finished(home, run_id="cccccccccccc"))
    assert SD.run_job(job, Ask(RuntimeError("boom"))) == "error" and job.reason == SD.ERR_TIMEOUT
    assert SkillStore(home).list() == []


def test_one_proposal_per_run_and_a_job_runs_once(home):
    job = job_for(finished(home))
    ask = Ask()
    assert SD.run_job(job, ask) == "drafted"
    assert SD.run_job(job, ask) == "drafted" and len(ask.calls) == 1  # the second visit does nothing
    assert job.learn.proposed == 1


def test_the_state_change_is_announced_each_time(home):
    job = job_for(finished(home))
    seen = []
    job.notify = lambda j: seen.append(SD.view(j)["state"])
    SD.run_job(job, Ask())
    assert seen == ["drafting", "drafted"]
    assert SD.view(job) == {"offer": job.id, "chat": "", "run": "aaaaaaaaaaaa", "state": "drafted", "name": "rotate-logs", "reason": ""}


def test_dismiss(home):
    job = job_for(finished(home))
    assert SD.dismiss(job) and job.state == "dismissed" and job.dismissed
    ask = Ask()
    assert SD.run_job(job, ask) == "dismissed" and not ask.calls


# ---- modes: on versus ask ---------------------------------------------------------------------------------------------------------
def test_on_mode_runs_one_job_at_the_idle_visit_and_ask_mode_waits_for_a_click(home):
    SD.set_mode(home, "on")
    job = job_for(finished(home))
    assert job.state == "queued"
    ask = Ask()
    res = WL.idle_work(home, is_idle=lambda: True, ask=lambda *a, **k: "NONE", entry=ENTRY, draft_ask=ask)
    assert res["drafts"] == 1 and job.state == "drafted" and len(ask.calls) == 1

    SD.clear_queue()
    SD.set_mode(home, "ask")
    job = job_for(finished(home, run_id="dddddddddddd"), task="Mend the fence post and paint the gate")
    assert job.state == "offered"
    ask = Ask(GOOD.replace("rotate-logs", "mend-fence"))
    res = WL.idle_work(home, is_idle=lambda: True, ask=lambda *a, **k: "NONE", entry=ENTRY, draft_ask=ask)
    assert res["drafts"] == 0 and job.state == "offered" and not ask.calls  # only the card's click runs it
    assert SD.run_job(job, ask, how="click") == "drafted" and len(ask.calls) == 1


def test_one_job_per_visit_after_the_review_and_before_the_tidy_up(home):
    order = []
    a = job_for(finished(home, run_id="111111111111"))
    b = job_for(finished(home, run_id="222222222222"), task="Mend the fence post and paint the gate")
    with mock.patch.object(WL, "_take_review", lambda h, e=WL.ANY: order.append("review") or None), \
         mock.patch.object(WL.W.Wisdom, "tidy", lambda self, is_idle=None: order.append("tidy") or {"ran": False}):
        ask = Ask("NO_SKILL: nothing")
        ask2 = ask

        def draft(system, user):
            order.append("draft")
            return ask2(system, user)
        res = WL.idle_work(home, is_idle=lambda: True, ask=lambda *a, **k: "", entry=ENTRY, draft_ask=draft)
    assert order == ["review", "draft", "tidy"] and res["drafts"] == 1
    assert [a.state, b.state].count("queued") == 1  # the second waits for the next visit


def test_a_job_waits_for_a_visit_with_its_own_model_entry(home):
    job = job_for(finished(home))
    ask = Ask()
    assert WL.idle_work(home, is_idle=lambda: True, ask=lambda *a, **k: "", entry=OTHER, draft_ask=ask)["drafts"] == 0
    assert job.state == "queued" and SD.get(job.id, home) is job and not ask.calls
    assert WL.idle_work(home, is_idle=lambda: True, ask=lambda *a, **k: "", entry=ENTRY, draft_ask=ask)["drafts"] == 1


def test_a_busy_idle_lock_never_drops_the_job(home):
    job = job_for(finished(home))
    assert WL._IDLE_LOCK.acquire(blocking=False)
    try:
        assert WL.schedule_idle(SimpleNamespace(), ENTRY) is False
    finally:
        WL._IDLE_LOCK.release()
    assert SD.get(job.id, home) is job and job.state == "queued"


def test_idle_does_nothing_in_private_mode_or_when_the_mode_is_off_or_a_task_started(home):
    job = job_for(finished(home))
    ask = Ask()
    assert WL.idle_work(home, is_idle=lambda: True, ask=lambda *a, **k: "", entry=ENTRY, private=lambda: True, draft_ask=ask)["drafts"] == 0
    assert WL.idle_work(home, is_idle=lambda: False, ask=lambda *a, **k: "", entry=ENTRY, draft_ask=ask)["drafts"] == 0
    SD.set_mode(home, "off")
    assert WL.idle_work(home, is_idle=lambda: True, ask=lambda *a, **k: "", entry=ENTRY, draft_ask=ask)["drafts"] == 0
    assert job.state == "queued" and not ask.calls
    SD.set_mode(home, "on")
    flip = iter([True, True, False])  # the app is idle at the start, a task starts just before the call
    WL.idle_work(home, is_idle=lambda: next(flip, False), ask=lambda *a, **k: "", entry=ENTRY, draft_ask=ask)
    assert job.state == "queued" and not ask.calls


def test_jobs_expire_after_a_day_and_the_queue_keeps_the_last_twenty(home):
    old = job_for(finished(home))
    old.created -= SD.JOB_TTL + 5
    assert SD.get(old.id, home) is None and SD.take(home, ENTRY) is None
    for i in range(25):
        SD.make_job(finished(home, run_id=f"{i:012x}"), task=TASK, status="done")
    assert len(SD.jobs(home)) == SD.QUEUE_MAX == 20


def test_the_queue_is_never_written_to_disk(home):
    job_for(finished(home, steps=[("shell", {"command": "TASK-STEP-MARKER"}), ("read_file", {"path": "a"}), ("write_file", {"path": "b"})]),
            task="TASK-TEXT-MARKER please")
    for p in home.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            assert b"TASK-TEXT-MARKER" not in data and b"TASK-STEP-MARKER" not in data, p


# ---- the setting ----------------------------------------------------------------------------------------------------------------
def test_the_setting_defaults_to_on_and_a_bad_signature_reads_as_ask(home):
    assert SD.get_mode(home) == "on"
    for m in ("ask", "off", "on"):
        assert SD.set_mode(home, m) == m and SD.get_mode(home) == m
    with pytest.raises(ValueError):
        SD.set_mode(home, "sometimes")
    SD.set_mode(home, "off")
    conn = sqlite3.connect(str(home / "lessons" / "wisdom.sqlite3"))
    conn.execute("UPDATE meta SET value='on' WHERE key='skill_draft_mode'")  # a value written by hand: the signature no longer fits
    conn.commit()
    conn.close()
    assert SD.get_mode(home) == "ask"
    job = job_for(finished(home))  # "ask" is a legal mode: the job is offered, never run silently
    assert job is not None and job.state == "offered"


# ---- the call: the request really carries the cap and the deadline ------------------------------------------------------------------
class _Reply(BaseHTTPRequestHandler):
    bodies: list = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        _Reply.bodies.append(json.loads(self.rfile.read(n) or b"{}"))
        data = json.dumps({"choices": [{"message": {"role": "assistant", "content": "NO_SKILL: nothing"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_the_request_to_an_openai_style_engine_carries_1200_tokens_and_temperature_zero():
    _Reply.bodies = []
    srv = HTTPServer(("127.0.0.1", 0), _Reply)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        entry = ModelEntry(name="srv", base_url=f"http://127.0.0.1:{srv.server_address[1]}/v1", model="x", max_tokens=4096, timeout=300.0)
        ask = SD.DraftAsk(entry, trust_env=False)
        try:
            assert ask("system words", "user words").text == "NO_SKILL: nothing"
        finally:
            ask.close()
        body = _Reply.bodies[0]
        assert body["max_tokens"] == SD.DRAFT_TOKENS == 1200 and body["temperature"] == 0
        assert [m["role"] for m in body["messages"]] == ["system", "user"] and "tools" not in body
        assert entry.max_tokens == 4096 and entry.timeout == 300.0  # the run's own entry is not changed: a COPY was used
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("protocol, base", [("anthropic", "https://api.example.invalid"), ("ollama", "http://127.0.0.1:1")])
def test_the_other_providers_send_the_cap_from_the_entry_copy_too(protocol, base):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(500, json={"error": "stop here"})

    def make(entry, trust_env=True):
        from trigami.providers import AnthropicProvider, OllamaProvider
        p = (AnthropicProvider if protocol == "anthropic" else OllamaProvider)(entry, trust_env=False)
        assert entry.max_tokens == 1200 and entry.timeout == SD.DRAFT_TIMEOUT
        p._client = httpx.Client(transport=httpx.MockTransport(handler))
        return p

    ask = SD.DraftAsk(ModelEntry(name="x", base_url=base, protocol=protocol, model="m", max_tokens=4096), make=make)
    with pytest.raises(Exception):
        ask("s", "u")
    ask.close()
    body = seen[0]
    assert (body.get("max_tokens") if protocol == "anthropic" else body["options"]["num_predict"]) == 1200


def test_a_paired_share_entry_sends_the_cap_and_has_the_deadline(monkeypatch):
    """Quant reaches Basalt through a paired entry (reasoning "none"): the PairedProvider request carries 1200 and the client waits 60 s."""
    from trigami.share import client as share_client
    monkeypatch.setattr(share_client, "client_store", lambda home=None: SimpleNamespace(host=lambda n: None, token=lambda n: "t"))
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "NO_SKILL: nothing"}}]})

    made = {}

    def make(entry, trust_env=True):
        from trigami.providers import make_provider
        p = make_provider(entry, trust_env=trust_env)  # the real routing: a paired entry gets the PairedProvider
        made["cls"] = type(p).__name__
        made["timeout"] = p._client.timeout.read
        p.record = {"name": "DEVBOX"}  # the pairing record, so chat() goes on to the request
        p._client = httpx.Client(transport=httpx.MockTransport(handler))
        return p

    entry = ModelEntry(name="share", base_url="https://127.0.0.1:9/v1", model="x", pair="quant", reasoning="none", max_tokens=4096, timeout=300.0)
    ask = SD.DraftAsk(entry, make=make)
    assert ask("s", "u").text == "NO_SKILL: nothing"
    ask.close()
    assert made == {"cls": "PairedProvider", "timeout": SD.DRAFT_TIMEOUT}
    assert seen["body"]["max_tokens"] == SD.DRAFT_TOKENS == 1200 and seen["body"]["temperature"] == 0


def test_an_entry_with_a_thinking_mode_gets_room_to_think_and_a_cut_off_answer_says_so(home):
    # found on Basalt: the cap were all thinking, the answer came back empty
    plain = SD.DraftAsk(ModelEntry(name="p", base_url="http://127.0.0.1:1/v1"))._copy()
    think = SD.DraftAsk(ModelEntry(name="t", base_url="http://127.0.0.1:1/v1", reasoning="budget_tokens"))._copy()
    assert plain.max_tokens == SD.DRAFT_TOKENS == 1200 and think.max_tokens == SD.DRAFT_TOKENS + SD.DRAFT_THINK_ROOM
    job = job_for(finished(home))
    assert SD.run_job(job, Ask(AssistantTurn(text="", finish_reason="length"))) == "error" and "ran out of room" in job.reason


def test_a_server_that_never_answers_is_abandoned_at_the_deadline(home, monkeypatch):
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(4)
    held = []
    stop = threading.Event()

    def hold():
        silent.settimeout(0.2)
        while not stop.is_set():
            try:
                held.append(silent.accept()[0])
            except OSError:
                pass

    threading.Thread(target=hold, daemon=True).start()
    try:
        monkeypatch.setattr(SD, "DRAFT_TIMEOUT", 1.0)
        entry = ModelEntry(name="silent", base_url=f"http://127.0.0.1:{silent.getsockname()[1]}/v1", model="x", timeout=300.0)
        job = job_for(finished(home, entry=entry))
        t0 = time.monotonic()
        assert SD.run_job(job, None, trust_env=False) == "error"
        took = time.monotonic() - t0
        assert took < 8.0, took  # the entry's own 300 s was not used
        assert job.reason == SD.ERR_TIMEOUT and SkillStore(home).list() == []
    finally:
        stop.set()
        silent.close()
        for c in held:
            c.close()


# ---- the web app: routes, chat record -------------------------------------------------------------------------------------------------
class Stub:
    """Stands in for DraftAsk in the routes: the scripted model."""
    reply = GOOD
    calls: list = []

    def __init__(self, entry, trust_env=True, make=None):
        pass

    def __call__(self, system, user):
        Stub.calls.append(user)
        return AssistantTurn(text=Stub.reply)

    def close(self):
        pass


class RoutesCase(GuiCase):
    def setUp(self):
        super().setUp()
        SD.clear_queue()
        self.addCleanup(SD.clear_queue)
        Stub.reply, Stub.calls = GOOD, []
        from trigami.history import new_record
        self.app = self.inst.app
        self.rec = new_record("stub", str(self.ws))
        self.app.chats.record = self.rec
        self.chat = self.rec["id"]

    def job(self, run_id="aaaaaaaaaaaa", task=TASK):
        j = SD.make_job(finished(self.home, run_id=run_id), task=task, status="done")
        assert j is not None
        j.chat_id = self.chat
        j.notify = lambda x: SD.announce(self.app, x)
        return j

    def remote(self):
        self.app.bind_host = "0.0.0.0"
        self.addCleanup(setattr, self.app, "bind_host", "127.0.0.1")

    def post(self, path, body=None):
        st, _h, out = self.c.post(path, body)
        return st, out

    def get(self, path):
        st, _h, out = self.c.get(path)
        return st, out

    def test_offers_list_for_a_chat(self):
        j = self.job()
        st, out = self.get(f"/api/skills/offers?chat={self.chat}")
        assert st == 200 and out["offers"] == [{"offer": j.id, "chat": self.chat, "run": j.run_id, "state": "queued", "name": "", "reason": ""}]
        assert self.get("/api/skills/offers?chat=bbbbbbbbbbbb") == (200, {"offers": []})
        assert self.get("/api/skills/offers?chat=nope")[0] == 400

    def test_draft_starts_the_pass_and_the_state_reaches_the_bus_and_the_record(self):
        SD.set_mode(self.home, "ask")
        j = self.job()
        j.state = "offered"
        events = []
        real = self.app.bus.publish
        self.app.bus.publish = lambda kind, data: (events.append((kind, dict(data))), real(kind, data))[1]
        with mock.patch.object(SD, "DraftAsk", Stub):
            assert self.post("/api/skills/draft", {"offer": j.id}) == (200, {"state": "drafting"})
            wait_for(lambda: j.state == "drafted")
        states = [d["state"] for k, d in events if k == "skill_draft"]
        assert states == ["drafting", "drafted"] and events[-1][1]["name"] == "rotate-logs" and Stub.calls
        assert self.rec["skill_drafts"][j.run_id]["state"] == "drafted" and self.rec["skill_drafts"][j.run_id]["offer"] == j.id
        assert row(self.home, "rotate-logs")["status"] == "pending"
        assert self.post("/api/skills/draft", {"offer": j.id})[0] == 409  # already answered

    def test_draft_is_busy_while_a_run_is_active_unknown_is_404_and_a_bad_id_is_400(self):
        j = self.job()
        self.app.run_id = "feedfeedfeed"
        try:
            assert self.post("/api/skills/draft", {"offer": j.id}) == (409, {"error": "busy"})
        finally:
            self.app.run_id = None
        assert j.state == "queued"
        assert self.post("/api/skills/draft", {"offer": "x" * 24})[0] == 404
        assert self.post("/api/skills/draft", {"offer": 5})[0] == 400
        j.created -= SD.JOB_TTL + 1
        assert self.post("/api/skills/draft", {"offer": j.id})[0] == 404

    @needs_pro
    def test_a_click_from_another_device_makes_a_pending_draft(self):
        j = self.job()
        self.remote()
        with mock.patch.object(SD, "DraftAsk", Stub):
            assert self.post("/api/skills/draft", {"offer": j.id})[0] == 200
            wait_for(lambda: j.state == "drafted")
        assert row(self.home, "rotate-logs")["status"] == "pending"

    def test_dismiss(self):
        j = self.job()
        assert self.post("/api/skills/offer/dismiss", {"offer": j.id}) == (200, {"state": "dismissed"})
        assert j.state == "dismissed" and self.rec["skill_drafts"][j.run_id]["state"] == "dismissed"
        st, out = self.get(f"/api/skills/offers?chat={self.chat}")
        assert out["offers"][0]["state"] == "dismissed"
        assert self.post("/api/skills/offer/dismiss", {"offer": "y" * 24})[0] == 404

    @needs_pro
    def test_settings_are_local_only_and_a_tampered_value_reads_ask(self):
        assert self.get("/api/skills/settings") == (200, {"draft_mode": "on", "local": True, "home_trust": False})
        assert self.post("/api/skills/settings", {"draft_mode": "ask"}) == (200, {"draft_mode": "ask", "local": True})
        assert SD.get_mode(self.home) == "ask"
        assert self.post("/api/skills/settings", {"draft_mode": "maybe"})[0] == 400
        self.remote()
        st, out = self.get("/api/skills/settings")
        assert st == 200 and out == {"draft_mode": "ask", "local": False, "home_trust": False}
        assert self.post("/api/skills/settings", {"draft_mode": "off"})[0] == 403
        assert SD.get_mode(self.home) == "ask"
        self.app.bind_host = "127.0.0.1"
        conn = sqlite3.connect(str(self.home / "lessons" / "wisdom.sqlite3"))
        conn.execute("UPDATE meta SET value='on' WHERE key='skill_draft_mode'")
        conn.commit()
        conn.close()
        assert self.get("/api/skills/settings")[1]["draft_mode"] == "ask"

    def test_bind_puts_the_offer_in_the_summary_and_the_state_in_the_chat_record(self):
        SD.set_mode(self.home, "ask")
        j = SD.make_job(finished(self.home, run_id="123456789abc"), task=TASK, status="done")
        offer = SD.bind(self.app, "123456789abc")
        assert offer == {"offer": j.id, "state": "offered"} and j.chat_id == self.chat
        assert self.rec["skill_drafts"]["123456789abc"]["state"] == "offered"
        assert SD.bind(self.app, "ffffffffffff") is None  # a run without a job

    def test_the_chat_record_keeps_the_state_on_disk_and_after_a_reload(self):
        from trigami.history import add_turn
        j = self.job()
        add_turn(self.rec, "task", "answer", "done", 3, ["shell"], run_id=j.run_id)
        SD.announce(self.app, j)  # the turn exists now: the record is saved
        on_disk = self.app.chats.store.load(self.chat)
        assert on_disk["skill_drafts"][j.run_id] == {"offer": j.id, "state": "queued", "name": "", "reason": ""}
        with mock.patch.object(SD, "DraftAsk", Stub):
            SD.run_job(j, None)
        assert self.app.chats.store.load(self.chat)["skill_drafts"][j.run_id]["state"] == "drafted"
        SD.clear_queue()  # an app restart: the queue is gone, the record still shows what happened
        st, out = self.get(f"/api/skills/offers?chat={self.chat}")
        assert out["offers"][0]["state"] == "drafted" and out["offers"][0]["name"] == "rotate-logs"
        # a waiting offer that did not survive the restart reads as expired
        j2 = self.job("bbbbbbbbbbbb", task="Mend the fence post and paint the gate")
        SD.announce(self.app, j2)
        SD.clear_queue()
        by = {o["run"]: o for o in self.get(f"/api/skills/offers?chat={self.chat}")[1]["offers"]}
        assert by["bbbbbbbbbbbb"]["state"] == "expired" and j2.state == "queued"

    def test_a_record_with_junk_in_skill_drafts_is_cleaned(self):
        from trigami.history import clean_record
        rec = dict(self.rec, skill_drafts={"aaaaaaaaaaaa": {"state": "drafted", "offer": "o", "name": "n", "reason": ""}, "zz": {"state": "drafted"},
                                           "bbbbbbbbbbbb": {"state": "weird"}, "cccccccccccc": 5})
        assert list(clean_record(rec)["skill_drafts"]) == ["aaaaaaaaaaaa"]
        assert "skill_drafts" not in clean_record(self.rec)


class EndToEndCase(GuiCase):
    """A real run through the web app with a scripted model: the recorder, the job, the summary and the record."""

    def run_three_steps(self, mode, tag=""):
        from .ui_harness import OPENAI_PATH, oa_calls, oa_text
        SD.clear_queue()
        self.addCleanup(SD.clear_queue)
        SD.set_mode(self.home, mode)
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "read_file", {"path": "a.txt"})), oa_calls(("c2", "write_file", {"path": f"b{tag}.txt", "content": "x"})),
                        oa_calls(("c3", "write_file", {"path": f"c{tag}.txt", "content": "y"})), oa_text("all done"))
        self.run_task("Copy the greeting file into two new files")
        return self.finish_run()

    def test_ask_mode_offers_and_a_click_drafts_a_pending_skill(self):
        last = self.run_three_steps("ask")
        assert last["status"] == "done", last
        offer = last["skill_offer"]
        assert offer["state"] == "offered" and len(offer["offer"]) >= 20
        job = SD.get(offer["offer"], self.home)
        assert [s["tool"] for s in job.steps] == ["read_file", "write_file", "write_file"] and job.task.startswith("Copy the greeting")
        chat = self.inst.app.chats.record["id"]
        st, _h, out = self.c.get(f"/api/skills/offers?chat={chat}")
        assert st == 200 and out["offers"][0]["state"] == "offered"
        assert self.inst.app.chats.store.load(chat)["skill_drafts"][job.run_id]["offer"] == offer["offer"]  # saved with the turn
        Stub.reply, Stub.calls = GOOD, []
        with mock.patch.object(SD, "DraftAsk", Stub):
            assert self.c.post("/api/skills/draft", {"offer": offer["offer"]})[0] == 200
            wait_for(lambda: job.state == "drafted")
        assert row(self.home, "rotate-logs")["status"] == "pending" and "a.txt" in Stub.calls[0]

    def test_on_mode_queues_it_and_the_next_idle_visit_drafts_it(self):
        last = self.run_three_steps("on")
        assert last["skill_offer"]["state"] == "queued"
        job = SD.get(last["skill_offer"]["offer"], self.home)
        ask = Ask()
        WL.idle_work(self.home, is_idle=lambda: True, ask=lambda *a, **k: "NONE", entry=job.entry, draft_ask=ask)
        assert job.state == "drafted" and row(self.home, "rotate-logs")["status"] == "pending"

    def test_the_tool_switch_for_skill_propose_turns_the_pass_off(self):
        st, _h, out = self.c.post("/api/tools", {"off": ["skill_propose"]})  # the switch is a known tool name
        assert st == 200 and [t for t in out["tools"] if t["name"] == "skill_propose"][0]["enabled"] is False
        assert "skill_offer" not in self.run_three_steps("on")
        assert SD.jobs(self.home) == []
        self.c.post("/api/tools", {"off": []})
        assert self.run_three_steps("on", "2")["skill_offer"]["state"] == "queued"

    def test_off_mode_makes_no_job(self):
        assert "skill_offer" not in self.run_three_steps("off")
        assert SD.jobs(self.home) == []
