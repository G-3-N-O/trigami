"""Build 81 (1.18.0): the usage ledger labels the side calls it did not record before: compaction and fresh-start summaries
("summary"), skill drafts ("skill_draft"), Wisdom reviews ("wisdom") and job planning ("planner"). Counts and names only.
Scripted stub providers everywhere: no network, no real model, a temp config home."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import skills_draft as SD
from trigami import usage
from trigami import wisdom_learn as L
from trigami.job import planner as pl
from trigami.providers.base import AssistantTurn, make_timings
from trigami.registry import ModelEntry
from trigami.track import make_summarizer
from trigami.wisdom import Wisdom

from .stub_server import OPENAI_PATH, oa_text
from .test_build64_learn import ENTRY as LOCAL_ENTRY
from .test_build64_learn import failed_run
from .test_build66_skill_draft import GOOD, Ask, finished
from .test_track import TrackBase, call
from .test_track import usage as with_usage  # the stub's `usage` field helper (the name `usage` is the module here)

# Every key a side-call record may carry (the main steps add timing keys pn/pms/cn/dms; side calls never do).
KNOWN_KEYS = {"t", "ts", "run", "job", "model", "cloud", "fb", "caller", "project", "pt", "ct", "cached", "est", "secs", "purpose"}
SECRET_TASK = "Rotate the nightly ZQXV-4417 log folder and archive the old files"
CTX = {"project": "alpha", "run": "r81", "job": "j81", "caller": "you", "model": "m", "cloud": False}


def ledger_text(home) -> str:
    p = usage.ledger_path(Path(home))
    return p.read_text(encoding="utf-8") if p.exists() else ""


def purposes(home, purpose):
    return [r for r in usage.read_records(Path(home)) if r.get("t") == "call" and r.get("purpose") == purpose]


def ctx_for(home) -> dict:
    return dict(CTX, home=str(home))


def assert_clean(home, *secrets):
    text = ledger_text(home)
    for s in secrets:
        assert s not in text
    for r in usage.read_records(Path(home)):
        if r.get("purpose") in ("summary", "skill_draft", "wisdom", "planner"):
            assert set(r) <= KNOWN_KEYS | {"pn", "pms", "cn", "dms"}, set(r) - KNOWN_KEYS


# ---- 1. summaries --------------------------------------------------------------------------------------------------
class SummaryTests(TrackBase):
    GOAL = "summarize every ZQXV-4417 file in the workspace"

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "home"

    def recorder(self):
        return usage.Recorder(self.home, run="r81", caller="you", project="alpha", model="stub-model", cloud=False, job="j81")

    def script(self):
        out = [with_usage(call("native", i, "read_file", {"path": f"{n}.txt"}), t) for i, (n, t) in enumerate(zip("bcde", [100, 300, 799, 800]), 1)]
        return out + [oa_text("the model's summary"), oa_text("final answer")]

    def test_a_compaction_writes_a_summary_call_with_the_runs_names(self):
        self.stub.queue(OPENAI_PATH, *self.script())
        res = self.agent("native", context_window=1000, compact_at=80, keep_turns=2, usage=self.recorder()).run(self.GOAL)
        self.assertEqual(res.status, "done")
        summaries = purposes(self.home, "summary")
        self.assertEqual(len(summaries), 1)
        s = summaries[0]
        self.assertEqual((s["project"], s["run"], s["job"], s["caller"]), ("alpha", "r81", "j81", "you"))
        self.assertGreater(s["pt"], 0)
        # the five step calls (4 reads and the final answer) stay unlabeled
        mains = [r for r in usage.read_records(self.home) if r.get("t") == "call" and "purpose" not in r]
        self.assertEqual(len(mains), 5)
        assert_clean(self.home, "ZQXV-4417", "the model's summary", "file b")

    def test_no_recorder_means_no_ledger_and_the_same_compaction(self):
        self.stub.queue(OPENAI_PATH, *self.script())
        res = self.agent("native", context_window=1000, compact_at=80, keep_turns=2).run(self.GOAL)
        self.assertEqual(res.status, "done")
        self.assertEqual(ledger_text(self.home), "")
        self.assertEqual(len(self.stub.requests), 6)  # the same six requests as the plain compaction test

    def test_the_agent_hands_its_names_to_later_jobs(self):
        ag = self.agent("native", usage=self.recorder())
        ctx = ag._usage_ctx()
        self.assertEqual((ctx["project"], ctx["run"], ctx["job"], ctx["caller"], ctx["model"], ctx["cloud"]),
                         ("alpha", "r81", "j81", "you", "stub-model", False))
        self.assertEqual(ctx["home"], str(self.home))
        self.assertIsNone(self.agent("native")._usage_ctx())


def test_on_turn_gets_the_numbers_and_its_errors_are_swallowed():
    seen = []

    class P:
        def chat(self, messages, tools, **kw):
            return AssistantTurn(text="  sum  ", prompt_tokens=42)

    out = make_summarizer(P(), 2000, lambda t, n, s: seen.append((t.prompt_tokens, n > 0, s >= 0)))([{"role": "user", "content": "hi"}])
    assert out == "sum" and seen == [(42, True, True)]

    def boom(*a):
        raise RuntimeError("x")
    assert make_summarizer(P(), 2000, boom)([{"role": "user", "content": "hi"}]) == "sum"
    assert make_summarizer(P(), 2000)([{"role": "user", "content": "hi"}]) == "sum"  # the old call shape


# ---- 2. skill drafts and Wisdom reviews ---------------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def clean_queues(monkeypatch):
    monkeypatch.setattr(SD, "DEFAULT_MODE", "on")
    SD.clear_queue()
    L.clear_queue()
    yield
    SD.clear_queue()
    L.clear_queue()


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


def test_a_skill_draft_after_the_run_records_under_the_original_run(home):
    run = finished(home)
    job = SD.make_job(run, task=SECRET_TASK, status="done", usage_ctx=ctx_for(home))
    assert job is not None and job.usage_ctx["run"] == "r81"
    turn = AssistantTurn(text=GOOD, prompt_tokens=777, timings=make_timings(completion_n=55))
    assert SD.run_job(job, Ask(turn)) == "drafted"
    (rec,) = purposes(home, "skill_draft")
    assert (rec["project"], rec["run"], rec["job"], rec["caller"]) == ("alpha", "r81", "j81", "you")
    assert (rec["pt"], rec["ct"], rec["est"], rec["cloud"], rec["model"]) == (777, 55, False, False, "m")
    assert_clean(home, "ZQXV-4417", "rotate-logs", "make build", "a.txt")


def test_a_skill_draft_without_a_run_context_writes_nothing(home):
    job = SD.make_job(finished(home), task=SECRET_TASK, status="done")
    assert job is not None and job.usage_ctx is None
    assert SD.run_job(job, Ask()) == "drafted"
    assert ledger_text(home) == ""


def test_a_failed_draft_call_records_nothing(home):
    job = SD.make_job(finished(home), task=SECRET_TASK, status="done", usage_ctx=ctx_for(home))
    SD.run_job(job, Ask(RuntimeError("down")))
    assert ledger_text(home) == ""


def test_a_wisdom_review_records_under_the_original_run(home):
    w = Wisdom(home, clock=lambda: 1_800_000_000.0)
    r = failed_run(w)
    assert L.queue_review(r, task=SECRET_TASK, status="done", usage_ctx=ctx_for(home))
    (job,) = L.pending_reviews(home)
    assert job.usage_ctx["project"] == "alpha"
    prov = SimpleNamespace(chat=lambda m, t, **kw: AssistantTurn(text="NONE", prompt_tokens=500, timings=make_timings(completion_n=3)),
                           close=lambda: None)
    ask = L.ProviderAsk(LOCAL_ENTRY, make=lambda e, trust_env=True: prov)
    L.run_review(job, ask)
    (rec,) = purposes(home, "wisdom")
    assert (rec["project"], rec["run"], rec["caller"], rec["pt"], rec["est"]) == ("alpha", "r81", "you", 500, False)
    assert rec["model"] == "local-model" and rec["cloud"] is False
    assert_clean(home, "ZQXV-4417", "robocopy", "locked by another process")


def test_a_wisdom_review_with_a_plain_text_asker_is_estimated(home):
    w = Wisdom(home, clock=lambda: 1_800_000_000.0)
    assert L.queue_review(failed_run(w), task=SECRET_TASK, status="done", usage_ctx=ctx_for(home))
    (job,) = L.pending_reviews(home)
    L.run_review(job, lambda system, user, n: "NONE")
    (rec,) = purposes(home, "wisdom")
    assert rec["est"] is True and rec["pt"] > 0


def test_a_wisdom_review_without_a_run_context_writes_nothing(home):
    w = Wisdom(home, clock=lambda: 1_800_000_000.0)
    assert L.queue_review(failed_run(w), task=SECRET_TASK, status="done")
    (job,) = L.pending_reviews(home)
    assert job.usage_ctx is None
    L.run_review(job, lambda system, user, n: "NONE")
    assert ledger_text(home) == ""
    assert L.record_side_call(None, "wisdom", None, None, 10, 10, 0.1) is False


# ---- 3. job planning ------------------------------------------------------------------------------------------------------
def planner_with(entry, home=None, project="alpha"):
    reply = json.dumps({"milestones": [{"title": "M1", "task": "do ZQXV-4417", "test": "python t1.py"}, {"title": "M2", "task": "do 2", "test": "python t2.py"}]})
    prov = SimpleNamespace(chat=lambda m, t, **kw: SimpleNamespace(text=reply, prompt_tokens=900, timings={"completion_tokens": 120}),
                           close=lambda: None, set_reasoning=lambda x: None)
    local = ModelEntry(name="local", base_url="http://127.0.0.1:11434/v1", model="qwen")
    p = pl.Planner(pl.Choice(entry, pl.is_local(entry), "why"), local, make=lambda e, trust_env=True: prov)
    if home is not None:
        p.set_usage(home, project, "job-7")
    return p


def test_a_planning_call_records_a_planner_line(home):
    local = ModelEntry(name="local", base_url="http://127.0.0.1:11434/v1", model="qwen")
    p = planner_with(local, home)
    assert len(p.plan("Build the ZQXV-4417 thing")) == 2
    (rec,) = purposes(home, "planner")
    assert (rec["project"], rec["job"], rec["run"], rec["pt"], rec["ct"], rec["cloud"], rec["model"]) == ("alpha", "job-7", "job-7", 900, 120, False, "local")
    assert_clean(home, "ZQXV-4417", "python t1.py")


def test_a_hosted_planner_is_marked_cloud_and_an_unnamed_one_writes_nothing(home):
    hosted = ModelEntry(name="claude-api", base_url="https://api.anthropic.com", protocol="anthropic", model="claude-haiku-5-5", hosted=True)
    planner_with(hosted, home).plan("goal")
    assert purposes(home, "planner")[0]["cloud"] is True
    other = home / "other"
    other.mkdir()
    planner_with(hosted).plan("goal")  # set_usage never called: no project name, no line
    assert ledger_text(other) == ""
    assert len(purposes(home, "planner")) == 1
