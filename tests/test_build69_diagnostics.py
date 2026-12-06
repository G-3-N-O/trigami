"""Build 69, package A6: the shared scrubber, detailed logging, the problem report, the wait breakdown on the run row, the live wait
event and the warm-up. Fakes only: no real engine, no real config home."""

from __future__ import annotations

import io
import json
import logging
import logging.handlers
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from trigami import diaglive, diaglog, hooks, problem_report, redact, speed, usage
from trigami.providers import waking

from .ui_harness import OPENAI_PATH, GuiCase, oa_text
from ._pro import needs_pro

TELEGRAM = "123456789:AAEhBP0av28dSBIZZ5Ks_bwoyERaSunxDhE"
ANTHROPIC = "sk-ant-api03-abcdefghijklmnop1234567890"


class TempHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()
        diaglog.reset_for_tests()
        diaglive.reset_for_tests()
        redact.clear_registered()
        self.addCleanup(diaglog.reset_for_tests)
        self.addCleanup(diaglive.reset_for_tests)
        self.addCleanup(redact.clear_registered)


# ---- 1. the scrubber -------------------------------------------------------------------------------------------------

class RedactTests(unittest.TestCase):
    def setUp(self):
        redact.clear_registered()
        self.addCleanup(redact.clear_registered)

    def test_known_key_formats_and_a_telegram_token_are_removed(self):
        text = f"key {ANTHROPIC} and bot {TELEGRAM} and hf_abcdefghijklmnopqrstuvwxyz1234 and AIzaSyA-1234567890abcdefghijklmnop"
        out = redact.scrub(text)
        for secret in (ANTHROPIC, TELEGRAM, "hf_abcdefghijklmnopqrstuvwxyz1234", "AIzaSyA-1234567890abcdefghijklmnop"):
            self.assertNotIn(secret, out)
        self.assertIn(redact.PLACEHOLDER, out)

    def test_a_jwt_and_a_bot_prefixed_token_are_removed(self):
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        self.assertNotIn(jwt, redact.scrub(f"token is {jwt} ok"))
        self.assertNotIn(TELEGRAM, redact.scrub(f"https://x/bot{TELEGRAM}/getMe"))

    def test_the_audit_filters_still_apply(self):
        out = redact.scrub("curl -H 'Authorization: Bearer abcdef123456' https://u:pw@host/path?token=zzz")
        self.assertNotIn("abcdef123456", out)
        self.assertNotIn("pw@", out)
        self.assertNotIn("zzz", out)

    def test_environment_values_named_like_secrets_are_removed_but_short_ones_are_not(self):
        with mock.patch.dict(os.environ, {"MY_SERVICE_TOKEN": "s3cr3t-value-9876", "SOME_KEY": "1", "OTHER_SECRET": "true", "PLAIN": "visible-value-123"}):
            out = redact.scrub("a s3cr3t-value-9876 b 1 c true d visible-value-123")
        self.assertNotIn("s3cr3t-value-9876", out)
        self.assertIn("visible-value-123", out)
        self.assertIn(" 1 ", out)

    def test_a_registered_value_is_scrubbed_with_its_escaped_spellings(self):
        redact.register('pa"ss\\w%rd 1')
        for spelling in ('pa"ss\\w%rd 1', 'pa\\"ss\\\\w%rd 1', "pa%22ss%5Cw%25rd%201", "pa%22ss%5Cw%25rd+1"):
            self.assertNotIn("ss", redact.scrub("value: " + spelling + " end").replace("[redacted]", "").replace("value", "").replace("ssw", ""), spelling)
        self.assertEqual(redact.registered_count(), 1)
        redact.unregister('pa"ss\\w%rd 1')
        self.assertEqual(redact.registered_count(), 0)

    def test_a_registered_value_that_is_too_short_is_ignored(self):
        redact.register("abc")
        self.assertEqual(redact.registered_count(), 0)
        self.assertEqual(redact.scrub("abc def"), "abc def")

    def test_longest_registered_value_goes_first(self):
        redact.register("hunter2")
        redact.register("hunter2-extra")
        self.assertEqual(redact.scrub("x hunter2-extra y"), "x [redacted] y")

    def test_scrub_obj_drops_secret_named_values_and_cleans_strings(self):
        obj = {"name": "ok", "api_key": "abc", "nested": {"auth_token": "t", "note": f"see {ANTHROPIC}"}, "list": [{"password": "p"}], "count": 3, "token": ""}
        out = redact.scrub_obj(obj)
        self.assertEqual(out["api_key"], redact.PLACEHOLDER)
        self.assertEqual(out["nested"]["auth_token"], redact.PLACEHOLDER)
        self.assertNotIn(ANTHROPIC, json.dumps(out))
        self.assertEqual(out["list"][0]["password"], redact.PLACEHOLDER)
        self.assertEqual(out["count"], 3)
        self.assertEqual(out["token"], "")

    def test_the_home_folder_becomes_a_tilde_only_when_asked(self):
        home = str(Path.home())
        self.assertIn(home, redact.scrub(f"{home}\\x"))
        self.assertTrue(redact.scrub(f"{home}\\x", paths=True).startswith("~"))

    def test_scrub_never_raises_and_never_returns_the_input_on_failure(self):
        with mock.patch("trigami.audit.redact", side_effect=RuntimeError("boom")):
            self.assertEqual(redact.scrub("secret stuff"), redact.PLACEHOLDER)
        self.assertEqual(redact.scrub(None), "")

    def test_the_full_log_uses_the_shared_scrubber(self):
        from trigami import fulllog
        redact.register("registered-secret-1")
        self.assertNotIn("registered-secret-1", fulllog._clean("see registered-secret-1 here"))


# ---- 2. detailed logging ---------------------------------------------------------------------------------------------

class DetailedLoggingTests(TempHome):
    def flush(self):
        for h in logging.getLogger("trigami").handlers:
            h.flush()

    def text(self):
        self.flush()
        return "".join(p.read_text(encoding="utf-8") for p in diaglog.log_files(self.home))

    def test_off_by_default_writes_nothing_and_installs_no_handler(self):
        self.assertFalse(diaglog.configure(self.home))
        diaglog.model_call(run="r", model="m", secs=1, prompt_tokens=1, completion_tokens=1)
        diaglog.on_before_tool(run="r", tool="shell", args={"command": "dir"})
        self.assertFalse(diaglog.enabled())
        self.assertEqual(diaglog.log_files(self.home), [])
        self.assertFalse((self.home / "diag").exists())

    def test_the_switch_survives_a_restart(self):
        diaglog.set_enabled(self.home, True)
        diaglog.reset_for_tests()
        self.assertTrue(diaglog.configure(self.home))
        self.assertTrue(diaglog.enabled())
        diaglog.set_enabled(self.home, False)
        diaglog.reset_for_tests()
        self.assertFalse(diaglog.configure(self.home))

    def test_calls_tools_and_errors_are_written_and_scrubbed(self):
        diaglog.set_enabled(self.home, True)
        redact.register("hunter2-secret")
        diaglog.model_call(run="r1", model="m1", secs=2.5, prompt_tokens=100, completion_tokens=7, prefill_ms=1200, decode_ms=900)
        diaglog.on_run_start(run="r1", task="a private task text that must not appear")
        diaglog.on_before_tool(run="r1", tool="shell", args={"command": f"echo hunter2-secret {ANTHROPIC}"})
        diaglog.on_after_tool_result(run="r1", step=1, tool="shell", args={}, status="error", text=f"failed with {TELEGRAM}")
        try:
            raise ValueError(f"bad value hunter2-secret {ANTHROPIC}")
        except ValueError:
            logging.getLogger("trigami.somewhere").exception("a failure")
        out = self.text()
        self.assertIn("model call run=r1 model=m1", out)
        self.assertIn("secs=2.50", out)
        self.assertIn("tool call run=r1 tool=shell", out)
        self.assertIn("Traceback", out)
        self.assertIn("ValueError", out)
        for secret in ("hunter2-secret", ANTHROPIC, TELEGRAM, "private task text"):
            self.assertNotIn(secret, out)

    def test_memory_tools_are_logged_by_name_only(self):
        diaglog.set_enabled(self.home, True)
        diaglog.on_before_tool(run="r", tool="remember", args={"command": "the note says my pin is 4711", "text": "the note"})
        diaglog.on_after_tool_result(run="r", step=1, tool="remember", args={}, status="error", text="note body 4711")
        out = self.text()
        self.assertIn("tool=remember", out)
        self.assertNotIn("4711", out)
        self.assertNotIn("note body", out)

    def test_the_log_is_capped_and_rotated(self):
        with mock.patch.object(diaglog, "LOG_BYTES", 2000):
            diaglog.set_enabled(self.home, True)
            for i in range(400):
                diaglog.model_call(run=f"run{i}", model="m", secs=1, prompt_tokens=1, completion_tokens=1)
            self.flush()
        files = diaglog.log_files(self.home)
        self.assertGreaterEqual(len(files), 2)
        self.assertLessEqual(len(files), diaglog.LOG_FILES)
        for p in files:
            self.assertLess(p.stat().st_size, 2000 + 600)

    def test_switching_off_removes_the_handler_and_stops_writing(self):
        diaglog.set_enabled(self.home, True)
        self.assertTrue(any(isinstance(h, logging.handlers.RotatingFileHandler) for h in logging.getLogger("trigami").handlers))
        diaglog.set_enabled(self.home, False)
        self.assertFalse(any(isinstance(h, logging.handlers.RotatingFileHandler) for h in logging.getLogger("trigami").handlers))
        before = self.text()
        diaglog.model_call(run="late", model="m", secs=1, prompt_tokens=1, completion_tokens=1)
        self.assertEqual(self.text(), before)

    def test_the_hooks_feed_the_log(self):
        hooks.clear()
        self.addCleanup(hooks.clear)
        diaglog.register_hooks()
        diaglog.set_enabled(self.home, True)
        hooks.emit("run_start", run="rr", task="x")
        hooks.emit("before_tool", run="rr", tool="shell", args={"command": "pytest -q"})
        hooks.emit("after_tool_result", run="rr", step=1, tool="shell", args={}, status="ok", text="3 passed")
        hooks.emit("run_end", run="rr", status="done", steps=1)
        out = self.text()
        self.assertIn("run rr started", out)
        self.assertIn("command='pytest (1 arguments)'", out)
        self.assertNotIn("-q", out)
        self.assertIn("tool result run=rr step=1 tool=shell status=ok", out)
        self.assertNotIn("3 passed", out)   # a good result's text is never logged

    def test_the_recorder_writes_model_calls_and_the_run_line(self):
        diaglog.set_enabled(self.home, True)
        rec = usage.Recorder(self.home, run="u1", caller="GUI", project="p", model="m", cloud=False)
        turn = mock.Mock(model="m", prompt_tokens=50, text="hi", tool_calls=[], timings={"prefill_ms": 10, "decode_ms": 20, "completion_tokens": 3})
        rec.call(turn, 100, 1.5)
        rec.finish("done", 2)
        out = self.text()
        self.assertIn("model call run=u1 model=m", out)
        self.assertIn("run u1 ended: status=done steps=2", out)

    def test_the_log_folder_is_inside_the_protected_config_home(self):
        from trigami.guard import HardDeny
        home = self.home.resolve()   # the guard compares resolved paths
        hd = HardDeny.build(home)
        diaglog.set_enabled(home, True)
        self.assertTrue(hd.check(diaglog.log_path(home).resolve()))
        self.assertTrue(hd.check(diaglog.diag_dir(home).resolve() / "diag.json"))


# ---- 3. where the wait went (item 7c) --------------------------------------------------------------------------------

TIMING = {"wall_secs": 144.0, "model_secs": 140.0, "prefill_secs": 4.0, "decode_secs": 3.0, "tool_secs": 1.2, "check_secs": 0.3}


class WaitBreakdownTests(TempHome):
    def test_the_split_is_engine_reading_writing_commands(self):
        w = speed.wait_breakdown(TIMING)
        self.assertEqual((w["engine"], w["reading"], w["writing"], w["commands"]), (133.0, 4.0, 3.0, 1.2))
        self.assertEqual(speed.plain_wait(w), "Of 144 s: waiting on the engine 133 s, reading the prompt 4 s, writing the answer 3 s, running commands 1 s.")

    def test_without_a_split_nothing_is_invented(self):
        w = speed.wait_breakdown({"wall_secs": 20, "model_secs": 18, "tool_secs": 0, "prefill_secs": 0, "decode_secs": 0})
        self.assertIsNone(w["engine"])
        self.assertEqual(speed.plain_wait(w), "Of 20 s: the model took 18 s in all.")
        self.assertNotIn("engine", speed.plain_wait(w))

    def test_garbage_in_gives_empty_out(self):
        self.assertEqual(speed.plain_wait(speed.wait_breakdown(None)), "")
        self.assertEqual(speed.plain_wait({}), "")

    def test_the_timing_line_starts_with_the_plain_sentence(self):
        line = speed.describe_timing(dict(TIMING, model_calls=2, side_calls=0, prompt_tokens=10, evaluated_tokens=5, cache_hit_rate=0.5, completion_tokens=3))
        self.assertTrue(line.startswith("Of 144 s: waiting on the engine 133 s"))
        self.assertIn("calls (0 side)", line)

    def test_the_run_row_carries_the_breakdown_and_the_view_lists_recent_runs(self):
        rec = usage.Recorder(self.home, run="a1", caller="GUI", project="Proj", model="m", cloud=False)
        rec.event("run_timing", dict(TIMING, line="x"))
        rec.finish("done", 3)
        old = usage.Recorder(self.home, run="b1", caller="GUI", project="Old", model="m", cloud=False)
        old.finish("done", 1)   # no timing: only the total
        recs = [r for r in usage.read_records(self.home) if r["t"] == "run"]
        self.assertEqual(len(recs), 2)
        self.assertEqual(next(r for r in recs if r["run"] == "a1")["wait"]["engine"], 133.0)
        self.assertNotIn("wait", next(r for r in recs if r["run"] == "b1"))
        view = usage.build_view(self.home)
        texts = {r["project"]: r["text"] for r in view["recent_runs"]}
        self.assertTrue(texts["Proj"].startswith("Of 144 s: waiting on the engine 133 s"))
        self.assertRegex(texts["Old"], r"^\d+ s in all\.$")


# ---- 4. what a run is doing while it waits (item 75) -----------------------------------------------------------------

class LiveWaitTests(TempHome):
    def setUp(self):
        super().setUp()
        self.sent = []
        diaglive.set_bus(lambda kind, data: self.sent.append((kind, data)))
        hooks.clear()
        self.addCleanup(hooks.clear)
        diaglive.register_hooks()

    def phases(self):
        return [d["phase"] for k, d in self.sent if k == "diag_wait"]

    def test_a_run_goes_through_reading_tool_engine_and_clears(self):
        hooks.emit("run_start", run="r1", task="t")
        hooks.emit("before_tool", run="r1", tool="shell", args={})
        hooks.emit("after_tool_result", run="r1", step=1, tool="shell", args={}, status="ok", text="")
        hooks.emit("run_end", run="r1", status="done", steps=2)
        self.assertEqual(self.phases(), ["reading", "tool", "engine", ""])
        self.assertEqual(self.sent[1][1]["tool"], "shell")
        self.assertEqual(self.sent[2][1]["step"], 2)
        self.assertEqual(diaglive.active_count(), 0)

    def test_the_first_streamed_word_turns_the_wait_into_writing_once(self):
        hooks.emit("run_start", run="r1", task="t")
        diaglive.note_token()
        diaglive.note_token()
        self.assertEqual(self.phases(), ["reading", "writing"])

    def test_the_wait_status_hook_says_how_long_and_what_kind_of_wait(self):
        hooks.emit("run_start", run="r1", task="t")
        hooks.emit("wait_status", run="r1", step=1, message="m")
        hooks.emit("wait_status", run="r1", step=3, message="m")
        last = [d for k, d in self.sent][-2:]
        self.assertEqual([x["phase"] for x in last], ["reading", "engine"])
        with mock.patch.object(diaglive, "_waking", lambda: True):
            hooks.emit("wait_status", run="r1", step=3, message="m")
        self.assertEqual(self.sent[-1][1]["phase"], "waking")

    def test_nothing_is_sent_before_a_bus_is_known_and_a_broken_bus_is_survived(self):
        diaglive.set_bus(None)
        hooks.emit("run_start", run="r2", task="t")
        self.assertEqual(self.sent, [])
        diaglive.set_bus(mock.Mock(side_effect=RuntimeError("down")))
        hooks.emit("run_end", run="r2", status="done", steps=1)   # must not raise

    def test_the_recorder_tells_the_live_tracker_about_the_first_word(self):
        hooks.emit("run_start", run="r1", task="t")
        rec = usage.Recorder(self.home, run="u", caller="GUI", project="p", model="m", cloud=False)
        rec.event("thinking", {"chars": 3})
        self.assertEqual(self.phases(), ["reading", "writing"])


# ---- 5. the problem report (item 7b) ---------------------------------------------------------------------------------

class ProblemReportTests(TempHome):
    def setUp(self):
        super().setUp()
        diaglog.set_enabled(self.home, True)
        diaglog.model_call(run="r1", model="m", secs=3, prompt_tokens=10, completion_tokens=2)
        try:
            raise RuntimeError(f"engine broke {ANTHROPIC}")
        except RuntimeError:
            logging.getLogger("trigami.x").exception("boom")
        for h in logging.getLogger("trigami").handlers:
            h.flush()
        rec = usage.Recorder(self.home, run="r1", caller="GUI", project="P", model="m", cloud=False)
        rec.event("run_timing", dict(TIMING, line=""))
        rec.finish("provider_error", 2, error=f"server said no {TELEGRAM}")
        rows = [
            {"ts": "2026-11-15T10:00:00+00:00", "tool": "shell", "args": {"command": "git push --force origin main " + "x" * 400}, "verdict": "deny", "auto_allowed": False,
             "confirmed": None, "reason": f"force push, token {ANTHROPIC}"},
            {"ts": "2026-11-15T10:01:00+00:00", "tool": "remember", "args": {"text": "my pin is 4711"}, "verdict": "allow", "auto_allowed": True, "confirmed": None,
             "reason": "the note says 4711"},
            {"ts": "2026-11-15T10:02:00+00:00", "tool": "read_file", "args": {"path": "a.txt"}, "verdict": "allow", "auto_allowed": True, "confirmed": None, "reason": ""},
        ]
        (self.home / "audit.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        (self.home / "gui.json").write_text(json.dumps({
            "auth_token": "tok-gui-secret-0123456789", "advanced": {"max_steps": 40, "full_logs": False}, "ui": {"theme": "dark"},
            "notify": {"ntfy_topic": "my-private-topic-xyz", "email": "me@example.com"}, "projects": ["C:/secret/project"]}), encoding="utf-8")
        (self.home / "full-log.jsonl").write_text('{"text": "FULLLOG-QUESTION"}\n', encoding="utf-8")
        (self.home / "memory").mkdir()
        (self.home / "memory" / "notes.md").write_text("MEMORYNOTE", encoding="utf-8")

    def blob(self, files):
        return b"\n".join(files.values()).decode("utf-8", "replace")

    def test_the_file_list_and_what_each_holds(self):
        files = problem_report.collect(self.home, {})
        self.assertEqual(list(files), ["README.txt", "version.json", "settings.json", "run-timings.json", "command-verdicts.json", "detailed.log", "last-errors.txt"])
        self.assertEqual(set(files) - set(problem_report.DESCRIPTIONS), set())
        ver = json.loads(files["version.json"])
        self.assertTrue(ver["version"] and ver["build"])
        timings = json.loads(files["run-timings.json"])
        self.assertTrue(timings["runs"][0]["where_the_time_went"].startswith("Of 144 s"))
        verdicts = json.loads(files["command-verdicts.json"])
        self.assertEqual([v["verdict"] for v in verdicts], ["deny", "allow", "allow"])
        self.assertEqual((verdicts[0]["program"], verdicts[0]["arguments"]), ("git", 5))
        self.assertNotIn("command", verdicts[0])
        self.assertNotIn("command", verdicts[2])

    def test_no_secret_and_nothing_private_reaches_any_file(self):
        redact.register("tok-gui-secret-0123456789")
        files = problem_report.collect(self.home, {})
        text = self.blob(files)
        for bad in (ANTHROPIC, TELEGRAM, "tok-gui-secret-0123456789", "my-private-topic-xyz", "me@example.com", "C:/secret/project", "FULLLOG-QUESTION",
                    "MEMORYNOTE", "4711"):
            self.assertNotIn(bad, text, bad)
        self.assertIn("RuntimeError", files["detailed.log"].decode())
        self.assertIn("notify", json.loads(files["settings.json"])["other_sections_not_copied"])

    def test_without_a_log_the_log_file_is_left_out_and_the_errors_say_why(self):
        diaglog.set_enabled(self.home, False)
        for p in diaglog.log_files(self.home):
            p.unlink()
        files = problem_report.collect(self.home, {})
        self.assertNotIn("detailed.log", files)
        self.assertIn("Detailed logging was off", problem_report.collect(Path(self._tmp.name), {})["last-errors.txt"].decode())

    def test_models_are_listed_without_keys(self):
        e = mock.Mock(protocol="openai", model="m", base_url="http://u:pw@10.0.0.5:8000/v1?key=abc", hosted=False, pair="", own_hardware=True,
                      context_window=8192, tool_mode="native", wake_start=())
        out = json.loads(problem_report.collect(self.home, {"basalt": e})["settings.json"])
        m = out["models"][0]
        self.assertEqual((m["name"], m["own_hardware"], m["context_window"]), ("basalt", True, 8192))
        self.assertNotIn("pw@", m["base_url"])
        self.assertNotIn("key=abc", m["base_url"])

    def test_the_saved_zip_is_exactly_what_was_listed_and_expires(self):
        t = [100.0]
        prep = problem_report.prepare(self.home, {}, now=lambda: t[0])
        names = [f["name"] for f in prep["files"]]
        data = problem_report.zip_bytes(prep["id"], now=lambda: t[0])
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(z.namelist(), names)
            self.assertIsNone(z.testzip())
            self.assertEqual(z.read("version.json").decode(), problem_report.file_text(prep["id"], "version.json", now=lambda: t[0]))
        self.assertIsNone(problem_report.zip_bytes("not-the-id", now=lambda: t[0]))
        self.assertIsNone(problem_report.file_text(prep["id"], "../../etc/passwd", now=lambda: t[0]))
        t[0] += problem_report.HOLD_S + 1
        self.assertIsNone(problem_report.zip_bytes(prep["id"], now=lambda: t[0]))
        again = problem_report.prepare(self.home, {})
        problem_report.prepare(self.home, {})   # one slot: the first id is gone
        self.assertIsNone(problem_report.zip_bytes(again["id"]))

    def test_a_huge_log_is_cut(self):
        p = diaglog.log_path(self.home)
        p.write_text("2026-11-15 10:00:00 INFO trigami: x\n" * 60000, encoding="utf-8")
        files = problem_report.collect(self.home, {})
        self.assertLess(sum(len(b) for b in files.values()), problem_report.TOTAL_MAX + 5000)
        self.assertLessEqual(len(files["detailed.log"]), problem_report.FILE_MAX + 100)


# ---- 6. the warm-up (item 68) ----------------------------------------------------------------------------------------

def entry(**kw):
    base = dict(name="eng", protocol="openai", pair="", wake_start=(), base_url="http://127.0.0.1:9/v1", model="m", own_hardware=False,
                own_hardware_for="", hosted=False)
    base.update(kw)
    e = mock.Mock(**base)
    e.api_key = lambda: ""
    return e


class WarmUpTests(TempHome):
    def setUp(self):
        super().setUp()
        waking.reset_warm_for_tests()
        self.addCleanup(waking.reset_warm_for_tests)
        self.calls = []
        # a real request would go to a real engine: make it impossible
        p = mock.patch("httpx.post", side_effect=AssertionError("a warm-up test must never reach the network"))
        p.start()
        self.addCleanup(p.stop)

    def warm(self, e, **kw):
        return waking.warm_up(e, self.home, check=lambda: self.calls.append(1) or True, background=False, **kw)

    def test_a_model_on_this_computer_is_warmed_once_per_idle_period(self):
        t = [1000.0]
        e = entry()
        self.assertEqual(self.warm(e, now=lambda: t[0]), {"started": True, "why": ""})
        self.assertEqual(self.warm(e, now=lambda: t[0] + 60)["why"], "warm already")
        self.assertEqual(self.calls, [1])
        self.assertTrue(self.warm(e, now=lambda: t[0] + waking.WARM_IDLE_S + 1)["started"])
        self.assertEqual(len(self.calls), 2)

    def test_a_recent_answer_counts_as_warm(self):
        r = self.warm(entry(), now=lambda: 500.0, last_answer=lambda key: 450.0)
        self.assertEqual(r["why"], "warm already")
        self.assertEqual(self.calls, [])

    def test_never_while_a_task_is_running(self):
        self.assertEqual(self.warm(entry(), busy=True)["why"], "a task is running")
        self.assertEqual(self.calls, [])

    def test_never_for_cloud_sign_in_shared_or_self_started_models(self):
        cases = {
            "hosted api": entry(base_url="https://api.example.com/v1", hosted=True),
            "cloud host not marked": entry(base_url="https://api.example.com/v1"),
            "a lan host not marked as owned": entry(base_url="http://10.0.0.54:8765/v1"),
            "sign-in model": entry(protocol="claude-cli"),
            "shared": entry(pair="p1"),
            "wake on demand": entry(wake_start=("basalt", "serve")),
            "no model": None,
        }
        for label, e in cases.items():
            r = self.warm(e)
            self.assertFalse(r["started"], label)
            self.assertTrue(r["why"], label)
        self.assertEqual(self.calls, [])

    def test_an_owned_lan_host_is_allowed_only_with_the_recorded_flag(self):
        e = entry(base_url="http://10.0.0.54:8765/v1", own_hardware=True, own_hardware_for="10.0.0.54")
        with mock.patch("trigami.tripwire.model_held", lambda home, ent: False):
            self.assertTrue(self.warm(e)["started"])
        waking.reset_warm_for_tests()
        e2 = entry(base_url="http://10.0.0.54:8765/v1", own_hardware=True, own_hardware_for="")
        self.assertFalse(self.warm(e2)["started"])

    def test_a_failing_request_is_swallowed_and_does_not_block_the_next_try_forever(self):
        r = waking.warm_up(entry(), self.home, check=lambda: (_ for _ in ()).throw(RuntimeError("down")), background=False)
        self.assertTrue(r["started"])
        self.assertEqual(waking._WARM_BUSY, set())

    def test_the_default_request_is_one_token_and_uses_the_models_own_address(self):
        seen = {}

        def fake_check(base, model, headers, timeout=0):
            seen.update(base=base, model=model, timeout=timeout)
            return lambda: True
        with mock.patch.object(waking, "tiny_completion_check", fake_check):
            waking.warm_up(entry(), self.home, background=False)
        self.assertEqual(seen["base"], "http://127.0.0.1:9/v1")
        self.assertEqual(seen["model"], "m")


# ---- 7. the routes, through a running instance with a stub model -----------------------------------------------------

class RouteTests(GuiCase):
    def setUp(self):
        super().setUp()
        diaglog.reset_for_tests()
        diaglive.reset_for_tests()
        redact.clear_registered()
        waking.reset_warm_for_tests()
        from trigami import agent
        diaglog.register_hooks()    # other tests clear the hook bus; the plug-in registers once, at import
        diaglive.register_hooks()
        agent._LAST_ANSWER.clear()   # an earlier test's answer would count as "warm already"
        self.addCleanup(diaglog.reset_for_tests)
        self.addCleanup(diaglive.reset_for_tests)
        self.addCleanup(redact.clear_registered)
        self.addCleanup(waking.reset_warm_for_tests)
        self.addCleanup(agent._LAST_ANSWER.clear)
        self.addCleanup(problem_report.discard)
        self.addCleanup(hooks.clear)

    def test_the_switch_and_the_report_end_to_end(self):
        s, _h, st = self.c.get("/api/diag/state")
        self.assertEqual((s, st["detailed_logging"]), (200, False))
        self.assertEqual(self.c.post("/api/diag/logging", {"on": "yes"})[0], 400)
        s, _h, st = self.c.post("/api/diag/logging", {"on": True})
        self.assertEqual((s, st["detailed_logging"]), (200, True))
        self.assertTrue(self.state().get("diag", {}).get("detailed_logging"))
        s, _h, prep = self.c.post("/api/diag/report/prepare")
        self.assertEqual(s, 200)
        names = [f["name"] for f in prep["files"]]
        self.assertIn("README.txt", names)
        s, h, data = self.c.get("/api/diag/report/file?id=" + prep["id"])
        self.assertEqual(s, 200)
        self.assertIn("attachment", h.get("Content-Disposition", ""))
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(z.namelist(), names)
            self.assertNotIn(self.inst.token, b"".join(z.read(n) for n in names).decode("utf-8", "replace"))
        s, _h, view = self.c.get("/api/diag/report/view?id=" + prep["id"] + "&name=README.txt")
        self.assertEqual(s, 200)
        self.assertIn("Nothing was sent", view["text"])
        self.assertEqual(self.c.get("/api/diag/report/file?id=nope")[0], 404)
        self.c.post("/api/diag/logging", {"on": False})

    @needs_pro
    def test_report_and_switch_routes_need_the_token_and_refuse_a_remote_client(self):
        from .ui_harness import Client
        bare = Client(self.inst, cookie=False, header=False)
        for method, path in (("GET", "/api/diag/state"), ("POST", "/api/diag/report/prepare"), ("POST", "/api/diag/warm")):
            self.assertEqual(bare.request(method, path, {} if method == "POST" else None)[0], 401, path)
        remote = Client(self.inst, headers=None) if False else self.c
        for method, path in (("GET", "/api/diag/state"), ("POST", "/api/diag/logging"), ("POST", "/api/diag/report/prepare"), ("GET", "/api/diag/report/file?id=x")):
            s, _h, _b = remote.request(method, path, {"on": True} if method == "POST" else None, headers={"X-Forwarded-For": "10.0.0.9"})
            self.assertEqual(s, 403, path)
        # the warm-up is the one route a remote page may reach (it sits beside /api/model/wake)
        s, _h, _b = remote.request("POST", "/api/diag/warm", {}, headers={"X-Forwarded-For": "10.0.0.9"})
        self.assertNotEqual(s, 403)

    def test_warm_up_route_sends_one_tiny_request_to_the_stub_only_once(self):
        before = len(self.chat_requests())
        s, _h, r = self.c.post("/api/diag/warm", {})
        self.assertEqual((s, r["started"], r["why"]), (200, True, ""))
        wait = time.monotonic() + 10
        while len(self.chat_requests()) == before and time.monotonic() < wait:
            time.sleep(0.05)
        self.assertEqual(len(self.chat_requests()), before + 1)
        req = self.chat_requests()[-1]["body"] if "body" in self.chat_requests()[-1] else {}
        if req:
            self.assertEqual(req.get("max_tokens"), 1)
        s, _h, r2 = self.c.post("/api/diag/warm", {})
        self.assertEqual((r2["started"], r2["why"] in ("warm already", "already warming")), (False, True))

    def test_a_real_run_publishes_the_wait_events_and_records_the_breakdown(self):
        from .ui_harness import SseReader, wait_for
        self.stub.script[OPENAI_PATH] = [oa_text("all done")]
        sse = SseReader(self.inst)
        self.addCleanup(sse.close)
        self.c.get("/api/diag/state")   # the page's first request tells the hooks which bus to use
        self.c.post("/api/run", {"task": "Reply with exactly: ok"})
        self.finish_run()
        wait_for(lambda: sse.events("diag_wait"))
        phases = [f["data"]["phase"] for f in sse.events("diag_wait")]
        self.assertEqual(phases[0], "reading")
        wait_for(lambda: [r for r in usage.read_records(self.home) if r.get("t") == "run"])
        run = [r for r in usage.read_records(self.home) if r.get("t") == "run"][-1]
        self.assertIn("wait", run)
        self.assertIn("recent_runs", self.c.get("/api/usage?period=day")[2])


if __name__ == "__main__":
    unittest.main()


# ---- round 2: passwords in commands, provider errors, and where every second went -------------------------------------------

class CommandPasswordTests(TempHome):
    FORMS = [
        ("mysql -u root -pHunter2xyz mydb", "Hunter2xyz"),
        ("curl -u admin:S3cretPass https://example.com/x", "S3cretPass"),
        ("sshpass -p S3cretPass ssh host", "S3cretPass"),
        ("export DB_PASS=S3cretPass", "S3cretPass"),
        ("set APP_PWD=S3cretPass", "S3cretPass"),
        ("psql postgresql://dbuser:S3cretPass@host/db", "S3cretPass"),
        ("git clone ftp://u:S3cretPass@host/r", "S3cretPass"),
        ("net use \\\\srv\\share S3cretPass /user:bob", "S3cretPass"),
        ("curl https://ntfy.sh/my-private-topic-xyz -d done", "my-private-topic-xyz"),
        ("tool --password hunter2xyz --go", "hunter2xyz"),
        ("tool --password=hunter2xyz", "hunter2xyz"),
    ]

    def test_every_form_is_scrubbed(self):
        for text, secret in self.FORMS:
            out = redact.scrub(text)
            self.assertNotIn(secret, out, text)
            self.assertIn(redact.PLACEHOLDER, out, text)

    def test_ordinary_flags_are_left_alone(self):
        for text in ("mkdir -p build", "ssh -p 22 host", "docker run -p 8080:80 -u 1000:1000 img", "mysql -p mydb", "net use /delete *"):
            self.assertEqual(redact.scrub(text), text)

    def test_the_log_keeps_only_program_and_count(self):
        diaglog.set_enabled(self.home, True)
        cmd = "sshpass -p S3cretPass ssh me@host --weird Qz9xPassword"
        diaglog.on_before_tool(run="r", tool="shell", args={"command": cmd})
        diaglog.on_after_tool_result(run="r", step=1, tool="shell", args={"command": cmd}, status="error", text=f"failed: {cmd}")
        for h in logging.getLogger("trigami").handlers:
            h.flush()
        log = "".join(p.read_text(encoding="utf-8") for p in diaglog.log_files(self.home))
        self.assertIn("sshpass (6 arguments)", log)
        for bad in ("S3cretPass", "Qz9xPassword"):
            self.assertNotIn(bad, log)

    def test_command_summary_skips_leading_assignments_and_folders(self):
        self.assertEqual(redact.command_summary('DB_PASS=S3cret "C:\\Program Files\\Git\\git.exe" push origin'), ("git", 2))
        self.assertEqual(redact.command_summary(""), ("", 0))

    def test_more_tools_are_name_only(self):
        for t in ("save_lesson", "skill_propose", "skill_view", "remember_picture"):
            self.assertIn(t, diaglog.MEMORY_TOOLS)
            self.assertEqual(diaglog._command_text(t, {"command": "x y"}), "")

    def test_verdicts_never_carry_the_command_text(self):
        from trigami.config import audit_log_path
        path = Path(audit_log_path(self.home))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"ts": "t", "tool": "shell", "args": {"command": "mysql -u root -pHunter2xyz db"}, "verdict": "allow",
                                    "reason": "runs mysql, token " + ANTHROPIC}) + "\n", encoding="utf-8")
        text = json.dumps(problem_report._verdicts(self.home))
        self.assertNotIn("Hunter2xyz", text)
        self.assertNotIn(ANTHROPIC, text)
        self.assertIn('"program": "mysql"', text)


class ProviderErrorTests(TempHome):
    def test_status_and_type_kept_and_the_rest_cut_after_scrubbing(self):
        err = 'Error code: 429 - {"error": {"type": "rate_limit_error", "message": "' + "slow down " * 40 + ANTHROPIC + '"}}'
        brief = redact.error_brief(err)
        self.assertTrue(brief.startswith("HTTP 429 rate_limit_error: "))
        self.assertLessEqual(len(brief), len("HTTP 429 rate_limit_error: ") + redact.ERROR_KEEP)
        self.assertNotIn("sk-ant", brief)

    def test_a_key_that_the_cut_would_split_is_still_gone(self):
        self.assertNotIn("sk-ant", redact.error_brief("x" * 60 + " " + ANTHROPIC))

    def test_the_ledger_row_uses_it(self):
        rec = usage.Recorder(self.home, run="e1", caller="GUI", project="P", model="m", cloud=False)
        rec.finish("provider_error", 1, error="503 service unavailable " + "z" * 500)
        row = next(r for r in usage.read_records(self.home) if r["t"] == "run")
        self.assertTrue(row["error"].startswith("HTTP 503"))
        self.assertLessEqual(len(row["error"]), 100)


class EveryIntervalHasAName(TempHome):
    def test_a_synthetic_run_leaves_almost_nothing_as_other(self):
        rt = speed.RunTiming()
        t0 = rt._t0
        clock = {"now": t0}
        with mock.patch("trigami.speed.time.monotonic", lambda: clock["now"]):
            turn = mock.Mock(prompt_tokens=100, text="hi", tool_calls=[], timings={"prefill_ms": 2000, "decode_ms": 3000, "completion_tokens": 10})
            clock["now"] = t0 + 12.0          # 2 s getting ready, then a 10 s model call
            rt.model_call(1, "main", turn, 10.0)
            clock["now"] = t0 + 22.0          # a 10 s command, 6 s of it waiting for an approval
            rt.add_tool(10.0)
            rt.add_wait("approval", 6.0, inside_command=True)
            clock["now"] = t0 + 25.0          # a 3 s check
            rt.add_check(3.0)
            clock["now"] = t0 + 26.5          # the end-of-run card
            s = rt.summary()
        self.assertEqual((s["prep_secs"], s["tool_secs"], s["waits"]), (2.0, 4.0, {"approval": 6.0}))
        self.assertEqual(s["wrap_secs"], 1.5)
        self.assertLess(s["other_secs"], 1.0)
        w = speed.wait_breakdown(s)
        self.assertEqual((w["approval"], w["commands"], w["getting_ready"], w["wrapping_up"]), (6.0, 4.0, 2.0, 1.5))
        said = speed.plain_wait(w)
        self.assertIn("waiting for your approval 6 s", said)
        self.assertIn("getting ready 2 s", said)

    def test_waking_and_retrying_are_named_and_taken_out_of_the_rest(self):
        t = dict(TIMING, other_secs=20.0, prep_secs=0.0, wrap_secs=0.0, waits={})
        w = speed.wait_breakdown(t, run_secs=150.0, extra={"waking": 100.0, "retrying": 12.0})
        self.assertEqual((w["engine"], w["waking"], w["retrying"], w["setup"], w["other"], w["total"]), (33.0, 100.0, 12.0, 6.0, 8.0, 150.0))
        said = speed.plain_wait(w)
        for words in ("waking the engine 100 s", "retrying after an error 12 s", "starting up 6 s", "other 8 s"):
            self.assertIn(words, said)

    def test_an_old_run_row_has_no_other_and_nothing_is_invented(self):
        w = speed.wait_breakdown(TIMING)
        self.assertIsNone(w["other"])
        self.assertNotIn("other", speed.plain_wait(w))

    def test_the_recorder_names_a_retry_and_a_wake_from_the_events(self):
        rec = usage.Recorder(self.home, run="w1", caller="GUI", project="P", model="m", cloud=False)
        rec._mark -= 9.0                       # nine seconds since the last finished step, then a call failed
        rec.event("retry", {"reason": "boom"})
        diaglive._set("hook-run", 1, "waking", 0.0)
        time.sleep(0.02)
        diaglive.note_token()
        self.assertGreater(diaglive.waking_secs(rec._t0m), 0.0)
        rec.event("run_timing", dict(TIMING, other_secs=15.0, prep_secs=0.0, wrap_secs=0.0, waits={}))
        rec.finish("done", 1)
        w = next(r for r in usage.read_records(self.home) if r["t"] == "run")["wait"]
        self.assertGreaterEqual(w["retrying"], 8.9)
        self.assertLess(w["other"], 7.0)
