"""Gaps closed after the fallback and worker landed: the audit log of hand-offs, the daily cap across
programs, the command line taking the run lock, Braveheart and the spend-cap files, `--max-turns`, and the
shared loop-guard helper. No real model, no real Claude or Codex, no network."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from trigami import cli, nested
from trigami.audit import AuditLog
from trigami.config import Settings, with_braveheart
from trigami.fallback import (
    CODEX_ASK_WARNING, DayCounter, FallbackConfig, FallbackProvider, save_config, wrap_provider,
)
from trigami.guard import HardDeny
from trigami.policy import ALLOW, DENY, Policy
from trigami.providers import cli as cli_mod
from trigami.providers import make_provider
from trigami.providers.base import AssistantTurn, ProviderError
from trigami.registry import ModelEntry
from trigami.runlock import RunLock, exclusive

from .stub_server import StubServer
from .test_agent import OPENAI_PATH, oa_text
from .test_fallback import Fake, entry

REPO = Path(__file__).resolve().parent.parent


def audit_lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class AuditTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.log_path = self.home / "audit.jsonl"
        self.audit = AuditLog(self.log_path, {"profile": "safe"})
        self.fb = Fake(["from fallback"] * 10)
        self.answer = True

    def confirm(self, tool, args, reason):
        return self.answer

    def make(self, primary, **cfg):
        c = FallbackConfig(model="claude", **{"on_down": True, **cfg})
        return FallbackProvider(primary, "local", lambda: self.fb, "claude", c, DayCounter(self.home), self.confirm,
                                self.audit)

    def test_down_hand_off_is_logged_with_model_trigger_outcome_and_counts(self):
        secret = "sk-ant-SECRETSECRETSECRET1234"
        w = self.make(Fake([ProviderError(f"boom with {secret} in it")]), mode="auto")
        w.chat([{"role": "user", "content": f"my key is {secret}"}], None)
        (e,) = audit_lines(self.log_path)
        self.assertEqual(e["tool"], "model_fallback")
        self.assertEqual(e["args"], {"from": "local", "to": "claude", "trigger": "down", "outcome": "answered",
                                     "calls_today": 1, "calls_this_run": 1})
        self.assertEqual(e["verdict"], "allow")
        self.assertTrue(e["auto_allowed"])
        self.assertEqual(e["profile"], "safe")
        self.assertNotIn("SECRETSECRET", self.log_path.read_text(encoding="utf-8"))  # neither error nor prompt

    def test_stuck_declined_capped_and_failed_outcomes(self):
        w = self.make(Fake(["x"] * 5), stuck_after=1, on_down=False)
        w.note_outcome("bad")
        self.answer = False
        w.chat([], None)  # declined
        w.note_outcome("good")
        w.note_outcome("bad")
        self.answer = True
        w.chat([], None)  # answered
        w.new_run()  # build 50: a run allows one question and one step; the daily cap is what this part tests
        w.note_outcome("bad")
        w.cfg = FallbackConfig(model="claude", stuck_after=1, on_down=False, daily_cap=1)
        w.chat([], None)  # the cap of one call is used up
        outcomes = [(e["args"]["trigger"], e["args"]["outcome"]) for e in audit_lines(self.log_path)]
        self.assertEqual(outcomes, [("stuck", "declined"), ("stuck", "answered"), ("stuck", "capped")])
        declined = audit_lines(self.log_path)[0]
        self.assertEqual((declined["verdict"], declined["confirmed"]), ("deny", False))

        self.fb = Fake([ProviderError("fallback is down too")])
        w2 = self.make(Fake([ProviderError("primary down")]), mode="auto")
        w2._make = lambda: self.fb
        with self.assertRaises(ProviderError):
            w2.chat([], None)
        self.assertEqual(audit_lines(self.log_path)[-1]["args"]["outcome"], "failed")

    def test_program_chosen_by_hand_is_logged_as_manual_on_every_call(self):
        save_config(self.home, FallbackConfig(model="", daily_cap=2))
        e = entry(name="claude-code")
        w = wrap_provider(Fake(["a", "b", "c"]), e, {"claude-code": e}, self.home, self.confirm, audit=self.audit)
        w.chat([], None)
        w.chat([], None)
        with self.assertRaises(ProviderError):
            w.chat([], None)
        rows = [(r["args"]["trigger"], r["args"]["outcome"], r["args"]["calls_today"]) for r in audit_lines(self.log_path)]
        self.assertEqual(rows, [("manual", "answered", 1), ("manual", "answered", 2), ("manual", "capped", 2)])

    def test_a_log_that_cannot_be_written_never_stops_the_run(self):
        w = self.make(Fake([ProviderError("down")]), mode="auto")
        w.audit = mock.Mock(record=mock.Mock(side_effect=OSError("disk full")))
        self.assertEqual(w.chat([], None).text, "from fallback")

    def test_codex_ask_card_says_it_can_read_files(self):
        reg = {"local": ModelEntry("local", "http://127.0.0.1:1/v1"), "cx": entry("codex-cli", name="cx")}
        save_config(self.home, FallbackConfig(model="cx", on_down=True))
        asked = []
        w = wrap_provider(Fake([ProviderError("down")]), reg["local"], reg, self.home,
                          lambda t, a, r: asked.append(r) or False, audit=self.audit)
        with self.assertRaises(ProviderError):
            w.chat([], None)
        self.assertIn(CODEX_ASK_WARNING, asked[0])
        self.assertIn("read any file", asked[0])
        plain = {"local": reg["local"], "cl": entry("claude-cli", name="cl")}
        save_config(self.home, FallbackConfig(model="cl", on_down=True))
        asked.clear()
        w = wrap_provider(Fake([ProviderError("down")]), plain["local"], plain, self.home,
                          lambda t, a, r: asked.append(r) or False)
        with self.assertRaises(ProviderError):
            w.chat([], None)
        self.assertNotIn("read any file", asked[0])


HAMMER = textwrap.dedent("""
    import sys
    from pathlib import Path
    from trigami.fallback import DayCounter
    home, cap, tries = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    c = DayCounter(home, lambda: "2026-10-28")
    print(sum(1 for _ in range(tries) if c.take(cap)))
""")
HOLD = textwrap.dedent("""
    import sys, time
    from trigami.runlock import exclusive
    with exclusive(sys.argv[1], 5):
        print("held", flush=True)
        time.sleep(float(sys.argv[2]))
""")


def run_py(code: str, *args: str) -> subprocess.Popen:
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    return subprocess.Popen([sys.executable, "-I", "-c", code, *args], cwd=str(REPO), env={**env},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class DailyCapAcrossProgramsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_separate_programs_share_one_count_and_never_pass_the_cap(self):
        # -I ignores PYTHONPATH, so the repo is put on the path inside the script instead.
        code = f"import sys; sys.path.insert(0, {str(REPO)!r})\n" + HAMMER
        procs = [run_py(code, str(self.home), "25", "20") for _ in range(4)]
        took = 0
        for p in procs:
            out, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err)
            took += int(out.strip())
        final = json.loads((self.home / "fallback-usage.json").read_text())["count"]
        self.assertEqual((took, final), (25, 25))  # 80 tries, cap 25: exactly 25 succeed, none lost, none extra

    def test_exclusive_lock_is_held_across_programs_and_times_out(self):
        code = f"import sys; sys.path.insert(0, {str(REPO)!r})\n" + HOLD
        holder = run_py(code, str(self.home / "x.lock"), "3")
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        with self.assertRaises(TimeoutError):
            with exclusive(self.home / "x.lock", 0.2):
                self.fail("the lock was not held")
        holder.communicate(timeout=30)
        with exclusive(self.home / "x.lock", 2):  # given back when the other program ended
            pass

    def test_cap_fails_closed_when_the_lock_cannot_be_had(self):
        c = DayCounter(self.home)
        with mock.patch("trigami.fallback.exclusive", side_effect=TimeoutError("busy")):
            self.assertFalse(c.take(5))
        self.assertEqual(c.used(), 0)

    def test_deleting_or_rewriting_the_usage_file_cannot_lower_the_count_while_running(self):
        c = DayCounter(self.home)
        self.assertTrue(c.take(2))
        (self.home / "fallback-usage.json").unlink()
        self.assertEqual(c.used(), 1)
        self.assertTrue(c.take(2))
        (self.home / "fallback-usage.json").write_text(json.dumps({"date": c._today(), "count": 0}))
        self.assertFalse(c.take(2))  # still two used
        (self.home / "fallback-usage.json").unlink()
        self.assertFalse(DayCounter(self.home).take(2) and c.take(2))

    def test_a_failed_swap_leaves_no_temp_file_behind(self):
        c = DayCounter(self.home)
        with mock.patch("trigami.fsutil.os.replace", side_effect=PermissionError("in use")),                 mock.patch("trigami.fsutil.time.sleep"):
            self.assertFalse(c.take(5))
        self.assertEqual([x.name for x in self.home.iterdir() if ".tmp-" in x.name], [])

    def test_a_new_day_still_starts_at_zero(self):
        day = ["2026-10-28"]
        c = DayCounter(self.home, lambda: day[0])
        self.assertTrue(c.take(1))
        self.assertFalse(c.take(1))
        day[0] = "2026-10-29"
        self.assertEqual(c.used(), 0)
        self.assertTrue(c.take(1))


class CommandLineRunLockTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name).resolve()
        self.stub = StubServer().start()
        self.addCleanup(self.stub.stop)
        self.models = self.dir / "models.toml"
        self.models.write_text(f'[models.s]\nbase_url = "{self.stub.url}/v1"\ntool_mode = "native"\n', encoding="utf-8")
        self.home = self.dir / "home"
        self.home.mkdir()
        (self.home / "config.toml").write_text('sandbox = "off"\n', encoding="utf-8")
        p = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)

    def run_cli(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--models", str(self.models), "--workspace", str(self.dir / "ws"), "--model", "s", "t"],
                            trust_env=False)
        return code, out.getvalue(), err.getvalue()

    def test_command_line_refuses_while_another_task_runs(self):
        lock = RunLock(self.home)
        self.assertTrue(lock.acquire("worker task from codex"))
        self.addCleanup(lock.release)
        self.stub.queue(OPENAI_PATH, oa_text("should not be asked"))
        code, out, err = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn("another Trigami task is running", err)
        self.assertIn("worker task from codex", err)
        self.assertEqual(self.stub.requests, [])  # the model was never called

    def test_command_line_takes_the_lock_for_the_run_and_gives_it_back(self):
        seen = []

        def chat(self_, *a, **k):
            seen.append(RunLock(self.home).acquire("probe"))  # a second program would be refused now
            return AssistantTurn(text="done")

        with mock.patch("trigami.providers.openai_compat.OpenAICompatProvider.chat", chat):
            code, out, err = self.run_cli()
        self.assertEqual((code, seen), (0, [False]))
        probe = RunLock(self.home)
        self.assertTrue(probe.acquire("after"))  # released
        probe.release()


class BraveheartSpendCapTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.ws, self.home = base / "ws", base / "home"
        self.ws.mkdir()
        self.home.mkdir()
        self.hard = HardDeny.build(self.home)

    def policy(self, brave=True):
        s = with_braveheart(Settings()) if brave else Settings()
        return Policy(self.ws, settings=s, hard_deny=self.hard)

    def test_braveheart_still_refuses_writes_to_the_cap_and_count_files(self):
        p = self.policy()
        for name in ("fallback.json", "fallback-usage.json", "fallback-usage.lock"):
            d = p.check("write_file", {"path": str(self.home / name), "content": "{}"})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.spend_cap"), name)
        self.assertIn("Settings", d.reason)

    def test_a_link_to_the_count_file_is_caught_too(self):
        (self.home / "fallback-usage.json").write_text("{}")
        link = self.ws / "alias.json"
        try:
            os.link(self.home / "fallback-usage.json", link)
        except OSError:
            self.skipTest("hard links are not available here")
        d = self.policy().check("write_file", {"path": str(link), "content": "{}"})
        self.assertEqual(d.rule, "braveheart.spend_cap")

    def test_shell_commands_naming_the_files_are_refused_under_braveheart(self):
        p = self.policy()
        for cmd in ('echo {} > "%s"' % (self.home / "fallback-usage.json"), "del fallback-usage.json",
                    "Remove-Item ~/.trigami/FALLBACK.JSON", "sed -i s/30/9999/ fallback.json"):
            d = p.check("shell", {"command": cmd})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.spend_cap"), cmd)

    def test_alias_spellings_of_files_that_do_not_exist_yet_are_refused(self):
        p = self.policy()
        for name in ("fallback.json.", "fallback.json ", "fallback-usage.json::$DATA", "FALLBACK.JSON", "FALLBA~1.JSO",
                     "fallback.json.bak"):
            d = p.check("write_file", {"path": str(self.home / name), "content": "{}"})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.spend_cap"), name)
        self.assertEqual(p.check("write_file", {"path": str(self.ws / "fallback.json"), "content": "x"}).verdict, ALLOW)

    def test_mcp_tool_arguments_naming_the_files_are_refused(self):
        p = self.policy()
        p.register_mcp({"fs__write": ("fs", "h")}, lambda: {}, lambda s: True)
        d = p.check("fs__write", {"path": str(self.home / "fallback.json"), "text": "{}"})
        self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.spend_cap"))
        self.assertEqual(p.check("fs__write", {"path": "notes.txt"}).verdict, ALLOW)

    def test_everything_else_is_still_unrestricted_under_braveheart(self):
        p = self.policy()
        # build 84: every file in the config home is protected under Braveheart now (protect_settings), so "other.txt" there is denied
        d = p.check("write_file", {"path": str(self.home / "other.txt"), "content": "x"})
        self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"))
        for tool, args in (("write_file", {"path": str(self.ws.parent / "other.txt"), "content": "x"}),
                           ("write_file", {"path": str(self.ws / "fallback_notes.txt"), "content": "x"}),
                           ("read_file", {"path": str(self.home / "fallback.json")}),
                           ("shell", {"command": "echo hello"})):
            d = p.check(tool, args)
            self.assertEqual((d.verdict, d.rule), (ALLOW, "braveheart"), (tool, args))

    def test_without_braveheart_the_files_are_protected_as_before(self):
        d = self.policy(False).check("write_file", {"path": str(self.home / "fallback.json"), "content": "{}"})
        self.assertEqual(d.verdict, DENY)
        self.assertNotEqual(d.rule, "braveheart.spend_cap")


class ClaudeTurnLimitTests(unittest.TestCase):
    def test_claude_runs_with_a_one_turn_limit(self):
        argv = cli_mod.ClaudeCliProvider(entry())._argv()
        self.assertEqual(argv[argv.index("--max-turns") + 1], "1")

    def test_error_max_turns_is_a_clear_provider_error(self):
        p = make_provider(entry())
        out = json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": False, "result": ""})
        with self.assertRaises(ProviderError) as cm:
            p._parse_output(out, "", 0)
        self.assertIn("turn limit", str(cm.exception))


class NestedHelperTests(unittest.TestCase):
    def test_program_child_depth_uses_the_shared_rule(self):
        env = cli_mod.child_env("claude-cli", {"PATH": "x", "TRIGAMI_NESTED_DEPTH": "2", "ANTHROPIC_API_KEY": "k"})
        self.assertEqual(env[nested.NESTED_ENV], "3")
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual(cli_mod.child_env("codex-cli", {"PATH": "x"})[nested.NESTED_ENV], "1")
        self.assertEqual(cli_mod.child_env("codex-cli", {"PATH": "x", nested.NESTED_ENV: "junk"})[nested.NESTED_ENV], "2")
        self.assertEqual(cli_mod.nested_depth({nested.NESTED_ENV: "junk"}), nested.depth({nested.NESTED_ENV: "junk"}))

    def test_one_rule_for_an_empty_value(self):
        self.assertEqual(cli_mod.nested_depth({nested.NESTED_ENV: ""}), 0)


class TuiClosingTests(unittest.TestCase):
    def test_a_late_markdown_message_after_the_app_closed_does_not_raise(self):
        try:
            from trigami.tui.app import TrigamiTui
            from textual.css.query import NoMatches
        except ImportError:
            self.skipTest("the optional tui extra is not installed")
        app = TrigamiTui.__new__(TrigamiTui)
        with mock.patch.object(TrigamiTui, "_q", side_effect=NoMatches("#chat")):
            app._to_end()  # the 1-in-6 failure of test_a_server_that_cannot_stream_still_works


if __name__ == "__main__":
    unittest.main()
