"""Build 82 (item 210): the usage ledger totals a project by its stable id. A rename keeps the total, two projects with
one name stay apart, records from before (name only) still count for the project with that current name. Temp homes only."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from trigami import usage

UTC = timezone.utc
NOW = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)


def call(**kw):
    r = {"t": "call", "ts": NOW.isoformat(), "run": "r1", "job": "j1", "model": "qwen", "cloud": False, "fb": False,
         "caller": "you", "project": "alpha", "pt": 1000, "ct": 200, "cached": 0, "est": False, "secs": 1}
    r.update(kw)
    return r


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        usage.reset_project_cache()
        self.addCleanup(usage.reset_project_cache)

    def write(self, records):
        path = usage.ledger_path(self.home)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    def totals(self, *projects):
        return usage.project_totals_by_id(self.home, [{"id": i, "name": n} for i, n in projects], tz=UTC)

    def tokens(self, name, pid):
        return usage.project_summary(self.home, name, now=NOW, tz=UTC, project_id=pid)["tokens"]


class IdTests(Base):
    def test_rename_keeps_the_total(self):
        self.write([call(pid="p1"), call(pid="p1")])
        self.assertEqual(self.totals(("p1", "alpha")), {"p1": 2400})
        self.assertEqual(self.totals(("p1", "renamed")), {"p1": 2400})
        self.assertEqual(self.tokens("renamed", "p1"), 2400)

    def test_two_projects_with_one_name_are_apart(self):
        self.write([call(pid="p1"), call(pid="p2", pt=10, ct=0), call(pid="p2", pt=10, ct=0)])
        self.assertEqual(self.totals(("p1", "alpha"), ("p2", "alpha")), {"p1": 1200, "p2": 20})
        self.assertEqual((self.tokens("alpha", "p1"), self.tokens("alpha", "p2")), (1200, 20))

    def test_old_name_only_records_count_for_the_current_name(self):
        self.write([call(), call(pid="p1")])
        self.assertEqual(self.totals(("p1", "alpha")), {"p1": 2400})
        self.assertEqual(self.tokens("alpha", "p1"), 2400)
        # after a rename the old records stay with the old name; the new project keeps only what carries its id
        self.assertEqual(self.totals(("p1", "beta")), {"p1": 1200})
        self.assertEqual(self.tokens("beta", "p1"), 1200)
        self.assertEqual(self.tokens("alpha", ""), 1200)

    def test_mixed_ledger_with_every_record_type(self):
        self.write([call(), call(pid="p1", project="alpha", purpose="planner"),
                    {"t": "run", "ts": NOW.isoformat(), "run": "r1", "project": "alpha", "pid": "p1", "model": "qwen", "status": "done"},
                    {"t": "manager", "ts": NOW.isoformat(), "job": "j", "run": "j", "caller": "c", "project": "alpha", "pid": "p9",
                     "model": "m", "mout": 100, "min": 400, "est": True},
                    call(project="beta", pid="p2", pt=5, ct=5)])
        self.assertEqual(self.totals(("p1", "alpha"), ("p2", "beta"), ("p9", "gamma")), {"p1": 2400, "p2": 10, "p9": 500})
        s = usage.project_summary(self.home, "alpha", now=NOW, tz=UTC, project_id="p1")
        self.assertEqual(s["ranges"]["all"]["runs"], 1)
        self.assertEqual(s["project"], {"id": "p1", "name": "alpha"})

    def test_old_totals_by_name_are_unchanged(self):
        self.write([call(), call(pid="p1")])
        self.assertEqual(usage.project_totals(self.home, NOW, UTC), {"alpha": 1200})  # name-only records only
        self.assertEqual(self.tokens("alpha", ""), 1200)

    def test_a_new_line_is_picked_up_by_the_warm_cache(self):
        self.write([call(pid="p1")])
        self.assertEqual(self.totals(("p1", "a")), {"p1": 1200})
        with open(usage.ledger_path(self.home), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(call(pid="p1")) + "\n")
        self.assertEqual(self.totals(("p1", "a")), {"p1": 2400})


class WriterTests(Base):
    def test_writers_put_the_id_next_to_the_name(self):
        r = usage.Recorder(self.home, run="r", caller="you", project="alpha", model="m", cloud=False, project_id="p1")
        self.assertEqual(r.pid, "p1")
        self.assertTrue(usage.record_call(self.home, purpose="planner", model="m", cloud=False, project="alpha", project_id="p1",
                                          prompt_chars=40, answer_chars=40))
        usage.record_manager(self.home, job="j", caller="c", project="alpha", model="m", goal_chars=8, packet_chars=8, project_id="p1")
        usage.record_call(self.home, purpose="planner", model="m", cloud=False, project="alpha")
        recs = usage.read_records(self.home)
        self.assertEqual([r.get("pid") for r in recs], ["p1", "p1", None])  # no id known: no key
        self.assertEqual(self.totals(("p1", "alpha")), {"p1": recs[0]["pt"] + recs[0]["ct"] + recs[1]["min"] + recs[1]["mout"] + recs[2]["pt"] + recs[2]["ct"]})

    def test_recorder_call_writes_the_id(self):
        class T:
            prompt_tokens, text, tool_calls, timings = 30, "x", [], {"completion_tokens": 5}
        r = usage.Recorder(self.home, run="r", caller="you", project="alpha", model="m", cloud=False, project_id="p1")
        r.call(T(), 100, 1.0)
        self.assertEqual(usage.read_records(self.home)[0]["pid"], "p1")

    def test_an_older_reader_ignores_the_new_key(self):
        # build 81 and 1.18.0 read a record with .get() on known keys only; a record with "pid" summarizes like any other
        self.write([call(pid="p1")])
        recs = usage.read_records(self.home)
        self.assertEqual(len(recs), 1)
        view = usage.build_view(self.home, period="week", slice_="project", now=NOW)
        self.assertIsInstance(view, dict)

    def test_lookup_finds_the_project_by_folder_and_never_adds(self):
        from trigami.ui.projects import ProjectStore
        d = Path(self._tmp.name) / "work"
        d.mkdir()
        self.assertEqual(usage.lookup_project_id(self.home, d), "")
        p = ProjectStore(self.home).add("alpha", str(d))
        self.assertEqual(usage.lookup_project_id(self.home, d), p["id"])
        ProjectStore(self.home).update(p["id"], name="renamed")
        self.assertEqual(usage.lookup_project_id(self.home, d), p["id"])  # the id survives a rename


if __name__ == "__main__":
    unittest.main()
