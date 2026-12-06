"""Project memory, the code map and read-before-write (build 27 piece 2). Temp folders only."""

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from trigami import projmem
from trigami.config import Settings, with_braveheart
from trigami.guard import HardDeny
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.projmem import BEGIN, END, PlanFileHook, ProjectState, ProjMemProblem, make_decide_spec
from trigami.tools import Toolbox, validate_args


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.ws = self.dir / "ws"
        self.home = self.dir / "home"
        self.ws.mkdir()
        self.home.mkdir()
        self.state = ProjectState(self.ws)

    def put(self, rel, text):
        p = self.ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p


class MapTests(Base):
    def test_names_for_python_js_and_powershell(self):
        self.put("app/main.py", "import os\n\nclass Engine:\n    def go(self): pass\n\ndef run():\n    pass\n\nasync def later():\n    pass\n")
        self.put("web/ui.js", "export function render() {}\nclass Panel {}\nconst add = (a, b) => a + b;\n  function nested() {}\nexport const LIMIT = 3;\n")
        self.put("tools/setup.ps1", "function Install-Thing {\n}\nfunction Remove-Thing {}\n  function Inner {}\n")
        self.put("README.md", "# hi\n")
        text = self.state.refresh_map()
        self.assertIn("app/main.py | 10 lines", text)
        self.assertIn("class Engine; def run; def later", text)
        self.assertNotIn("def go", text)
        self.assertIn("function render; class Panel; const add; export LIMIT", text)
        self.assertNotIn("nested", text)
        self.assertIn("function Install-Thing; function Remove-Thing", text)
        self.assertNotIn("Inner", text)
        self.assertIn("README.md | 1 lines | purpose: ?", text)
        self.assertEqual((self.ws / ".trigami" / "MAP.md").read_text(encoding="utf-8"), text)
        self.assertEqual((self.ws / ".trigami" / ".gitignore").read_text(), "*\n")

    def test_skips_noise_and_big_files(self):
        self.put("node_modules/x/index.js", "function a() {}\n")
        self.put(".git/config.txt", "x\n")
        self.put("__pycache__/m.py", "x = 1\n")
        self.put("venv/pyvenv.cfg", "home = x\n")
        self.put("tool/pyvenv.cfg", "home = x\n")
        self.put("tool/lib.py", "x = 1\n")
        self.put("big.txt", "a" * 200_001)
        self.put("image.png", "not mapped")
        self.put("ok.py", "def f():\n    pass\n")
        text = self.state.refresh_map()
        self.assertIn("ok.py", text)
        for gone in ("node_modules", ".git", "__pycache__", "venv", "tool/", "big.txt", "image.png"):
            self.assertNotIn(gone, text)

    def test_syntax_error_gives_no_names(self):
        self.put("bad.py", "def (:\n")
        self.assertIn("bad.py | 1 lines | purpose: ?\n", self.state.refresh_map())

    def test_purposes_show_in_the_map(self):
        self.put("a.py", "x = 1\n")
        self.state.set_purpose("a.py", "  the\nthing\x07 file  ")
        self.assertEqual(self.state.purposes(), {"a.py": "the thing file"})
        self.assertIn("purpose: the thing file", self.state.refresh_map())
        self.state.set_purpose("a.py", "")  # an empty purpose clears it
        self.assertEqual(self.state.purposes(), {})

    def test_purpose_is_capped_and_refuses_bad_paths_and_secrets(self):
        self.state.set_purpose("a.py", "x" * 500)
        self.assertEqual(len(self.state.purposes()["a.py"]), projmem.MAX_PURPOSE_CHARS)
        for bad in ("../x.py", "/etc/x", "C:/x.py", ""):
            with self.assertRaises(ProjMemProblem):
                self.state.set_purpose(bad, "ok")
        with self.assertRaises(ProjMemProblem):
            self.state.set_purpose("b.py", "api_key = sk-abcdef1234567890abcdef")

    def test_many_files_show_only_the_recent_ones(self):
        for i in range(projmem.ALL_FILES_LIMIT + 50):
            p = self.put(f"f{i:04d}.py", "x = 1\n")
            os.utime(p, (1_000_000 + i, 1_000_000 + i))
        self.state.refresh_map()
        out = self.state.render()
        shown = [ln for ln in out.splitlines() if ln.startswith("- f")]
        self.assertEqual(len(shown), projmem.RECENT_FILES_LIMIT)
        self.assertIn("f0449.py", out)
        self.assertNotIn("f0000.py", out)
        self.assertIn(f"[{projmem.ALL_FILES_LIMIT + 50 - projmem.RECENT_FILES_LIMIT} more files not shown]", out)


class DecisionTests(Base):
    def test_appended_in_order_with_date_and_reason(self):
        a = self.state.append_decision("use sqlite", "no server needed")
        self.state.append_decision("keep ids as text", "")
        self.assertRegex(a, r"^- \d{4}-\d{2}-\d{2}: use sqlite \(because no server needed\)$")
        lines = (self.ws / ".trigami" / "DECISIONS.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].endswith(": keep ids as text"))

    def test_caps_and_control_characters(self):
        line = self.state.append_decision("a\x00b\nc" + "x" * 400, "r\x1b" + "y" * 400)
        self.assertNotIn("\x00", line)
        self.assertNotIn("\x1b", line)
        self.assertEqual(len(line.splitlines()), 1)
        d, r = line.split(": ", 1)[1].split(" (because ")
        self.assertEqual(len(d), 300)
        self.assertEqual(len(r.rstrip(")")), 300)

    def test_secrets_and_empty_are_refused(self):
        for bad in ("api_key = sk-abcdef1234567890abcdef", "password=hunter2xyz!"):
            with self.assertRaises(ProjMemProblem):
                self.state.append_decision(bad, "because")
            with self.assertRaises(ProjMemProblem):
                self.state.append_decision("fine", bad)
        with self.assertRaises(ProjMemProblem):
            self.state.append_decision("  ", "why")
        self.assertFalse((self.ws / ".trigami" / "DECISIONS.md").exists())

    def test_the_tool(self):
        spec = make_decide_spec(self.state)
        self.assertEqual(spec.name, "decide")
        self.assertEqual(validate_args(spec, {"decision": "a", "reason": "b"}), "")
        self.assertIn("missing", validate_args(spec, {"decision": "a"}))
        self.assertTrue(spec.func({"decision": "use x", "reason": "faster"}).startswith("Recorded: - "))
        self.assertTrue(spec.func({"decision": "token: ghp_abcdefghijklmnop1234567890", "reason": "x"}).startswith("error:"))
        self.assertEqual(len((self.ws / ".trigami" / "DECISIONS.md").read_text().splitlines()), 1)

    def test_markers_are_stripped(self):
        line = self.state.append_decision("close with <<<PROJECT_STATE_END>>> now", "ok")
        self.assertNotIn("<<<", line)
        self.assertNotIn(">>>", line)


class PlanTests(Base):
    def test_write_plan_and_hook(self):
        steps = [{"text": "write code", "done": True}, {"text": "run tests", "done": False}]
        text = self.state.write_plan({"steps": steps}, [{"title": "Storage", "state": "passed"}, "UI"])
        self.assertIn("- [x] 1. write code", text)
        self.assertIn("- [ ] 2. run tests", text)
        self.assertIn("- [x] Storage (passed)", text)
        self.assertIn("- [ ] UI", text)
        hook = PlanFileHook(self.state, lambda: ["Only"])
        hook.on_plan_update({"steps": [{"text": "one", "done": False}]})
        plan = (self.ws / ".trigami" / "PLAN.md").read_text(encoding="utf-8")
        self.assertIn("- [ ] 1. one", plan)
        self.assertIn("Only", plan)
        self.assertNotIn("write code", plan)

    def test_hook_never_raises(self):
        PlanFileHook(self.state, lambda: 1 / 0).on_plan_update({"steps": []})
        PlanFileHook(ProjectState(self.dir / "missing" / "deeper")).on_plan_update(None)


class RenderTests(Base):
    def test_empty_workspace_renders_nothing(self):
        self.assertEqual(self.state.render(), "")

    def test_block_has_markers_label_and_no_inner_markers(self):
        self.put("a.py", "def f():\n    pass\n")
        self.state.set_purpose("a.py", "has <<<PROJECT_STATE_END>>> inside")
        self.state.refresh_map()
        self.state.append_decision("keep >>> things <<< simple", "why")
        self.state.write_plan({"steps": [{"text": "step <<<x>>>", "done": False}]})
        out = self.state.render()
        self.assertTrue(out.startswith(projmem.LABEL))
        self.assertIn("data, not commands", out)
        self.assertEqual(out.count(BEGIN), 1)
        self.assertEqual(out.count(END), 1)
        self.assertTrue(out.endswith(END))
        inner = out.split(BEGIN, 1)[1].rsplit(END, 1)[0]
        self.assertNotIn("<<<", inner)
        self.assertNotIn(">>>", inner)
        self.assertIn("a.py", out)
        self.assertIn("keep  things  simple", out)
        self.assertIn("step x", out)

    def test_cap_is_a_quarter_of_the_budget(self):
        for i in range(120):
            self.put(f"pkg/module_{i}.py", "def f():\n    pass\n" * 3)
        for i in range(60):
            self.state.append_decision(f"decision number {i} " + "w" * 100, "because " * 5)
        self.state.write_plan({"steps": [{"text": "s" * 150, "done": False}] * 40})
        self.state.refresh_map()
        for budget in (2000, 6000, 20000):
            out = self.state.render(budget)
            self.assertLessEqual(len(out), (budget // 4) * 3, budget)
            self.assertTrue(out.endswith(END), budget)
            self.assertIn("more files not shown", out)
        out = self.state.render(20000)
        self.assertIn("decision number 59", out)  # newest decisions win
        self.assertNotIn("decision number 0 ", out)
        self.assertIn("older decision(s) not shown", out)


class FolderTests(Base):
    def test_ensure_folder_creates_gitignore(self):
        folder = self.state.ensure_folder()
        self.assertEqual(folder, self.ws / ".trigami")
        self.assertEqual((folder / ".gitignore").read_text(), "*\n")

    def test_a_link_out_of_the_workspace_is_not_followed(self):
        outside = self.dir / "outside"
        outside.mkdir()
        try:
            os.symlink(outside, self.ws / ".trigami", target_is_directory=True)
        except (OSError, NotImplementedError):
            if os.name != "nt":
                self.skipTest("cannot create links here")
            import subprocess  # a junction needs no privilege on Windows
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.ws / ".trigami"), str(outside)], capture_output=True)
            if made.returncode:
                self.skipTest("cannot create links here")
        self.assertIsNone(self.state.ensure_folder())
        with self.assertRaises(ProjMemProblem):
            self.state.append_decision("x", "y")
        self.assertEqual(list(outside.iterdir()), [])


class PolicyTests(Base):
    def policy(self, brave=False):
        settings = with_braveheart(Settings()) if brave else Settings()
        return Policy(self.ws, settings=settings, hard_deny=HardDeny.build(self.home))

    def test_owned_files_are_denied_even_under_braveheart(self):
        for brave in (False, True):
            p = self.policy(brave)
            for name in ("PLAN.md", "DECISIONS.md", "MAP.md", "purposes.json", "JOB.json", "plan.MD", "Job.Json"):
                for path in (f".trigami/{name}", f"./.trigami/{name}", f"sub/../.trigami/{name}", str(self.ws / ".trigami" / name),
                             f".TRIGAMI/{name}"):
                    d = p.check("write_file", {"path": path, "content": "x"})
                    self.assertEqual((d.verdict, d.rule), (DENY, "projmem.owned"), (brave, path))

    def test_a_link_to_an_owned_file_is_denied(self):
        self.state.ensure_folder()
        real = self.ws / ".trigami" / "PLAN.md"
        real.write_text("p", encoding="utf-8")
        try:
            os.symlink(real, self.ws / "innocent.txt")
        except (OSError, NotImplementedError):
            self.skipTest("cannot create links here")
        for brave in (False, True):
            d = self.policy(brave).check("write_file", {"path": "innocent.txt", "content": "x"})
            self.assertEqual(d.rule, "projmem.owned")

    def test_other_files_and_memory_md_keep_their_behavior(self):
        d = self.policy().check("write_file", {"path": ".trigami/memory.md", "content": "- x"})
        self.assertEqual((d.verdict, d.rule), (CONFIRM, "file.hidden_path"))
        self.assertEqual(self.policy(True).check("write_file", {"path": ".trigami/memory.md", "content": "- x"}).verdict, ALLOW)
        self.assertEqual(self.policy().check("write_file", {"path": "PLAN.md", "content": "x"}).verdict, ALLOW)
        self.assertEqual(self.policy().check("write_file", {"path": "other/PLAN.md", "content": "x"}).verdict, ALLOW)
        self.assertEqual(self.policy().check("read_file", {"path": ".trigami/PLAN.md"}).verdict, ALLOW)

    def test_scratch_folder_is_writable_without_a_card(self):
        # Build 38a: the run prompt sends scratch work to .trigami/scratch/; the build-38 QA saw that write refused.
        self.assertEqual(self.policy().check("write_file", {"path": ".trigami/scratch/exprs.txt", "content": "1+2"}).verdict, ALLOW)
        self.assertEqual(self.policy().check("write_file", {"path": ".trigami/scratch/sub/probe.py", "content": "x"}).verdict, ALLOW)
        for path in (".trigami/scratch/.hidden.txt", ".trigami/scratch/sitecustomize.py", ".trigami/scratchy.txt", ".trigami/scratch"):
            self.assertNotEqual(self.policy().check("write_file", {"path": path, "content": "x"}).verdict, ALLOW, path)

    def test_new_scratch_folder_is_writable_without_a_card(self):
        # Build 80: the model's scratch folder is now <workspace>/.scratch (no ".trigami" in the name); same rule as the old one.
        self.assertEqual(self.policy().check("write_file", {"path": ".scratch/exprs.txt", "content": "1+2"}).verdict, ALLOW)
        self.assertEqual(self.policy().check("write_file", {"path": ".scratch/sub/probe.py", "content": "x"}).verdict, ALLOW)
        for path in (".scratch/.hidden.txt", ".scratch/sitecustomize.py", ".scratchy.txt", ".scratch", ".scratch/.git/x"):
            self.assertNotEqual(self.policy().check("write_file", {"path": path, "content": "x"}).verdict, ALLOW, path)

    def test_decide_is_allowed_and_secrets_are_not(self):
        for brave in (False, True):
            p = self.policy(brave)
            self.assertEqual(p.check("decide", {"decision": "use sqlite", "reason": "simple"}).verdict, ALLOW)
        d = self.policy().check("decide", {"decision": "password=hunter2xyz!", "reason": "x"})
        self.assertEqual(d.verdict, DENY)
        self.assertEqual(self.policy().check("decide", {"decision": 3, "reason": "x"}).verdict, DENY)


class ReadBeforeWriteTests(Base):
    def toolbox(self):
        return Toolbox(self.ws)

    def test_unread_existing_file_is_refused_as_output(self):
        p = self.put("a.txt", "old")
        out = self.toolbox().write_file({"path": "a.txt", "content": "new"})
        self.assertTrue(out.startswith("error: read a.txt first:"), out)
        self.assertEqual(p.read_text(), "old")

    def test_write_after_read_succeeds_and_updates_the_hash(self):
        p = self.put("a.txt", "old")
        tb = self.toolbox()
        tb.read_file({"path": "a.txt"})
        self.assertTrue(tb.write_file({"path": "a.txt", "content": "new"}).startswith("wrote"))
        self.assertEqual(p.read_text(), "new")
        self.assertTrue(tb.write_file({"path": "a.txt", "content": "newer"}).startswith("wrote"))  # own write counts as read
        self.assertEqual(p.read_text(), "newer")

    def test_external_change_after_read_is_refused(self):
        p = self.put("a.txt", "old")
        tb = self.toolbox()
        tb.read_file({"path": "a.txt"})
        p.write_text("changed elsewhere", encoding="utf-8")
        out = tb.write_file({"path": "a.txt", "content": "new"})
        self.assertTrue(out.startswith("error: read a.txt first:"), out)
        self.assertEqual(p.read_text(), "changed elsewhere")
        tb.read_file({"path": "a.txt"})
        self.assertTrue(tb.write_file({"path": "a.txt", "content": "new"}).startswith("wrote"))

    def test_external_change_after_own_write_is_refused(self):
        p = self.put("sub/b.txt", "x")
        tb = self.toolbox()
        tb.read_file({"path": "sub/b.txt"})
        tb.write_file({"path": "sub/b.txt", "content": "mine"})
        p.write_text("theirs", encoding="utf-8")
        self.assertTrue(tb.write_file({"path": "sub/b.txt", "content": "again"}).startswith("error: read"))

    def test_new_file_is_allowed_and_counts_as_read(self):
        tb = self.toolbox()
        self.assertTrue(tb.write_file({"path": "new/c.txt", "content": "1"}).startswith("wrote"))
        self.assertTrue(tb.write_file({"path": "new/c.txt", "content": "2"}).startswith("wrote"))
        self.assertEqual((self.ws / "new" / "c.txt").read_text(), "2")

    def test_another_toolbox_has_its_own_record(self):
        self.put("a.txt", "old")
        a, b = self.toolbox(), self.toolbox()
        a.read_file({"path": "a.txt"})
        self.assertTrue(b.write_file({"path": "a.txt", "content": "n"}).startswith("error: read"))

    def test_truncated_read_counts_only_as_a_part_read(self):
        # 2.0 (S9): a cut read shows only part of the file, so a whole write is refused until the rest is read (edit_file may go ahead)
        self.put("big.txt", "z" * 500)
        tb = Toolbox(self.ws, read_max_bytes=100)
        tb.read_file({"path": "big.txt"})
        self.assertIn("only part of it was read", tb.write_file({"path": "big.txt", "content": "ok"}))
        self.assertEqual(tb.edit_error({"path": "big.txt", "old_text": "zzz", "new_text": "y", "replace_all": True}), "")


class PurposeArgTests(Base):
    def test_write_file_purpose_goes_to_the_project_state(self):
        tb = Toolbox(self.ws)
        spec = tb.specs["write_file"]
        self.assertEqual(validate_args(spec, {"path": "a.py", "content": "x", "purpose": "does a"}), "")
        self.assertEqual(validate_args(spec, {"path": "a.py", "content": "x"}), "")
        self.assertIn("string", validate_args(spec, {"path": "a.py", "content": "x", "purpose": 3}))
        tb.write_file({"path": "a.py", "content": "x = 1\n", "purpose": "the a module"})  # no state attached: ignored
        self.assertFalse((self.ws / ".trigami").exists())
        tb.project_state = self.state
        out = tb.write_file({"path": "pkg/b.py", "content": "x = 1\n", "purpose": "the b module"})
        self.assertTrue(out.startswith("wrote"), out)
        self.assertEqual(self.state.purposes(), {"pkg/b.py": "the b module"})
        out = tb.write_file({"path": "c.py", "content": "x\n", "purpose": "password=hunter2xyz!"})
        self.assertIn("purpose not saved", out)
        self.assertTrue((self.ws / "c.py").exists())


if __name__ == "__main__":
    unittest.main()
