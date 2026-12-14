"""Usage dashboard (ARCHITECTURE 1.20, M4.6): fixture ledger records, the price table, windows, the CSV, the
recorder driven by a stub provider (no network, no real model), the routes and the hard-deny rules."""

import csv
import io
import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from trigami import usage
from trigami.agent import Agent
from trigami.executor import Executor
from trigami.guard import HardDeny
from trigami.config import Settings, with_braveheart
from trigami.policy import ALLOW, DENY, Policy
from trigami.providers.base import AssistantTurn, ProviderError, make_timings
from trigami.tools import Toolbox

from .stub_server import OPENAI_PATH, oa_text
from .ui_harness import GuiCase

UTC = timezone.utc
NOW = datetime(2026, 10, 28, 15, 0, tzinfo=UTC)  # a Wednesday


def ts(day, hour=12):
    return datetime(2026, 10, day, hour, 0, tzinfo=UTC).isoformat()


def call(day, **kw):
    r = {"t": "call", "ts": ts(day), "run": "r1", "job": "j1", "model": "qwen", "cloud": False, "fb": False,
         "caller": "you", "project": "alpha", "pt": 1000, "ct": 200, "cached": 600, "est": False, "secs": 36}
    r.update(kw)
    return r


def run(day, status="done", **kw):
    r = {"t": "run", "ts": ts(day), "run": "r1", "job": "j1", "caller": "you", "project": "alpha", "model": "qwen",
         "status": status, "steps": 4, "secs": 60, "retries": 1, "rungs": {"reread": 1}, "fbs": 0}
    r.update(kw)
    return r


def default_prices():
    return json.loads(json.dumps(usage.DEFAULT_PRICES))


def view(records, prices=None, period="week", slice_="model"):
    return usage.summarize(records, prices or usage.validate_prices(usage.DEFAULT_PRICES), period=period, slice_=slice_,
                           now=NOW, tz=UTC)


class WindowTests(unittest.TestCase):
    def test_day_week_and_month_windows(self):
        recs = [call(28), call(26), call(25), call(1), call(31), call(30)]
        counts = {p: view(recs, period=p)["totals"]["local_calls"] for p in ("day", "week", "month")}
        # day: the 28th. week (Mon 26 to Sun 1 Nov): 28, 26, 30, 31. month: everything in October.
        self.assertEqual(counts, {"day": 1, "week": 4, "month": 6})

    def test_week_starts_on_monday_and_a_record_outside_is_ignored(self):
        v = view([call(25)], period="week")
        self.assertEqual(v["from"], "2026-10-26")
        self.assertEqual(v["totals"]["local_calls"], 0)

    def test_december_month_window_does_not_overflow(self):
        w = usage.window_for("month", datetime(2026, 12, 15, tzinfo=UTC))
        self.assertEqual((w.start.month, w.end.year, w.end.month), (12, 2027, 1))

    def test_series_has_one_entry_per_day(self):
        v = view([call(27), call(28, pt=500, cached=0)], period="week")
        self.assertEqual([d["date"] for d in v["series"]][:3], ["2026-10-26", "2026-10-27", "2026-10-28"])
        self.assertEqual(v["series"][1]["local_tokens"], 1200)


class NumbersTests(unittest.TestCase):
    def test_local_tokens_dollars_and_the_cached_rate(self):
        t = view([call(28)])["totals"]
        self.assertEqual(t["local_tokens"], 1200)
        # Sonnet row: 400 uncached in x $2 + 600 cached x $0.20 + 200 out x $10, per million.
        self.assertAlmostEqual(t["gross_saved_usd"], (400 * 2 + 600 * 0.2 + 200 * 10) / 1e6, places=4)

    def test_cloud_calls_by_provider_and_escalation_spend(self):
        recs = [call(28, model="claude-opus-5-5", cloud=True, fb=True, pt=1000, ct=100, cached=0),
                call(28, model="gpt-5", cloud=True, fb=False, pt=2000, ct=0, cached=0), call(28)]
        t = view(recs)["totals"]
        self.assertEqual(t["cloud_calls"], 2)
        self.assertEqual(set(t["by_provider"]), {"Claude", "OpenAI"})
        self.assertAlmostEqual(t["escalation_usd"], (1000 * 4 + 100 * 20) / 1e6, places=4)
        self.assertEqual(t["escalation_tokens"], 1100)
        self.assertAlmostEqual(t["net_usd"], t["gross_saved_usd"] - t["escalation_usd"] - t["manager_usd"] - t["electricity_usd"], places=3)

    def test_manager_tokens_cut_the_savings(self):
        base = view([call(28)])["totals"]
        rec = {"t": "manager", "ts": ts(28), "job": "j1", "run": "j1", "caller": "worker:claude", "project": "alpha",
               "model": "qwen", "mout": 300, "min": 200, "est": True}
        t = view([call(28), rec])["totals"]
        self.assertEqual(t["manager_tokens"], 500)
        self.assertEqual(t["saved_tokens"], base["saved_tokens"] - 500)
        self.assertTrue(t["estimated"])

    def test_job_success_time_retries_and_rungs(self):
        recs = [run(28), run(27, status="stall", run="r2", rungs={"reread": 1, "summarize": 2}), run(27, status="canceled", run="r3", rungs={})]
        t = view(recs)["totals"]
        self.assertEqual((t["runs"], t["success_rate"], t["retries"]), (2, 0.5, 2))
        self.assertEqual(t["rungs"], {"reread": 2, "summarize": 2})
        self.assertEqual(t["avg_secs"], 60.0)

    def test_throughput_from_timings(self):
        t = view([call(28, pn=400, pms=500.0, cn=200, dms=4000.0)])["totals"]
        self.assertEqual((t["prefill_tok_s"], t["decode_tok_s"]), (800.0, 50.0))

    def test_slices_group_by_model_project_caller_and_job(self):
        recs = [call(28, project="a", caller="you", job="j1", model="m1"), call(28, project="b", caller="worker:x", job="j2", model="m2")]
        for s, keys in (("model", {"m1", "m2"}), ("project", {"a", "b"}), ("caller", {"you", "worker:x"}), ("job", {"j1", "j2"})):
            self.assertEqual({r["name"] for r in view(recs, slice_=s)["rows"]}, keys, s)

    def test_headline_has_the_estimate_label_and_empty_state(self):
        self.assertIn("nothing recorded yet", view([])["headline"])
        h = view([call(28, pt=2_000_000, ct=500_000, cached=0)])["headline"]
        self.assertIn("tokens done locally", h)
        self.assertIn("saved (estimate)", h)

    def test_estimated_flag_when_counts_were_guessed(self):
        self.assertTrue(view([call(28, est=True)])["totals"]["estimated"])
        self.assertFalse(view([call(28)])["totals"]["estimated"])


class PriceEditTests(unittest.TestCase):
    def test_editing_a_price_or_the_electricity_changes_the_estimates(self):
        recs = [call(28)]
        base = view(recs)["totals"]
        p = default_prices()
        for m in p["models"]:
            if m["id"] == "claude-sonnet":
                m["out"] = 100.0
        self.assertGreater(view(recs, usage.validate_prices(p))["totals"]["gross_saved_usd"], base["gross_saved_usd"])
        p2 = default_prices()
        p2["kwh_price"] = 5.0
        self.assertGreater(view(recs, usage.validate_prices(p2))["totals"]["electricity_usd"], base["electricity_usd"])

    def test_changing_the_comparison_model_changes_saved(self):
        p = default_prices()
        p["compare_to"] = "claude-fable"
        self.assertGreater(view([call(28)], usage.validate_prices(p))["totals"]["gross_saved_usd"],
                           view([call(28)])["totals"]["gross_saved_usd"])

    def test_bad_tables_are_refused_in_plain_words(self):
        def dup(p):
            p["models"].append(dict(p["models"][0]))
        for mutate in (lambda p: p.update(compare_to="nope"), lambda p: p["models"][0].update({"in": -1}),
                       lambda p: p["models"][0].update({"out": "free"}), lambda p: p.update(watts=10 ** 9), dup,
                       lambda p: p.update(models=[])):
            p = default_prices()
            mutate(p)
            with self.assertRaises(usage.PriceError):
                usage.validate_prices(p)

    def test_prices_are_labeled_and_dated(self):
        self.assertRegex(usage.DEFAULT_PRICES["updated"], r"^\d{4}-\d\d-\d\d$")
        self.assertTrue(any("estimate" in n.lower() for n in usage.METHOD_NOTES))
        notes = " ".join(usage.METHOD_NOTES)
        self.assertIn("settings folder on the computer running the app", notes)
        self.assertIn("engine runs on another PC", notes)
        self.assertNotIn("Nothing leaves this PC", notes)


class PriceLookupTests(unittest.TestCase):
    def test_each_model_resolves_to_its_own_row(self):
        prices = usage.validate_prices(usage.DEFAULT_PRICES)
        for model, row in (("claude-fable-5-1", "claude-fable"), ("claude-opus-5-5", "claude-opus"), ("claude-sonnet-5-5", "claude-sonnet"),
                           ("claude-haiku-5-5", "claude-haiku"), ("gpt-5", "openai-gpt"), ("some-local-model", "claude-sonnet")):
            self.assertEqual(usage.price_row(prices, model)["id"], row, model)


class CsvTests(unittest.TestCase):
    def test_csv_rows_match_the_table(self):
        v = view([call(28, project="a"), call(28, project="b", pt=5000), run(28)], slice_="project")
        rows = list(csv.reader(io.StringIO(usage.to_csv(v))))
        table = usage.table_rows(v)
        self.assertEqual(len(rows), len(table))
        self.assertEqual(rows[0], table[0])
        self.assertEqual(rows[-1][0], "Total")
        for got, want in zip(rows[1:], table[1:]):
            self.assertEqual(got, [str(c) for c in want])

    def test_formula_looking_names_are_neutralized(self):
        v = view([call(28, project="=HYPERLINK(1)")], slice_="project")
        self.assertIn("'=HYPERLINK(1)", usage.to_csv(v))


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)

    def test_corrupt_lines_and_other_junk_are_skipped(self):
        usage.ledger_path(self.home).write_text(
            json.dumps(call(28)) + "\n{not json\n[1,2]\n" + json.dumps({"t": "other", "ts": "x"}) + "\n" + json.dumps(run(28)) + "\n",
            encoding="utf-8")
        self.assertEqual([r["t"] for r in usage.read_records(self.home)], ["call", "run"])

    def test_no_ledger_is_an_empty_dashboard_not_an_error(self):
        self.assertEqual(usage.build_view(self.home, now=NOW, tz=UTC)["totals"]["runs"], 0)

    def test_prices_round_trip_and_a_damaged_file_falls_back(self):
        saved = usage.save_prices(self.home, usage.DEFAULT_PRICES)
        self.assertEqual(usage.load_prices(self.home)["models"], saved["models"])
        usage.prices_path(self.home).write_text("garbage", encoding="utf-8")
        self.assertEqual(usage.load_prices(self.home)["compare_to"], "claude-sonnet")

    def test_eyes_cloud_frames_come_from_the_audit_log(self):
        audit = self.home / "audit.jsonl"
        audit.write_text(json.dumps({"ts": ts(28), "tool": "eyes_off", "args": {"frames_sent": 4, "model": "claude-x", "cloud": True}}) + "\n"
                         + json.dumps({"ts": ts(28), "tool": "eyes_off", "args": {"frames_sent": 9, "model": "local", "cloud": False}}) + "\n",
                         encoding="utf-8")
        v = usage.build_view(self.home, now=NOW, tz=UTC, audit_path=audit)
        self.assertEqual(v["totals"]["cloud_calls"], 4)
        self.assertTrue(v["totals"]["estimated"])

    def test_text_report_simple_and_detail(self):
        v = view([call(28), run(28)])
        self.assertEqual(len(usage.text_report(v)), 2)
        self.assertGreater(len(usage.text_report(v, True)), 4)
        self.assertTrue(any("estimate" in line.lower() for line in usage.text_report(v, True)))


class StubProvider:
    def __init__(self, turns):
        self.turns, self.i = list(turns), 0

    def chat(self, messages, tools, **kw):
        t = self.turns[self.i]
        self.i += 1
        if isinstance(t, Exception):
            raise t
        return t

    def close(self):
        pass


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"

    def agent(self, turns, **rec):
        opts = dict(run="r9", caller="worker:claude", project="alpha", model="qwen", cloud=False, job="j9")
        opts.update(rec)
        recorder = usage.Recorder(self.home, **opts)
        ex = Executor(Policy(self.root), Toolbox(self.root, trust_env=False), lambda *a: False)
        return Agent(StubProvider(turns), ex, tool_mode="native", max_steps=3, usage=recorder)

    def test_a_run_writes_one_call_and_one_run_record_with_server_numbers(self):
        a = self.agent([AssistantTurn(text="all done", prompt_tokens=900,
                                      timings=make_timings(prompt_n=300, prefill_ms=600, completion_n=40, decode_ms=800, cached_n=600))])
        self.assertEqual(a.run("secret task text").status, "done")
        recs = usage.read_records(self.home)
        c, r = recs[0], recs[1]
        self.assertEqual((c["t"], c["pt"], c["ct"], c["cached"], c["est"], c["cloud"], c["job"]),
                         ("call", 900, 40, 600, False, False, "j9"))
        self.assertEqual((r["t"], r["status"], r["steps"], r["caller"]), ("run", "done", 1, "worker:claude"))
        self.assertNotIn("secret task text", json.dumps(recs))  # the task text is never stored

    def test_missing_server_counts_are_estimated_and_marked(self):
        self.agent([AssistantTurn(text="x" * 400)]).run("t")
        c = usage.read_records(self.home)[0]
        self.assertTrue(c["est"])
        self.assertGreaterEqual(c["ct"], 100)

    def test_a_failed_provider_still_writes_the_run_record(self):
        self.assertEqual(self.agent([ProviderError("down")]).run("t").status, "provider_error")
        recs = usage.read_records(self.home)
        self.assertEqual([(r["t"], r["status"]) for r in recs], [("run", "provider_error")])

    def test_fallback_model_is_marked_as_cloud_escalation(self):
        t = AssistantTurn(text="ok", prompt_tokens=100, model="claude-opus-5-5", timings=make_timings(completion_n=10))
        self.agent([t]).run("t")
        c = usage.read_records(self.home)[0]
        self.assertEqual((c["cloud"], c["fb"], c["model"]), (True, True, "claude-opus-5-5"))

    def test_events_are_counted(self):
        a = self.agent([AssistantTurn(text="ok", prompt_tokens=10)])
        a._emit("retry", {})
        a._emit("ladder", {"rung": "reread", "status": "fired"})
        a._emit("ladder", {"rung": "reread", "status": "skipped"})
        a.run("t")
        r = usage.read_records(self.home)[-1]
        self.assertEqual((r["retries"], r["rungs"]), (1, {"reread": 1}))

    def test_an_unwritable_ledger_never_stops_the_run(self):
        (self.root / "blocker").write_text("a file, not a folder")
        a = self.agent([AssistantTurn(text="ok", prompt_tokens=10)])
        a.usage.home = self.root / "blocker"  # the ledger path would be under a file
        self.assertEqual(a.run("t").status, "done")

    def test_project_name_comes_from_the_caller_not_the_folder(self):
        self.agent([AssistantTurn(text="ok", prompt_tokens=10)], project="My Project").run("t")
        self.assertEqual({r["project"] for r in usage.read_records(self.home)}, {"My Project"})

    def test_manager_record_keeps_lengths_only(self):
        usage.record_manager(self.home, job="j1", caller="worker:codex", project="p", model="qwen", goal_chars=400, packet_chars=800)
        m = usage.read_records(self.home)[0]
        self.assertEqual((m["mout"], m["min"]), (100, 200))


class HardDenyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.ws, self.home = base / "ws", base / "home"
        self.ws.mkdir()
        self.home.mkdir()
        self.hard = HardDeny.build(self.home)

    def policy(self, brave):
        return Policy(self.ws, settings=with_braveheart(Settings()) if brave else Settings(), hard_deny=self.hard)

    def test_the_model_cannot_read_or_write_the_records_normally(self):
        p = self.policy(False)
        for name in (usage.LEDGER_NAME, usage.PRICES_NAME):
            self.assertEqual(p.check("read_file", {"path": str(self.home / name)}).verdict, DENY, name)
            self.assertEqual(p.check("write_file", {"path": str(self.home / name), "content": "{}"}).verdict, DENY, name)

    def test_braveheart_does_not_unlock_writes_or_shell_edits(self):
        p = self.policy(True)
        for name in (usage.LEDGER_NAME, usage.PRICES_NAME, usage.LEDGER_NAME + ".", "USAGE-LEDGER.JSONL"):
            d = p.check("write_file", {"path": str(self.home / name), "content": "{}"})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.spend_cap"), name)
        d = p.check("shell", {"command": "del usage-prices.json"})
        self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.spend_cap"))
        self.assertEqual(p.check("write_file", {"path": str(self.ws / "usage-notes.txt"), "content": "x"}).verdict, ALLOW)


class RouteTests(GuiCase):
    def test_usage_view_csv_and_prices(self):
        for r in (call(1), run(1)):
            usage.append(self.home, dict(r, ts=datetime.now(UTC).isoformat(timespec="seconds")))
        status, _h, v = self.c.get("/api/usage?period=month&slice=project")
        self.assertEqual(status, 200)
        self.assertEqual(v["totals"]["local_calls"], 1)
        self.assertEqual(v["table"][0][0], "Name")
        self.assertIn("estimate", " ".join(v["notes"]).lower())
        status, _h, c = self.c.get("/api/usage/csv?period=month&slice=project")
        self.assertEqual(status, 200)
        self.assertEqual(list(csv.reader(io.StringIO(c["csv"]))), [[str(x) for x in row] for row in v["table"]])
        status, _h, p = self.c.get("/api/usage/prices")
        self.assertEqual(p["compare_to"], "claude-sonnet")
        p["watts"] = 400
        status, _h, saved = self.c.put("/api/usage/prices", p)
        self.assertEqual((status, saved["watts"]), (200, 400.0))
        status, _h, _b = self.c.put("/api/usage/prices", {"models": []})
        self.assertEqual(status, 400)
        status, _h, back = self.c.delete("/api/usage/prices")
        self.assertEqual(back["watts"], 250.0)

    def test_bad_period_is_a_400(self):
        status, _h, _b = self.c.get("/api/usage?period=year")
        self.assertEqual(status, 400)

    def test_a_real_run_through_the_gui_writes_usage(self):
        self.stub.queue(OPENAI_PATH, oa_text("hello"))
        self.run_task("say hello")
        self.finish_run()
        for _ in range(100):
            if any(r["t"] == "run" for r in usage.read_records(self.home)):
                break
            time.sleep(0.1)
        recs = usage.read_records(self.home)
        self.assertTrue(any(r["t"] == "call" for r in recs), recs)
        self.assertTrue(any(r["t"] == "run" and r["caller"] == "you" for r in recs), recs)


if __name__ == "__main__":
    unittest.main()
