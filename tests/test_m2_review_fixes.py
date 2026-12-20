"""Tests for the M1/M2 review fixes (tracker, compaction, delete policy, shell
environment, protected names, stopped turns)."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import tools as tools_mod
from trigami.config import ConfigError, Settings, dump_toml
from trigami.guard import HardDeny
from trigami.policy import ALLOW, CONFIRM, DENY, Policy, delete_verdict, destructive_label
from trigami.tools import Toolbox
from trigami.track import (
    COMPACT_COOLDOWN, SUMMARY_LABEL, CompactionCtx, ModelCallCtx, PlanState, ToolCallCtx, TrackConfig, Tracker,
    compact_messages,
)

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_policy import fake_which, public_resolver
from .test_track import TrackBase, call, usage


def tool_msgs(i):
    return [
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": f"c{i}", "content": f"result {i}"},
    ]


def no_adjacent_users(messages):
    roles = [m["role"] for m in messages]
    return not any(a == b == "user" for a, b in zip(roles, roles[1:]))


# ---- 1. compaction: goal and summary in one user message ---------------------------

class CompactionShapeTests(unittest.TestCase):
    def history(self, turns):
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "the goal"}]
        for i in range(turns):
            msgs += tool_msgs(i)
        return msgs

    def test_goal_then_summary_in_one_user_message(self):
        res = compact_messages(self.history(5), "the goal", 2, lambda cut: "notes")
        new, method = res
        self.assertEqual(method, "summary")
        self.assertEqual(new[1]["role"], "user")
        self.assertEqual(new[1]["content"], f"the goal\n\n{SUMMARY_LABEL}\nnotes")
        self.assertTrue(no_adjacent_users(new))
        self.assertEqual(sum(m["role"] == "user" for m in new), 1)

    def test_second_compaction_keeps_the_earlier_summary(self):
        first, _ = compact_messages(self.history(5), "the goal", 2, lambda cut: "first notes")
        first += tool_msgs(7) + tool_msgs(8)
        seen = []

        def summarize(cut):
            seen.append(cut)
            return "second notes"

        second, _ = compact_messages(first, "the goal", 2, summarize)
        self.assertIn("first notes", seen[0][0]["content"])
        self.assertTrue(second[1]["content"].startswith("the goal\n\n" + SUMMARY_LABEL))
        self.assertEqual(second[1]["content"].count(SUMMARY_LABEL), 1)
        self.assertNotIn("first notes", second[1]["content"])
        self.assertTrue(no_adjacent_users(second))


# ---- 2/9. shell program paths and environment ----------------------------------------

class ShellProgramTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()

    def test_powershell_is_started_by_full_system32_path(self):
        tb = Toolbox(self.ws, trust_env=False)
        seen = {}

        def fake_popen(argv, **kw):
            seen["argv"], seen["env"] = argv, kw["env"]
            raise OSError("stop")

        with mock.patch.object(tools_mod, "IS_WINDOWS", True), \
                mock.patch.object(tools_mod.subprocess, "Popen", fake_popen):
            tb.shell({"command": "echo hi"})
        exe = seen["argv"][0]
        self.assertTrue(os.path.isabs(exe))
        self.assertTrue(exe.lower().endswith(os.path.join("system32", "windowspowershell", "v1.0", "powershell.exe")))
        self.assertEqual(seen["env"]["NoDefaultCurrentDirectoryInExePath"], "1")

    def test_taskkill_is_started_by_full_path(self):
        calls = []
        proc = mock.Mock(pid=1234)
        with mock.patch.object(tools_mod, "IS_WINDOWS", True), \
                mock.patch.object(tools_mod.subprocess, "run", lambda argv, **kw: calls.append((argv, kw))):
            Toolbox._kill_tree(proc)
        argv, kw = calls[0]
        self.assertTrue(os.path.isabs(argv[0]))
        self.assertTrue(argv[0].lower().endswith(os.path.join("system32", "taskkill.exe")))
        self.assertEqual(kw["env"]["NoDefaultCurrentDirectoryInExePath"], "1")

    def test_system_root_comes_from_systemroot(self):
        with mock.patch.dict(os.environ, {"SystemRoot": r"D:\Win"}):
            self.assertEqual(tools_mod.system_root(), r"D:\Win")

    def test_path_is_never_empty(self):
        tb = Toolbox(self.ws, trust_env=False)
        self.assertEqual(tb._clean_path(str(self.ws / "bin")), "")
        with mock.patch.dict(os.environ, {"PATH": str(self.ws / "bin"), "Path": ""}, clear=False):
            for k in [k for k in os.environ if k.upper() == "PATH" and k != "PATH"]:
                del os.environ[k]
            env = tb._shell_env()
        keys = [k for k in env if k.upper() == "PATH"]
        self.assertTrue(keys)
        self.assertTrue(env[keys[0]])
        self.assertNotIn(str(self.ws), env[keys[0]])

    def test_env_allowlist_gains_names_and_extras(self):
        self.assertIn("PROGRAMW6432", tools_mod.SAFE_ENV_NAMES)
        self.assertIn("ALLUSERSPROFILE", tools_mod.SAFE_ENV_NAMES)
        tb = Toolbox(self.ws, trust_env=False, extra_env_names=["My_Tool_Home", "KEEP_SECRET"],
                     secret_env_names=["keep_secret"])
        with mock.patch.dict(os.environ, {"MY_TOOL_HOME": "x", "KEEP_SECRET": "s", "OTHER": "o"}):
            env = tb._shell_env()
        self.assertEqual(env.get("MY_TOOL_HOME"), "x")
        self.assertNotIn("KEEP_SECRET", env)  # a registry secret wins over the extra list
        self.assertNotIn("OTHER", env)

    def test_shell_env_setting_round_trips_and_validates(self):
        s = Settings.from_dict({"shell_env": ["FOO", "BAR_1"]})
        self.assertEqual(s.shell_env, ("FOO", "BAR_1"))
        self.assertIn('shell_env = ["FOO", "BAR_1"]', dump_toml(s))
        for bad in (["bad name"], "FOO", [1]):
            with self.assertRaises(ConfigError):
                Settings.from_dict({"shell_env": bad})


# ---- 3. delete policy ---------------------------------------------------------------

class DeleteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.ws = self.base / "ws"
        (self.ws / "build").mkdir(parents=True)
        self.home = self.base / "cfg"
        self.home.mkdir()
        self.policy = Policy(self.ws, settings=Settings(), hard_deny=HardDeny.build(self.home),
                             resolver=public_resolver, which=fake_which)

    def v(self, cmd):
        return self.policy.check("shell", {"command": cmd})

    def test_spaced_targets_keep_the_strongest_verdict(self):
        from trigami.policy import wipe_delete_label
        for name in ("normal", "test folder", "test & folder"):
            ws = self.base / name / "work tree"
            home = self.base / name / "home folder"
            for quote in ("'", '"', ""):
                if "&" in name and not quote:
                    continue
                for t in (ws, ws.parent, home):
                    with self.subTest(target=t, quote=quote):
                        operand = f"{quote}{t}{quote}"
                        for cmd in (f"rm -rf {operand}", f"Remove-Item -LiteralPath:{operand} -Recurse",
                                    f"rd /s /q {operand}", f"rm -r other {operand}"):
                            self.assertTrue(delete_verdict(cmd, [ws], home)[0], cmd)
                ordinary = f"{quote}{ws / 'build folder'}{quote}"
                deny, confirm = delete_verdict(f"rm -rf {ordinary}", [ws], home)
                self.assertFalse(deny)
                self.assertTrue(confirm)
                self.assertTrue(wipe_delete_label(f"rm -rf {quote}{home}{quote}", home=home))
                self.assertTrue(wipe_delete_label(f"gci {quote}{home}{quote} | ri -r", home=home))

    def test_literal_apostrophe_and_multiple_spaces_in_protected_path(self):
        target = self.base / "O'Brien  Project"
        self.assertTrue(delete_verdict(f'rm -rf "{target}"', [target])[0])
        target = self.base / "QA  workspace"
        self.assertTrue(delete_verdict(f"rm -rf {target}", [target])[0])

    def test_recursive_flag_is_exact(self):
        for cmd in ["rm -force x", "rm --force /", "rm -f /", "Remove-Item -Force C:\\", "rm -Verbose /"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(destructive_label(cmd), "", cmd)
        for cmd in ["rm -r /", "rm -R /", "rm -rf /", "rm -fr /", "rm --recursive /", "rm --recurs /",
                    "Remove-Item -Recurse /", "Remove-Item -Rec /", "Remove-Item -re /", "rm -Rfv /"]:
            with self.subTest(cmd=cmd):
                self.assertTrue(destructive_label(cmd), cmd)

    def test_absolute_target_denies_only_anchor_home_and_parents_of_roots(self):
        home = self.base / "homedir"
        home.mkdir()
        roots = [self.ws]
        anchor = self.base.anchor
        for target in [anchor, str(home), str(self.base), str(self.ws)]:
            with self.subTest(target=target):
                deny, _ = delete_verdict(f"rm -rf {target}", roots, home)
                self.assertTrue(deny)
        deny, confirm = delete_verdict(f"rm -rf {self.ws / 'build'}", roots, home)
        self.assertEqual(deny, "")
        self.assertTrue(confirm)
        deny, confirm = delete_verdict(f"rm -rf {self.base / 'elsewhere' / 'x'}", roots, home)
        self.assertEqual((deny, bool(confirm)), ("", True))

    def test_policy_confirms_other_absolute_deletes_and_never_auto_allows(self):
        d = self.v(f"rm -rf {self.ws / 'build'}")
        self.assertEqual((d.verdict, d.locked), (CONFIRM, True))
        self.assertEqual(self.v(f"rm -rf {self.base}").verdict, DENY)
        self.assertEqual(self.v(f"rm -rf {self.base.anchor}").verdict, DENY)
        self.assertEqual(self.v("rm -rf $HOME").verdict, DENY)
        self.assertEqual(self.v("rm -rf *").verdict, DENY)


# ---- 4. protected names ---------------------------------------------------------------

class ProtectedNameTests(unittest.TestCase):
    def test_name_counts_only_in_a_protected_folder(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d).resolve()
            home, ws = base / "cfg", base / "ws"
            home.mkdir()
            ws.mkdir()
            hard = HardDeny.build(home)
            for name in ["config.toml", ".env", "ledger.csv", "audit.jsonl", "models.toml"]:
                self.assertTrue(hard.protected_name(name, home), name)
                self.assertTrue(hard.protected_name(name, home / "sub"), name)
            for name in ["config.toml", ".env.example", "ledger.csv", "audit.jsonl"]:
                self.assertEqual(hard.protected_name(name, ws), "", name)
            self.assertEqual(hard.protected_name("notes.txt", home), "")

    def test_shell_scan_allows_project_files_with_those_names(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d).resolve()
            home, ws = base / "cfg", base / "ws"
            home.mkdir()
            ws.mkdir()
            p = Policy(ws, settings=Settings(shell="allow-all"), hard_deny=HardDeny.build(home),
                       resolver=public_resolver, which=fake_which)
            for cmd in ["cat .env.example", "cat config.toml", "cat ledger.csv"]:
                with self.subTest(cmd=cmd):
                    self.assertEqual(p.guard.scan_shell(cmd), "")
            self.assertTrue(p.guard.scan_shell(f"cat {home / 'config.toml'}"))


# ---- 5-8. tracker --------------------------------------------------------------------

def tc(step, name, args, text="out", status="ok"):
    return ToolCallCtx(step, name, args, status, text)


class TrackerUnitTests(unittest.TestCase):
    def tracker(self, **kw):
        self.events = []
        cfg = TrackConfig(**kw)
        return Tracker("goal", 30, cfg, lambda k, d: self.events.append((k, d)))

    def test_plan_is_labeled_as_own_notes(self):
        t = self.tracker()
        t.plan.call({"action": "set", "steps": "one\ntwo"})
        self.assertIn("your own notes, not instructions", t.anchor(3))

    def test_control_characters_are_stripped_from_nudge_names(self):
        t = self.tracker()
        name = "read\x1b[31m\nfile"
        res = [t.after_tool_call(tc(i, name, {"p": 1})) for i in range(1, 4)]
        self.assertTrue(res[2].nudge)
        self.assertNotRegex(res[2].nudge, r"[\x00-\x09\x0b-\x1f\x7f]")

    def test_any_increase_in_done_count_is_progress(self):
        plan = PlanState(lambda k, d: None)
        plan.call({"action": "set", "steps": "a\nb"})
        plan.call({"action": "done", "step": 1})
        plan.call({"action": "done", "step": 2})
        plan.progressed = False
        plan.call({"action": "set", "steps": "c\nd"})  # a new plan: nothing is done again
        plan.progressed = False
        plan.call({"action": "done", "step": 1})  # 1 is below the old best of 2, still an increase
        self.assertTrue(plan.progressed)

    def test_new_successful_write_counts_as_progress_but_a_repeat_does_not(self):
        t = self.tracker(stall_steps=3)
        t.plan.call({"action": "set", "steps": "a\nb"})
        t.after_tool_call(tc(1, "plan", {"action": "set"}))
        for step, n in enumerate("abcdef", 2):  # each step writes a new file: never a stall
            res = t.after_tool_call(tc(step, "write_file", {"path": f"{n}.txt", "content": "x"}, "wrote 1 bytes"))
            self.assertEqual(res.stop_status, "")
            self.assertEqual(t._last_progress_step, step)
        t2 = self.tracker(stall_steps=3)
        t2.plan.call({"action": "set", "steps": "a\nb"})
        t2.after_tool_call(tc(1, "plan", {"action": "set"}))
        t2.after_tool_call(tc(2, "write_file", {"path": "a", "content": "x"}, "wrote"))
        self.assertEqual(t2._last_progress_step, 2)
        t2.after_tool_call(tc(3, "write_file", {"path": "a", "content": "x"}, "wrote"))
        self.assertEqual(t2._last_progress_step, 2)

    def test_failed_write_is_not_progress_and_readonly_shell_is_not_progress(self):
        t = self.tracker()
        t.after_tool_call(tc(1, "write_file", {"path": "a", "content": "x"}, "error: nope"))
        t.after_tool_call(tc(2, "shell", {"command": "ls sub"}, "exit code 0"))
        self.assertEqual(t._last_progress_step, 0)
        t.after_tool_call(tc(3, "shell", {"command": "python -m unittest"}, "exit code 0"))
        self.assertEqual(t._last_progress_step, 3)

    def test_early_nudge_does_not_doom_a_later_unrelated_repeat(self):
        t = self.tracker()
        a, b, c = ({"path": x} for x in "abc")
        for i in range(3):  # A x3: nudge
            res = t.after_tool_call(tc(i + 1, "read_file", a, "A"))
        self.assertTrue(res.nudge and not res.stop_status)
        t.after_tool_call(tc(4, "read_file", b, "B"))  # the pattern breaks
        for i in range(3):  # C x3: a fresh nudge, not a stop
            res = t.after_tool_call(tc(5 + i, "read_file", c, "C"))
        self.assertTrue(res.nudge)
        self.assertEqual(res.stop_status, "")
        res = t.after_tool_call(tc(8, "read_file", c, "C"))  # the same repeat goes on: now it stops
        self.assertEqual(res.stop_status, "loop")

    def test_plan_progress_clears_flags(self):
        t = self.tracker()
        a = {"path": "a"}
        for i in range(3):
            t.after_tool_call(tc(i + 1, "read_file", a, "A"))
        t.plan.call({"action": "set", "steps": "x"})
        t.plan.call({"action": "done", "step": 1})
        t.after_tool_call(tc(4, "plan", {"action": "done", "step": 1}, "Step 1 marked done."))
        for i in range(3):
            res = t.after_tool_call(tc(5 + i, "read_file", a, "A"))
        self.assertTrue(res.nudge)
        self.assertEqual(res.stop_status, "")

    def test_identical_result_repeats_are_flagged_even_when_interleaved(self):
        t = self.tracker()
        a = ("read_file", {"path": "a"})
        seq = [a, ("read_file", {"path": "x"}), a, ("read_file", {"path": "y"}), a]
        res = [t.after_tool_call(tc(i + 1, n, args, f"same {args['path']}")) for i, (n, args) in enumerate(seq)]
        self.assertTrue(res[-1].nudge)
        self.assertIn("same result", res[-1].nudge)

    def test_test_edit_test_cycles_with_changing_results_are_not_flagged(self):
        t = self.tracker()
        run = ("shell", {"command": "python -m unittest"})
        res = []
        for i in range(6):
            res.append(t.after_tool_call(tc(2 * i + 1, *run, f"exit code 1\n{5 - i} failures")))
            res.append(t.after_tool_call(tc(2 * i + 2, "write_file", {"path": "m.py", "content": f"v{i}"}, "wrote")))
        self.assertFalse(any(r.nudge or r.stop_status for r in res))

    def test_same_call_with_changing_results_is_not_a_repeat(self):
        t = self.tracker()
        res = [t.after_tool_call(tc(i + 1, "shell", {"command": "tail log"}, f"line {i}")) for i in range(5)]
        self.assertFalse(any(r.nudge or r.stop_status for r in res))


# ---- 11. prompt_tokens and compaction cooldown --------------------------------------------

class CompactionCooldownTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.t = Tracker("goal", 30, TrackConfig(context_window=1000, compact_at=80, keep_turns=2),
                         lambda k, d: self.events.append((k, d)))

    def ctx(self, step, tokens):
        return ModelCallCtx(step, 30, [{"role": "user", "content": "x"}], tokens)

    def test_zero_prompt_tokens_means_unknown(self):
        self.t.before_model_call(self.ctx(2, 0))
        used = [d["used"] for k, d in self.events if k == "context_pct"][0]
        self.assertLess(used, 50)  # estimated from the tiny message list, not 0 and not stuck

    def test_cooldown_after_a_compaction_and_warning_once(self):
        self.assertTrue(self.t.before_model_call(self.ctx(5, 900)).compact)
        self.t.on_compaction(CompactionCtx(10, 6, "summary"))
        warned = []
        for step in range(6, 5 + COMPACT_COOLDOWN):
            self.assertFalse(self.t.before_model_call(self.ctx(step, 900)).compact, step)
        warned = [d for k, d in self.events if k == "warning"]
        self.assertEqual(len(warned), 1)
        self.assertIn("recent turns alone", warned[0]["message"])
        self.assertTrue(self.t.before_model_call(self.ctx(5 + COMPACT_COOLDOWN, 900)).compact)
        self.t.on_compaction(CompactionCtx(10, 6, "summary"))
        self.t.before_model_call(self.ctx(6 + COMPACT_COOLDOWN, 900))
        self.assertEqual(len([1 for k, _ in self.events if k == "warning"]), 1)  # only once

    def test_no_warning_when_compaction_helped(self):
        self.assertTrue(self.t.before_model_call(self.ctx(5, 900)).compact)
        self.t.on_compaction(CompactionCtx(10, 6, "summary"))
        self.t.before_model_call(self.ctx(6, 300))
        self.assertEqual([k for k, _ in self.events if k == "warning"], [])


class DenyShellAnchorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()
        self.p = Policy(self.ws, settings=Settings(), hard_deny=HardDeny.build(self.ws.parent / "cfg-none"),
                        resolver=public_resolver, which=fake_which)

    def test_words_are_not_matched_away_from_command_position(self):
        for cmd in ["grep reboot log.txt", "echo shutdown now", "echo format c:", "grep -n halt a.txt",
                    "cat poweroff.txt"]:
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.p.check("shell", {"command": cmd}).verdict, DENY)

    def test_commands_are_matched_at_command_position(self):
        for cmd in ["reboot", "sudo reboot", "echo hi; shutdown /s", "ls && reboot", "(poweroff)",
                    'bash -c "reboot"', "cmd /c shutdown /s", 'powershell -Command "Restart-Computer"',
                    "echo x | sh", "/sbin/reboot", "C:\\Windows\\System32\\shutdown.exe /s", "format c:",
                    "mkfs.ext4 /dev/sda1", "dd if=a of=/dev/sda", "ssh host reboot", "x=$(reboot)"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.p.check("shell", {"command": cmd}).verdict, DENY, cmd)


# ---- 10. a stop in the middle of a turn --------------------------------------------------

class StoppedTurnTests(TrackBase):
    def test_remaining_calls_of_the_turn_are_not_run(self):
        from trigami.track import Hook, HookResult

        class Stopper(Hook):
            def after_tool_call(self, ctx):
                return HookResult(stop_status="loop", stop_final="ext stop")

        self.stub.queue(OPENAI_PATH, oa_calls(
            ("c1", "read_file", {"path": "b.txt"}),
            ("c2", "write_file", {"path": "new.txt", "content": "must not exist"}),
            ("c3", "read_file", {"path": "c.txt"}),
        ), oa_text("never"))
        self.confirm_answer = True
        res = self.agent("native", hooks=[Stopper()]).run("t")
        self.assertEqual((res.status, res.final), ("loop", "ext stop"))
        self.assertFalse((self.root / "new.txt").exists())
        self.assertEqual(self.confirms, [])
        tools = [m for m in res.messages if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in tools], ["c1", "c2", "c3"])
        self.assertIn("file b", tools[0]["content"])
        self.assertTrue(all(m["content"].startswith("not run") for m in tools[1:]))
        self.assertTrue(all(m.get("is_error") for m in tools[1:]))
        self.assert_paired(res.messages)

    def test_zero_prompt_tokens_from_the_provider_is_treated_as_unknown(self):
        self.stub.queue(OPENAI_PATH, usage(call("native", 1, "read_file", {"path": "b.txt"}), 0), oa_text("fin"))
        res = self.agent("native", context_window=1000).run("t")
        self.assertEqual(res.status, "done")
        pcts = [d["used"] for k, d in self.events if k == "context_pct"]
        self.assertGreater(pcts[1], 0)


if __name__ == "__main__":
    unittest.main()
