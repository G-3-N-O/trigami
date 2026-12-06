"""Build 80: the model's scratch folder is `<workspace>\\.scratch` (no ".trigami" in the name), so the shell guard, which
judges by command text, can no longer mistake it for the protected config home `~\\.trigami`.

Covers: the system prompt names the new folder and never the old one; Braveheart (real Policy and guard) does not deny the
three quant-style commands that used to trip it; the tidy moves leftovers into `.scratch/<id>` and writes its .gitignore;
the finish card counts files in both folders; write_file into `.scratch` needs no hidden-path card. Temp folders only."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.agent import Agent
from trigami.audit import AuditLog
from trigami.config import Settings, with_braveheart
from trigami.executor import Executor
from trigami.guard import HardDeny
from trigami.policy import ALLOW, DENY, Policy
from trigami.registry import ModelEntry
from trigami.runcard import _split_scratch
from trigami.session import make_agent, open_session, tune_session
from trigami.tidy import Tidy, scratch_dir_for, scratch_help
from trigami.tools import Toolbox

from .gate_helpers import ScriptProvider, call, say
from .test_policy import fake_which, public_resolver

OLD_FORMS = (".trigami/scratch", ".trigami\\scratch")

QUANT_COMMANDS = (
    r"cd .scratch\minisql; python x.py",
    "cd .scratch/minisql; New-Item -ItemType Directory -Force -Path minisql, tests | Out-Null; "
    "Get-ChildItem -Recurse | Select-Object -ExpandProperty Name",
    """cd .scratch/minisql; python -c "import sqlite3; c = sqlite3.connect('t.db'); print(c.execute('select 1').fetchone())\"""",
)


class Layout(unittest.TestCase):
    """`<tmp>/quant/.trigami` is the config home, `<tmp>/quant/Trigami/workspace` the workspace (the test agent's real layout)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.user = Path(tmp.name).resolve() / "quant"
        self.home = self.user / ".trigami"
        self.ws = self.user / "Trigami" / "workspace"
        self.home.mkdir(parents=True)
        (self.ws / ".scratch" / "minisql").mkdir(parents=True)
        self.hard = HardDeny.build(self.home)

    def policy(self, settings=None):
        return Policy(self.ws, settings=settings or with_braveheart(Settings()), hard_deny=self.hard,
                      resolver=public_resolver, which=fake_which)


class PromptTests(unittest.TestCase):
    def build_system(self, mode: str):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / "ws").mkdir()
        entry = ModelEntry(name="m", base_url="http://127.0.0.1:9/v1", context_window=8192, tool_mode=mode)
        s = open_session(entry=entry, registry={"m": entry}, reg_path=root / "models.toml", workspace=root / "ws",
                         home=root / "home", settings=Settings(), confirm=lambda t, a, r: False, fallback=False)
        self.addCleanup(s.close)
        agent = make_agent(s, tune_session(s, trust_env=False), max_steps=10, compact_at=80)
        system, _tools = agent._mode_setup()
        return root / "ws", str(system)

    def test_the_prompt_names_the_new_folder_and_never_the_old_one(self):
        for mode in ("text", "native"):
            with self.subTest(mode=mode):
                ws, system = self.build_system(mode)
                self.assertIn(str(ws / ".scratch"), system)
                for old in OLD_FORMS:
                    self.assertNotIn(old, system)
                self.assertNotIn(".trigami/scratch", system.replace("\\", "/"))

    def test_the_sentence_pair(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ws = Path(tmp.name).resolve() / "ws"
        ws.mkdir()
        text = scratch_help(ws, Path(tmp.name) / "home")
        self.assertIn(str(ws / ".scratch"), text)
        self.assertIn("run them by full path", text)
        self.assertIn("Build projects elsewhere, never under .scratch or .trigami", text)

    def test_the_folder_is_not_advertised_when_it_would_sit_in_the_config_home(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        home = base / "home"
        ws = base / "ws"
        home.mkdir()
        ws.mkdir()
        self.assertEqual(scratch_dir_for(ws, home), str(ws / ".scratch"))
        self.assertEqual(scratch_dir_for(ws, ws / ".scratch"), "")  # the config home IS the scratch folder
        self.assertEqual(scratch_dir_for(ws, ws / ".scratch" / "inner"), "")  # inside it
        self.assertEqual(scratch_dir_for(ws, base), "")  # the scratch folder is below the config home


class BraveheartRealAgentTests(Layout):
    def run_agent(self, commands):
        audit_path = self.user / "audit.jsonl"
        pol = self.policy()
        asked = []
        executor = Executor(pol, Toolbox(self.ws, trust_env=False, guard=pol.guard),
                            lambda name, args, reason: asked.append(reason) or False, audit=AuditLog(audit_path))
        provider = ScriptProvider(*[call("shell", command=c) for c in commands], say("done"), say("done"))
        events = []
        agent = Agent(provider, executor, tool_mode="native", on_event=lambda k, d: events.append((k, d)))
        # The shell itself is stubbed (no program runs); the real Policy.check and guard judge every call.
        with mock.patch.object(Toolbox, "shell", lambda self, args, **kw: "exit code 0"):
            agent.run("check the sqlite thing")
        rows = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [r for r in rows if r["tool"] == "shell"], asked

    def test_scratch_commands_are_not_denied(self):
        rows, asked = self.run_agent(QUANT_COMMANDS)
        self.assertEqual(len(rows), len(QUANT_COMMANDS))
        for row in rows:
            self.assertNotEqual(row["verdict"], DENY, row)
            self.assertNotIn("config home", row["reason"], row)
        self.assertEqual(asked, [])

    def test_policy_check_directly(self):
        pol = self.policy()
        for cmd in QUANT_COMMANDS:
            with self.subTest(cmd=cmd):
                d = pol.check("shell", {"command": cmd})
                self.assertNotEqual(d.verdict, DENY, d)
                self.assertNotEqual(d.rule, "braveheart.config_file")

    def test_the_real_home_is_still_protected(self):
        pol = self.policy()
        for cmd in (r"cd ..; python .trigami\x.py", "python x.py > ~/.trigami/config.toml"):
            with self.subTest(cmd=cmd):
                d = pol.check("shell", {"command": cmd})
                self.assertEqual(d.verdict, DENY, d)
                self.assertEqual(d.rule, "braveheart.config_file")


class TidyAndCardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_leftovers_move_to_scratch_and_a_gitignore_is_written(self):
        (self.root / "main.py").write_text("x", encoding="utf-8")
        tidy = Tidy(self.root, run_id="run-1")
        tidy.start()
        (self.root / "patch_ui.py").write_text("p", encoding="utf-8")
        (self.root / "app.py").write_text("print(1)", encoding="utf-8")
        out = tidy.finish("")
        self.assertEqual(out["moved"], ["patch_ui.py"])
        self.assertEqual(out["dest"], ".scratch/run-1")
        self.assertIn("to .scratch/run-1/", out["line"])
        self.assertTrue((self.root / ".scratch" / "run-1" / "patch_ui.py").exists())
        self.assertFalse((self.root / ".trigami").exists())
        self.assertEqual((self.root / ".scratch" / ".gitignore").read_text(encoding="utf-8"), "*\n")

    def test_an_existing_gitignore_is_never_overwritten(self):
        (self.root / ".scratch").mkdir()
        (self.root / ".scratch" / ".gitignore").write_text("keep\n", encoding="utf-8")
        tidy = Tidy(self.root, run_id="r")
        tidy.start()
        (self.root / "debug_x.py").write_text("p", encoding="utf-8")
        self.assertEqual(tidy.finish("")["moved"], ["debug_x.py"])
        self.assertEqual((self.root / ".scratch" / ".gitignore").read_text(encoding="utf-8"), "keep\n")

    def test_the_scratch_folder_is_not_walked_or_tidied_again(self):
        (self.root / ".scratch" / "old").mkdir(parents=True)
        (self.root / ".scratch" / "old" / "patch_a.py").write_text("p", encoding="utf-8")
        tidy = Tidy(self.root, run_id="r2")
        tidy.start()
        (self.root / ".scratch" / "old" / "patch_b.py").write_text("p", encoding="utf-8")
        self.assertEqual(tidy.finish("")["moved"], [])
        self.assertTrue((self.root / ".scratch" / "old" / "patch_b.py").exists())

    def test_the_finish_card_counts_both_folders(self):
        real, loose, new, old = _split_scratch(
            [".scratch/a.py", ".scratch/run/b.py", ".trigami/scratch/c.py", "app.py", "patch_x.py"], [])
        self.assertEqual((real, loose, new, old), (["app.py"], ["patch_x.py"], 2, 1))

        from trigami.runcard import build_card
        card = build_card("done", 3, 5.0, None, {"written": [".scratch/a.py", ".scratch/run/b.py", ".trigami/scratch/c.py", "app.py"],
                                                 "tests": "passed"})
        text = json.dumps(card)
        self.assertIn("2 scratch files in .scratch (safe to delete)", text)
        self.assertIn("1 scratch file in .trigami/scratch (safe to delete)", text)
        only_new = json.dumps(build_card("done", 3, 5.0, None, {"written": [".scratch/a.py"], "tests": "passed"}))
        self.assertIn("1 scratch file in .scratch (safe to delete)", only_new)
        self.assertNotIn(".trigami/scratch", only_new)


class WritePolicyTests(Layout):
    def test_write_file_into_scratch_needs_no_card(self):
        pol = self.policy(Settings())
        self.assertEqual(pol.check("write_file", {"path": ".scratch/x.py", "content": "x"}).verdict, ALLOW)
        self.assertEqual(pol.check("write_file", {"path": ".scratch/minisql/y.py", "content": "x"}).verdict, ALLOW)

    def test_hidden_names_inside_it_still_get_the_card(self):
        pol = self.policy(Settings())
        d = pol.check("write_file", {"path": ".scratch/.hidden", "content": "x"})
        self.assertNotEqual(d.verdict, ALLOW)
        self.assertEqual(d.rule, "file.hidden_path")


if __name__ == "__main__":
    unittest.main()


# ---- review follow-ups ------------------------------------------------------------------------------------------------
class GitignoreIfPresentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_start_writes_it_when_the_folder_exists(self):
        (self.root / ".scratch").mkdir()
        Tidy(self.root).start()
        self.assertEqual((self.root / ".scratch" / ".gitignore").read_text(encoding="utf-8"), "*\n")

    def test_finish_writes_it_too_and_never_overwrites(self):
        t = Tidy(self.root)
        t.start()
        self.assertFalse((self.root / ".scratch").exists())  # never created just for this
        (self.root / ".scratch").mkdir()
        t.finish("")
        self.assertTrue((self.root / ".scratch" / ".gitignore").exists())
        (self.root / ".scratch" / ".gitignore").write_text("mine\n", encoding="utf-8")
        t.finish("")
        Tidy(self.root).start()
        self.assertEqual((self.root / ".scratch" / ".gitignore").read_text(encoding="utf-8"), "mine\n")

    def test_no_folder_means_nothing_is_created(self):
        t = Tidy(self.root)
        t.start()
        t.finish("")
        self.assertFalse((self.root / ".scratch").exists())


class SkipListParityTests(unittest.TestCase):
    """A file under `.scratch/` is skipped wherever a file under `.trigami/` is."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for d in (".scratch", ".trigami"):
            (self.root / d).mkdir()
            (self.root / d / "probe.py").write_text("def f():\n    pass\n", encoding="utf-8")
        (self.root / "app.py").write_text("def g():\n    pass\n", encoding="utf-8")

    def test_every_list_skips_both_folders(self):
        from trigami import evidence, goldfish, handfile, projectfiles, undo
        from trigami.projmem import ProjectState
        from trigami.runfiles import _name_refused
        for d in (".scratch", ".trigami"):
            with self.subTest(d=d):
                snap, _ = evidence.snapshot(self.root, evidence.GATE_SKIP_DIRS)
                self.assertFalse(any(k.replace("\\", "/").startswith(d + "/") for k in snap), (d, list(snap)))
                self.assertIn(d, undo.SKIP_DIRS)
                self.assertTrue(goldfish._skipped(d + "/probe.py"))
                self.assertIn(d, handfile.DENY_DIRS)
                self.assertTrue(_name_refused(d))
                self.assertIn(d, projectfiles.SKIP_DIRS)
        rows, _ = ProjectState(self.root).scan()
        paths = [r[0].replace("\\", "/") for r in rows]
        self.assertEqual(paths, ["app.py"])  # MAP.md leaves out both folders
