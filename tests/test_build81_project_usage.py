"""Build 81: per-project usage numbers (trigami.usage.project_totals / project_summary), the incremental ledger cache
and the two routes /api/usage/projects and /api/usage/project. Temp homes only: never the real ledger."""

import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from trigami import history, usage

from .ui_harness import Client, GuiCase

UTC = timezone.utc
NOW = datetime(2026, 10, 28, 15, 0, tzinfo=UTC)  # a Wednesday, 15:00 UTC
CHAT_A, CHAT_B = "aaaaaaaaaaaa", "bbbbbbbbbbbb"


def ts(day, hour=12, month=10):
    return datetime(2026, month, day, hour, 0, tzinfo=UTC).isoformat()


def call(day=28, **kw):
    r = {"t": "call", "ts": ts(day), "run": "r1", "job": "j1", "model": "qwen", "cloud": False, "fb": False,
         "caller": "you", "project": "alpha", "pt": 1000, "ct": 200, "cached": 600, "est": False, "secs": 36}
    r.update(kw)
    return r


def run(day=28, **kw):
    r = {"t": "run", "ts": ts(day), "run": "r1", "job": "j1", "caller": "you", "project": "alpha", "model": "qwen",
         "status": "done", "steps": 4, "secs": 60}
    r.update(kw)
    return r


def mgr(day=28, **kw):
    r = {"t": "manager", "ts": ts(day), "job": "j1", "run": "j1", "caller": "claude", "project": "alpha", "model": "claude-opus-4",
         "mout": 100, "min": 400, "est": True}
    r.update(kw)
    return r


def write(home: Path, records, mode="w"):
    path = usage.ledger_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode, encoding="utf-8", newline="\n") as fh:
        for r in records:
            fh.write((r if isinstance(r, str) else json.dumps(r, separators=(",", ":"))) + "\n")


def append_raw(home: Path, text: str):
    with open(usage.ledger_path(home), "a", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        usage.reset_project_cache()
        self.addCleanup(usage.reset_project_cache)

    def summary(self, name="alpha", **kw):
        return usage.project_summary(self.home, name, now=NOW, tz=UTC, **kw)


class NumbersTests(Base):
    def test_every_used_for_key_and_the_row_arithmetic(self):
        write(self.home, [
            call(),                                              # main: 1200
            call(fb=True, cloud=True, model="claude-sonnet-4", pt=100, ct=50, cached=0),    # fallback 150
            call(purpose="review", pt=10, ct=5, cached=0),
            call(purpose="goldfish", pt=20, ct=5, cached=0),
            call(purpose="finish_check", pt=30, ct=5, cached=0),
            call(purpose="summary", pt=40, ct=5, cached=0),
            call(purpose="skill_draft", pt=50, ct=5, cached=0),
            call(purpose="wisdom", pt=60, ct=5, cached=0),
            call(purpose="planner", pt=70, ct=5, cached=0),
            call(purpose="main", pt=7, ct=3, cached=0),          # an explicit main purpose is main
            call(purpose="mystery", pt=80, ct=5, cached=0),      # other
            call(fb=True, purpose="review", pt=1, ct=1, cached=0),   # fb wins over purpose
            mgr(),                                                # manager: 500
        ])
        a = self.summary()["ranges"]["all"]
        by = {r["key"]: r for r in a["used_for"]}
        self.assertEqual({k: v["tokens"] for k, v in by.items()},
                         {"main": 1210, "fallback": 152, "review": 15, "goldfish": 25, "finish_check": 35, "summary": 45,
                          "skill_draft": 55, "wisdom": 65, "planner": 75, "other": 85, "manager": 500})
        self.assertEqual(by["main"]["label"], "Main work steps")
        self.assertEqual(by["fallback"]["tip"], "Another model stepped in or answered a question when the main one was stuck or down")
        self.assertEqual(by["goldfish"]["label"], "Fresh-eyes check")
        self.assertEqual(by["other"]["tip"], "Calls this version cannot name")
        self.assertEqual(by["manager"]["label"], "Manager packets")
        self.assertEqual(sum(r["tokens"] for r in a["used_for"]), a["tokens"])
        self.assertEqual([r["tokens"] for r in a["used_for"]], sorted((r["tokens"] for r in a["used_for"]), reverse=True))
        self.assertAlmostEqual(sum(r["pct"] for r in a["used_for"]), 100.0, delta=0.6)
        self.assertEqual(by["manager"]["pct"], round(500 * 100 / a["tokens"], 1))

    def test_read_cached_written_calls_runs_and_estimated(self):
        write(self.home, [call(), call(calls=3, pt=100, ct=10, cached=50, est=True), run(), run(run="r2", status="failed"), mgr()])
        a = self.summary()["ranges"]["all"]
        self.assertEqual(a["read"], 1000 + 100 + 400)          # manager min counts as read
        self.assertEqual(a["cached"], 600 + 50)
        self.assertEqual(a["written"], 200 + 10 + 100)          # manager mout counts as written
        self.assertEqual(a["tokens"], a["read"] + a["written"])
        self.assertEqual(a["calls"], 1 + 3 + 1)                 # the calls multiplier, plus the manager record
        self.assertEqual(a["runs"], 2)
        self.assertTrue(a["estimated"])
        write(self.home, [call()])
        self.assertFalse(self.summary()["ranges"]["all"]["estimated"])

    def test_cloud_dollars_local_null_and_manager_priced_at_the_compare_row(self):
        write(self.home, [call(), call(cloud=True, model="claude-sonnet-4", pt=1_000_000, ct=100_000, cached=400_000), mgr(min=1_000_000, mout=0)])
        a = self.summary()["ranges"]["all"]
        prices = usage.load_prices(self.home)
        rows = {r["model"]: r for r in a["by_model"]}
        self.assertIsNone(rows["qwen"]["usd"])
        self.assertEqual(rows["qwen"]["provider"], "Local")
        self.assertTrue(rows["qwen"]["local"])
        row = usage.price_row(prices, "claude-sonnet-4")
        want = round(usage.dollars(row, 600_000, 400_000, 100_000), 4)
        self.assertEqual(rows["claude-sonnet-4"]["usd"], want)
        self.assertEqual(rows["claude-sonnet-4"]["provider"], usage.provider_label(prices, "claude-sonnet-4"))
        self.assertFalse(rows["claude-sonnet-4"]["local"])
        cmp_row = next(r for r in prices["models"] if r["id"] == prices["compare_to"])
        self.assertEqual(rows["claude-opus-4"]["provider"], "Manager")
        self.assertEqual(rows["claude-opus-4"]["usd"], round(usage.dollars(cmp_row, 1_000_000, 0, 0), 4))
        self.assertAlmostEqual(a["usd_total"], rows["claude-sonnet-4"]["usd"] + rows["claude-opus-4"]["usd"], places=3)
        self.assertEqual([r["tokens"] for r in a["by_model"]], sorted((r["tokens"] for r in a["by_model"]), reverse=True))

    def test_another_project_never_leaks_in(self):
        write(self.home, [call(), call(project="beta", pt=5000, ct=500), run(project="beta"), mgr(project="beta")])
        a = self.summary("alpha")["ranges"]["all"]
        self.assertEqual((a["tokens"], a["calls"], a["runs"]), (1200, 1, 0))
        self.assertEqual(usage.project_totals(self.home, NOW, UTC), {"alpha": 1200, "beta": 5500 + 500})
        empty = self.summary("nobody")
        self.assertEqual((empty["tokens"], empty["ranges"]["all"]["used_for"], empty["ranges"]["all"]["top"]), (0, [], []))

    def test_same_named_projects_are_one_by_name(self):
        # Records from before build 82 hold only the project NAME, so those share their numbers (ids: test_build82_project_id).
        write(self.home, [call(), call()])
        self.assertEqual(usage.project_totals(self.home, NOW, UTC)["alpha"], 2400)

    def test_records_with_no_project_name_are_not_counted(self):
        write(self.home, [call(project=""), call(project=None), call()])
        self.assertEqual(usage.project_totals(self.home, NOW, UTC), {"alpha": 1200})


class RangeTests(Base):
    def test_today_week_all_with_an_eight_day_old_record(self):
        write(self.home, [call(28), call(22, pt=10, ct=0, cached=0),          # today; the first day of the 7-day window
                          call(21, pt=100, ct=0, cached=0),                   # 7 days ago: outside "Last 7 days"
                          call(20, pt=1000, ct=0, cached=0),                  # 8 days old
                          call(29, pt=7, ct=0, cached=0)])                    # tomorrow: only in all time
        r = self.summary()["ranges"]
        self.assertEqual((r["today"]["tokens"], r["week"]["tokens"], r["all"]["tokens"]), (1200, 1210, 2317))
        self.assertEqual((r["today"]["label"], r["week"]["label"], r["all"]["label"]), ("Today", "Last 7 days", "All time"))

    def test_tokens_agree_everywhere_for_every_range(self):
        write(self.home, [call(28), call(27, purpose="review"), call(25, fb=True, cloud=True, model="claude-sonnet-4"),
                          call(10, purpose="planner"), mgr(26), mgr(5)])
        s = self.summary()
        total = usage.project_totals(self.home, NOW, UTC)["alpha"]
        for k in ("today", "week", "all"):
            r = s["ranges"][k]
            self.assertEqual(sum(x["tokens"] for x in r["used_for"]), r["tokens"], k)
            self.assertEqual(sum(x["tokens"] for x in r["by_model"]), r["tokens"], k)
            self.assertEqual(r["tokens"], r["read"] + r["written"], k)
        self.assertEqual(s["tokens"], total)
        self.assertEqual(s["ranges"]["all"]["tokens"], total)

    def test_dates_are_local_dates(self):
        minus5 = timezone(timedelta(hours=-5))
        # 02:00 UTC on the 28th is 21:00 on the 27th at UTC-5; "now" (15:00 UTC) is 10:00 on the 28th there.
        write(self.home, [call(28, ts=datetime(2026, 10, 28, 2, 0, tzinfo=UTC).isoformat())])
        utc = usage.project_summary(self.home, "alpha", now=NOW, tz=UTC)["ranges"]
        loc = usage.project_summary(self.home, "alpha", now=NOW, tz=minus5)["ranges"]
        self.assertEqual((utc["today"]["tokens"], loc["today"]["tokens"]), (1200, 0))
        self.assertEqual(loc["week"]["tokens"], 1200)

    def test_the_summary_shape_is_exact(self):
        write(self.home, [call(), run(chat="c")])
        s = self.summary(project_id="p1")
        self.assertEqual(set(s), {"project", "tokens", "ranges", "not_recorded_before", "prices_updated", "updated"})
        self.assertEqual(s["project"], {"id": "p1", "name": "alpha"})
        self.assertEqual(s["not_recorded_before"], "1.18.0")
        self.assertEqual(s["updated"], "2026-10-28T15:00:00+00:00")
        self.assertEqual(set(s["ranges"]["all"]), {"label", "read", "cached", "written", "tokens", "calls", "runs", "estimated",
                                                   "used_for", "by_model", "usd_total", "top"})
        self.assertEqual(set(s["ranges"]["all"]["used_for"][0]), {"key", "label", "tip", "tokens", "calls", "pct"})
        self.assertEqual(set(s["ranges"]["all"]["by_model"][0]),
                         {"model", "local", "provider", "tokens", "read", "cached", "written", "calls", "usd"})


class TopTests(Base):
    def test_top_joins_calls_to_chats_through_run_records(self):
        write(self.home, [
            call(run="r1"), call(run="r1"), call(run="r2", pt=100, ct=0, cached=0),     # chat A: r1 + r2
            call(run="r3", pt=300, ct=0, cached=0),                                     # chat B
            call(run="r4", pt=50, ct=0, cached=0),                                      # no run record yet: a bare run
            call(run="r5", pt=60, ct=0, cached=0),                                      # run record without a chat
            run(run="r1", chat=CHAT_A), run(run="r2", chat=CHAT_A), run(run="r3", chat=CHAT_B), run(run="r5"),
            call(run="x1", project="beta", pt=99999, ct=0, cached=0), run(run="x1", project="beta", chat="cccccccccccc"),
        ])
        titles = {CHAT_A: "Fix the build"}
        top = self.summary(chat_title=titles.get)["ranges"]["all"]["top"]
        self.assertEqual([(t["kind"], t["id"], t["tokens"], t["runs"], t["title"]) for t in top],
                         [("chat", CHAT_A, 2500, 2, "Fix the build"), ("chat", CHAT_B, 300, 1, "Deleted chat"),
                          ("run", "r5", 60, 1, ""), ("run", "r4", 50, 0, "")])
        self.assertTrue(all(t["last"].endswith("+00:00") for t in top))

    def test_a_run_record_that_arrives_later_regroups_the_calls(self):
        write(self.home, [call(run="r1")])
        self.assertEqual(self.summary()["ranges"]["all"]["top"][0]["kind"], "run")
        append_raw(self.home, json.dumps(run(run="r1", chat=CHAT_A)) + "\n")
        t = self.summary(chat_title=lambda c: "Hi")["ranges"]["all"]["top"]
        self.assertEqual((t[0]["kind"], t[0]["id"], t[0]["title"], t[0]["tokens"]), ("chat", CHAT_A, "Hi", 1200))

    def test_only_five_and_only_inside_the_range(self):
        recs = [call(run=f"r{i}", pt=100 + i, ct=0, cached=0) for i in range(8)] + [call(run="old", day=1, pt=99999, ct=0, cached=0)]
        write(self.home, recs)
        r = self.summary()["ranges"]
        self.assertEqual(len(r["all"]["top"]), 5)
        self.assertEqual(r["all"]["top"][0]["id"], "old")
        self.assertNotIn("old", [t["id"] for t in r["week"]["top"]])
        self.assertEqual(r["today"]["top"][0]["id"], "r7")


class CacheTests(Base):
    def test_an_appended_line_reads_only_the_new_bytes(self):
        write(self.home, [call() for _ in range(50)])
        self.assertEqual(usage.project_totals(self.home, NOW, UTC)["alpha"], 50 * 1200)
        before = dict(usage.STATS)
        usage.project_totals(self.home, NOW, UTC)
        self.assertEqual(usage.STATS["bytes_read"], before["bytes_read"], "an unchanged file is not read again")
        line = json.dumps(call(), separators=(",", ":")) + "\n"
        append_raw(self.home, line)
        self.assertEqual(usage.project_totals(self.home, NOW, UTC)["alpha"], 51 * 1200)
        self.assertEqual(usage.STATS["bytes_read"] - before["bytes_read"], len(line))
        self.assertEqual(usage.STATS["lines"] - before["lines"], 1)
        self.assertEqual(usage.STATS["rebuilds"], before["rebuilds"])

    def test_a_partial_last_line_waits_for_its_newline(self):
        write(self.home, [call()])
        full = json.dumps(call(), separators=(",", ":"))
        append_raw(self.home, full[:40])
        self.assertEqual(usage.project_totals(self.home, NOW, UTC)["alpha"], 1200)
        append_raw(self.home, full[40:])
        self.assertEqual(usage.project_totals(self.home, NOW, UTC)["alpha"], 1200, "still no newline")
        append_raw(self.home, "\n")
        self.assertEqual(usage.project_totals(self.home, NOW, UTC)["alpha"], 2400)

    def test_a_truncated_or_replaced_file_rebuilds(self):
        write(self.home, [call(), call(), call()])
        self.assertEqual(usage.project_totals(self.home, NOW, UTC)["alpha"], 3600)
        rebuilds = usage.STATS["rebuilds"]
        write(self.home, [call(pt=10, ct=0, cached=0)])                         # shorter: truncated and rewritten
        self.assertEqual(usage.project_totals(self.home, NOW, UTC)["alpha"], 10)
        self.assertEqual(usage.STATS["rebuilds"], rebuilds + 1)
        # replaced by a LONGER file with different content: the fingerprint of the old start no longer matches
        write(self.home, [call(project="beta", pt=5, ct=0, cached=0, note="x" * 300) for _ in range(5)])
        self.assertEqual(usage.project_totals(self.home, NOW, UTC), {"beta": 25})
        # a file replaced through a rename (a new file identity)
        other = self.home / "other.jsonl"
        other.write_text(json.dumps(call(pt=1, ct=0, cached=0)) + "\n", encoding="utf-8")
        os.replace(other, usage.ledger_path(self.home))
        self.assertEqual(usage.project_totals(self.home, NOW, UTC), {"alpha": 1})
        usage.ledger_path(self.home).unlink()
        self.assertEqual(usage.project_totals(self.home, NOW, UTC), {})

    def test_damaged_lines_are_skipped(self):
        write(self.home, [call(), "{not json", "[1,2]", '{"t":"call"}', '{"t":"call","ts":"garbage","project":"alpha"}',
                          '{"t":"other","ts":"2026-10-28T12:00:00+00:00","project":"alpha"}', "", call()])
        with open(usage.ledger_path(self.home), "ab") as fh:
            fh.write(b'\xff\xfe\xfd broken bytes\n')
            fh.write((json.dumps(call(pt="lots", ct=-5, cached="x")) + "\n").encode())
        t = usage.project_totals(self.home, NOW, UTC)["alpha"]
        self.assertEqual(t, 2400)

    def test_a_missing_ledger_is_empty(self):
        self.assertEqual(usage.project_totals(self.home, NOW, UTC), {})
        self.assertEqual(self.summary()["tokens"], 0)

    def test_two_homes_and_two_time_zones_do_not_mix(self):
        write(self.home, [call()])
        other = Path(self._tmp.name) / "h2"
        write(other, [call(pt=1, ct=0, cached=0)])
        self.assertEqual(usage.project_totals(self.home, NOW, UTC), {"alpha": 1200})
        self.assertEqual(usage.project_totals(other, NOW, UTC), {"alpha": 1})
        self.assertEqual(usage.project_totals(self.home, NOW, timezone(timedelta(hours=3))), {"alpha": 1200})

    def test_the_ledger_helper_files_hold_no_text(self):
        # the cache keeps counts and names: nothing from a record outside the numbers is kept
        write(self.home, [call(question="a private question", note="secret text")])
        s = json.dumps(self.summary())
        self.assertNotIn("private", s)
        self.assertNotIn("secret", s)


def synthetic_ledger(path: Path, target_bytes: int) -> tuple[int, int]:
    """A ledger of about `target_bytes` of mixed projects, with a few damaged lines and a partial last line.
    Returns (records written, size)."""
    import random
    rnd = random.Random(81)
    projects = ["alpha", "beta", "gamma", "Trigami", "Basalt"]
    purposes = [None, None, None, None, "review", "goldfish", "finish_check", "summary", "skill_draft", "wisdom", "planner"]
    n = 0
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        size = 0
        while size < target_bytes:
            day = rnd.randint(1, 28)
            p = rnd.choice(projects)
            run_id = f"{rnd.randint(1, 4000):x}"
            if n % 9 == 8:
                rec = {"t": "run", "ts": ts(day, rnd.randint(0, 23)), "run": run_id, "job": run_id, "caller": "you", "project": p,
                       "model": "qwen", "status": "done", "steps": 5, "secs": 61.2, "chat": f"{rnd.randint(1, 300):012x}"}
            elif n % 50 == 49:
                rec = {"t": "manager", "ts": ts(day), "job": run_id, "run": run_id, "caller": "claude", "project": p,
                       "model": "claude-opus-4", "mout": 120, "min": 800, "est": True}
            else:
                cloud = n % 7 == 0
                rec = {"t": "call", "ts": ts(day, rnd.randint(0, 23)), "run": run_id, "job": run_id,
                       "model": "claude-sonnet-4" if cloud else "qwen3-coder", "cloud": cloud, "fb": cloud and n % 14 == 0,
                       "caller": "you", "project": p, "pt": rnd.randint(500, 40000), "ct": rnd.randint(10, 2000),
                       "cached": rnd.randint(0, 400), "est": False, "secs": 12.5}
                pu = rnd.choice(purposes)
                if pu:
                    rec["purpose"] = pu
            line = json.dumps(rec, separators=(",", ":")) + "\n"
            if n % 5000 == 4999:
                line = "{broken line " + "z" * 20 + "\n"
            fh.write(line)
            size += len(line)
            n += 1
        fh.write('{"t":"call","ts":"2026-10-28T12:00:00+00:00","project":"alpha","pt":5')  # a partial last line
    return n, path.stat().st_size


def timed(fn, repeats=5):
    out = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t0) * 1000)
    return sorted(out)[len(out) // 2]


class SixMegabyteTests(Base):
    def test_cold_warm_and_warm_plus_one_line(self):
        n, size = synthetic_ledger(usage.ledger_path(self.home), 6 * 1024 * 1024)
        self.assertGreater(size, 6 * 1024 * 1024)
        t0 = time.perf_counter()
        totals = usage.project_totals(self.home, NOW, UTC)
        cold_ms = (time.perf_counter() - t0) * 1000
        self.assertEqual(set(totals), {"alpha", "beta", "gamma", "Trigami", "Basalt"})
        warm_totals = timed(lambda: usage.project_totals(self.home, NOW, UTC))
        warm_summary = timed(lambda: usage.project_summary(self.home, "alpha", now=NOW, tz=UTC))
        before = usage.STATS["bytes_read"]
        line = json.dumps(call(project="alpha"), separators=(",", ":")) + "\n"
        # complete the partial last line first (it is "{...pt":5" so finish it), then one more full line
        append_raw(self.home, ',"ct":1}\n' + line)
        t1 = time.perf_counter()
        after = usage.project_summary(self.home, "alpha", now=NOW, tz=UTC)
        plus_one_ms = (time.perf_counter() - t1) * 1000
        read_now = usage.STATS["bytes_read"] - before
        self.assertLess(read_now, 2000, "only the bytes added since last time are read")
        self.assertGreater(after["tokens"], 0)
        print(f"\n[b81 timing] ledger {size} bytes, {n} records: cold {cold_ms:.0f} ms, warm totals {warm_totals:.2f} ms, "
              f"warm summary {warm_summary:.2f} ms, warm+1 line {plus_one_ms:.2f} ms ({read_now} bytes read)")
        self.assertLess(cold_ms, 5000)
        self.assertLess(warm_totals, 200)
        self.assertLess(warm_summary, 200)
        self.assertLess(plus_one_ms, 200)


class RouteTests(GuiCase):
    def setUp(self):
        super().setUp()
        usage.reset_project_cache()
        self.addCleanup(usage.reset_project_cache)

    def now_ts(self):
        return datetime.now(UTC).isoformat(timespec="seconds")

    def add_project(self, name, active=False):
        d = self.dir / f"proj-{name}"
        d.mkdir(exist_ok=True)
        return self.inst.app.projects.add(name, str(d), active=active)

    def test_totals_route(self):
        now = self.now_ts()
        a, b = self.add_project("alpha"), self.add_project("beta")
        write(self.home, [call(ts=now), call(ts=now, project="beta", pt=10, ct=0, cached=0)])
        status, _h, body = self.c.get("/api/usage/projects")
        self.assertEqual(status, 200)
        self.assertEqual(body["totals"], {a["id"]: 1200, b["id"]: 10})  # build 82: keyed by project id
        self.assertRegex(body["updated"], r"^\d{4}-\d\d-\d\dT")

    def test_project_route_shape_default_active_and_by_id(self):
        now = self.now_ts()
        a = self.add_project("alpha", active=True)
        b = self.add_project("beta")
        chat = history.new_record("m", str(self.ws))
        chat["id"], chat["title"] = CHAT_A, "My chat"
        self.inst.app.chats.store.save(chat)
        write(self.home, [call(ts=now, run="r1"), run(ts=now, run="r1", chat=CHAT_A), run(ts=now, run="r2", chat=CHAT_B),
                          call(ts=now, run="r2", project="alpha", pt=5, ct=5, cached=0),
                          call(ts=now, project="beta", pt=10, ct=0, cached=0, purpose="planner")])
        status, _h, body = self.c.get("/api/usage/project")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["project"], {"id": a["id"], "name": "alpha"})
        self.assertEqual(body["tokens"], 1210)
        self.assertEqual(body["ranges"]["today"]["tokens"], 1210)
        self.assertEqual(body["ranges"]["all"]["tokens"], body["tokens"])
        self.assertEqual([(t["id"], t["title"]) for t in body["ranges"]["all"]["top"]], [(CHAT_A, "My chat"), (CHAT_B, "Deleted chat")])
        status, _h, other = self.c.get(f"/api/usage/project?id={b['id']}")
        self.assertEqual(status, 200)
        self.assertEqual((other["project"], other["tokens"]), ({"id": b["id"], "name": "beta"}, 10))
        self.assertEqual(other["ranges"]["all"]["used_for"][0]["key"], "planner")
        _s, _h, totals = self.c.get("/api/usage/projects")
        self.assertEqual(totals["totals"][a["id"]], body["tokens"])

    def test_unknown_id_is_404(self):
        status, _h, body = self.c.get("/api/usage/project?id=nope")
        self.assertEqual(status, 404)
        self.assertIn("No such project.", json.dumps(body))

    def test_no_active_project_is_an_empty_200(self):
        for p in list(self.inst.app.projects.all()):
            self.inst.app.projects.remove(p["id"]) if hasattr(self.inst.app.projects, "remove") else None
        if self.inst.app.projects.active() is not None:
            self.skipTest("the harness always has an active project")
        status, _h, body = self.c.get("/api/usage/project")
        self.assertEqual(status, 200)
        self.assertEqual(body["project"], {"id": "", "name": ""})
        self.assertEqual((body["tokens"], body["ranges"]["all"]["used_for"], body["ranges"]["all"]["top"]), (0, [], []))

    def test_no_session_token_is_refused(self):
        bare = Client(self.inst, cookie=False, header=False)
        for path in ("/api/usage/projects", "/api/usage/project"):
            status, _h, _b = bare.get(path)
            self.assertIn(status, (401, 403), path)


class RemoteGateTests(GuiCase):
    """2.0.0 build 103: another computer on Free reaches the new routes exactly as /api/usage (with the token)."""

    def setUp(self):
        super().setUp()
        from unittest import mock
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from trigami import licensing
        from trigami.licensing import buildflags, keys as K
        from trigami.licensing.token import b64u_encode
        pub = b64u_encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        for p in (mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True), mock.patch.dict(os.environ, {K.LICENSE_TEST_ENV: pub})):
            p.start()
            self.addCleanup(p.stop)
        licensing.install(self.inst.app.home, post=mock.Mock(), mid="0" * 32)
        self.addCleanup(licensing.uninstall)

    def test_another_computer_without_pro_gets_them_like_api_usage(self):
        remote = {"headers": {"X-Forwarded-For": "100.64.9.9"}}  # a proxy header marks a request as from another device
        self.assertEqual(self.c.get("/api/usage", **remote)[0], 200)
        bare = Client(self.inst, cookie=False, header=False)
        for path in ("/api/usage/projects", "/api/usage/project"):
            self.assertEqual(self.c.get(path, **remote)[0], 200, path)
            self.assertEqual(bare.get(path, **remote)[0], 401, path)  # still needs the session token
            self.assertEqual(self.c.get(path)[0], 200, path)  # this computer's own window


if __name__ == "__main__":
    unittest.main()
