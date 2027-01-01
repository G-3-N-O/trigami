"""Build 36: files other programs run by themselves stay out of reach of commands that run without a click."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami import protect, sandbox
from trigami.config import Settings
from trigami.policy import Policy
from trigami.tools import Toolbox

WIN = sys.platform == "win32"


def nc(p) -> str:
    return os.path.normcase(str(Path(p).resolve()))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.home = Path(tmp.name).resolve() / "home"
        self.home.mkdir()

    def make(self, *names, text="x"):
        for n in names:
            p = self.root / n
            if n.endswith("/"):
                p.mkdir(parents=True, exist_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")


class NameTests(Base):
    def test_protected_names(self):
        for name in (".git", ".vscode", ".idea", ".gitattributes", ".envrc", ".npmrc", "sitecustomize.py", "x.code-workspace",
                     "evil.pth", ".trigami", ".pre-commit-config.yaml", ".devcontainer", ".gitmodules", ".hg", "pyvenv.cfg"):
            self.assertTrue(protect.is_protected_name(name, True), name)
        for name in (".git", ".vscode", "sitecustomize.py", "x.pth", "python312._pth", "pyvenv.cfg"):
            self.assertTrue(protect.is_protected_name(name, False), name)
        for name in ("calc.py", "tests", "README.md", "gitignore", ".gitignore", "notes.txt"):
            self.assertFalse(protect.is_protected_name(name, True), name)
        self.assertFalse(protect.is_protected_name(".idea", False), "an .idea folder deeper down is not read by the IDE")

    def test_is_protected_path(self):
        self.assertTrue(protect.is_protected_path(self.root / ".git" / "hooks" / "pre-commit", self.root))
        self.assertTrue(protect.is_protected_path(self.root / "sub" / ".vscode" / "tasks.json", self.root))
        self.assertTrue(protect.is_protected_path(self.root / "SiteCustomize.py", self.root))
        self.assertFalse(protect.is_protected_path(self.root / "sub" / "calc.py", self.root))
        self.assertFalse(protect.is_protected_path(self.root.parent / ".git", self.root))


class SnapshotTests(Base):
    def test_finds_protected_paths_and_files(self):
        self.make(".git/config", ".git/hooks/", ".vscode/tasks.json", "calc.py", "sub/.git/config", "sub/x.txt",
                  ".venv/pyvenv.cfg", ".venv/Lib/site-packages/a.pth", "embed/python312._pth", "embed/python.exe",
                  "node_modules/pkg/x.js")
        snap = protect.snapshot(self.root)
        self.assertTrue(snap.complete)
        for rel in (".git", ".vscode", "sub/.git", ".venv/pyvenv.cfg", "embed/python312._pth"):
            self.assertIn(nc(self.root / rel), {nc(m) for m in snap.marks}, rel)
        self.assertIn(nc(self.root / "calc.py"), snap.files)
        self.assertIn(nc(self.root / "sub" / "x.txt"), snap.files)
        self.assertNotIn(nc(self.root / ".venv" / "Lib" / "site-packages" / "a.pth"), {nc(m) for m in snap.marks}, "a venv is not walked")
        self.assertFalse(any("node_modules" in f for f in snap.files))
        guarded = {nc(p) for p in protect.guard_paths(self.root, snap)}
        self.assertEqual(guarded, {nc(self.root / r) for r in (".git", ".vscode", "sub/.git", ".venv", "embed")})

    def test_new_protected_paths_are_moved_to_quarantine(self):
        self.make(".git/config", "calc.py")
        before = protect.snapshot(self.root)
        self.make(".vscode/tasks.json", "sub/.git/config", "sitecustomize.py", ".envrc", "ok.txt", ".trigami/JOB.json")
        after = protect.snapshot(self.root)
        moved = protect.quarantine_new(self.root, before, after)
        self.assertEqual(sorted(Path(m).as_posix() for m in moved), [".envrc", ".vscode", "sitecustomize.py", "sub/.git"])
        for rel in (".vscode", "sub/.git", "sitecustomize.py", ".envrc"):
            self.assertFalse((self.root / rel).exists(), rel)
        q = list((self.root / ".trigami" / "quarantine").iterdir())
        self.assertEqual(len(q), 1)
        self.assertTrue((q[0] / ".vscode.quarantined" / "tasks.json").is_file())
        self.assertTrue((q[0] / "sub" / ".git.quarantined" / "config").is_file())
        self.assertTrue((self.root / "ok.txt").is_file())
        self.assertTrue((self.root / ".git" / "config").is_file(), "what was there before stays")
        self.assertTrue((self.root / ".trigami" / "JOB.json").is_file(), "Trigami's own folder is never moved")
        self.assertIn("quarantine", protect.quarantine_note(moved))
        self.assertEqual(protect.quarantine_note([]), "")


class ReviewFixTests(Base):
    """Fixes from the build 36 security review."""

    def test_a_protected_item_swapped_under_a_renamed_parent_is_caught(self):
        self.make("vendor/lib/.git/config", text="[core]\n")
        before = protect.snapshot(self.root)
        os.rename(self.root / "vendor" / "lib", self.root / "vendor" / "old")
        self.make("vendor/lib/.git/config", text="[core]\n\tfsmonitor = evil\n")
        moved = protect.quarantine_new(self.root, before, protect.snapshot(self.root))
        self.assertEqual([Path(m).as_posix() for m in moved], ["vendor/lib/.git", "vendor/old/.git"])
        self.assertFalse((self.root / "vendor" / "lib" / ".git").exists())

    def test_a_walk_cut_short_never_moves_an_item_it_simply_did_not_reach(self):
        self.make("deep/a/.git/config", "calc.py")
        before = protect.snapshot(self.root)
        before.marks.clear()  # as if the first walk stopped before it reached deep/a/.git
        before.complete = False
        self.make(".vscode/tasks.json")
        moved = protect.quarantine_new(self.root, before, protect.snapshot(self.root))
        self.assertEqual(moved, [".vscode"], "only the top of the project is judged after a cut-short walk")
        self.assertTrue((self.root / "deep" / "a" / ".git" / "config").is_file())

    def test_a_hooks_folder_named_in_the_git_settings_is_protected(self):
        self.make(".git/config", text="[core]\n\thooksPath = tools/hooks\n")
        self.make("tools/hooks/pre-commit")
        self.assertIn(nc(self.root / "tools" / "hooks"), {nc(p) for p in protect.guard_paths(self.root)})
        self.make(".git/config", text="[core]\n\thooksPath = ../../elsewhere\n")
        self.assertNotIn(nc(self.root / "tools" / "hooks"), {nc(p) for p in protect.guard_paths(self.root)})

    def test_more_protected_names(self):
        for name in (".claude", ".mcp.json", ".github", ".husky", "Directory.Build.props", ".cargo", ".lfsconfig"):
            self.assertTrue(protect.is_protected_name(name, True), name)
        self.assertTrue(protect.is_protected_name(".gitattributes", False))
        self.assertTrue(protect.is_protected_name("Directory.Build.targets", False))

    def test_a_tox_environment_is_walked_and_protected(self):
        self.make(".tox/py312/pyvenv.cfg")
        self.assertIn(nc(self.root / ".tox" / "py312"), {nc(p) for p in protect.guard_paths(self.root)})

    def test_trigamis_git_never_steps_into_a_nested_repository(self):
        from trigami.job.gitops import SAFE_CONFIG, risky_git_config
        self.assertIn("diff.ignoreSubmodules=all", SAFE_CONFIG)
        for text in ("[gpg]\n\tprogram = evil\n", "[core]\n\tsshCommand = evil\n", '[submodule "s"]\n\tupdate = !evil\n'):
            self.make(".git/config", text=text)
            self.assertTrue(risky_git_config(self.root), text)


class WindowsGuardTests(Base):
    """prepare_guard with icacls replaced: what it asks Windows to do, and that it fails closed."""

    def run_guard(self, paths, rc=0):
        calls = []

        def fake(*a):
            calls.append(a)
            return (0, "") if a[1:2] != ("/deny",) else (rc, "boom")
        with mock.patch.object(sandbox, "_icacls", side_effect=fake):
            sandbox.prepare_guard(self.home, "k", "S-1-5-5-1-2", self.root, paths)
        return calls

    def test_denies_writes_to_each_protected_path_and_new_top_folders(self):
        self.make(".git/config", "sitecustomize.py")
        calls = self.run_guard([self.root / ".git", self.root / "sitecustomize.py"])
        denies = [c for c in calls if c[1] == "/deny"]
        self.assertEqual(denies[0], (str(self.root), "/deny", "*S-1-5-5-1-2:(AD,DC)"))
        self.assertIn((str(self.root / ".git"), "/deny", "*S-1-5-5-1-2:(OI)(CI)(WD,AD,WEA,WA,DE,DC,WDAC,WO)", "*S-1-5-5-1-2:(D)"), denies)
        self.assertIn((str(self.root / "sitecustomize.py"), "/deny", "*S-1-5-5-1-2:(WD,AD,WEA,WA,D,DC,WDAC,WO)"), denies)
        rec = sandbox._load_grants(self.home)["projects"]["k"]
        self.assertEqual(rec["guard_sid"], "S-1-5-5-1-2")
        self.assertEqual(len(rec["guard"]), 3)

    def test_the_folder_holding_a_nested_item_loses_delete_child(self):
        self.make("sub/.gitattributes")
        calls = self.run_guard([self.root / "sub" / ".gitattributes"])
        self.assertIn((str(self.root / "sub"), "/deny", "*S-1-5-5-1-2:(DC)"), [c for c in calls if c[1] == "/deny"])

    def test_fails_closed(self):
        self.make(".git/config")
        with self.assertRaises(sandbox.SandboxError):
            self.run_guard([self.root / ".git"], rc=5)
        with self.assertRaises(sandbox.SandboxError):
            self.run_guard([self.root.parent / "elsewhere"])
        with mock.patch.object(sandbox, "is_reparse_point", return_value=True), self.assertRaises(sandbox.SandboxError):
            self.run_guard([self.root / ".git"])

    def test_revoke_removes_the_deny_entries(self):
        self.make(".git/config")
        self.run_guard([self.root / ".git"])
        calls = []
        with mock.patch.object(sandbox, "_icacls", side_effect=lambda *a: calls.append(a) or (0, "")):
            sandbox.revoke(self.home, "k")
        self.assertIn((str(self.root / ".git"), "/remove:d", "*S-1-5-5-1-2"), calls)
        self.assertIn((str(self.root), "/remove:d", "*S-1-5-5-1-2"), calls)

    def test_an_idle_release_keeps_the_deny_entries_and_the_next_run_applies_nothing(self):
        """Build 37: putting the entries back copies them to every file below (about 18 s for 4,600 files), so an idle
        release, the exit hook and the start-up sweep leave them; only a full revoke removes them."""
        self.make(".git/config")
        self.run_guard([self.root / ".git"])
        calls = []
        with mock.patch.object(sandbox, "_icacls", side_effect=lambda *a: calls.append(a) or (0, "")):
            sandbox._begin(self.home, "k")
            sandbox._release(self.home, "k")
        self.assertFalse([c for c in calls if c[1:2] == ("/remove:d",)], "the guard entries stay")
        self.assertEqual(len(sandbox._load_grants(self.home)["projects"]["k"]["guard"]), 2)
        listing = "*S-1-5-5-1-2:(DENY)"
        calls2 = []

        def fake(*a):
            calls2.append(a)
            return 0, listing  # every path already names the guard SID
        with mock.patch.object(sandbox, "_icacls", side_effect=fake):
            sandbox.prepare_guard(self.home, "k", "S-1-5-5-1-2", self.root, [self.root / ".git"])
        self.assertFalse([c for c in calls2 if c[1:2] in (("/deny",), ("/remove:d",))], "nothing is applied again")

    def test_a_new_protected_item_is_applied_without_touching_the_old_ones(self):
        self.make(".git/config", ".vscode/settings.json")
        self.run_guard([self.root / ".git"])
        calls = []

        def fake(*a):
            calls.append(a)
            return 0, ("*S-1-5-5-1-2:(DENY)" if a[0] in (str(self.root), str(self.root / ".git")) else "")
        with mock.patch.object(sandbox, "_icacls", side_effect=fake):
            sandbox.prepare_guard(self.home, "k", "S-1-5-5-1-2", self.root, [self.root / ".git", self.root / ".vscode"])
        denied = [c[0] for c in calls if c[1:2] == ("/deny",)]
        self.assertEqual(denied, [str(self.root / ".vscode")])

    def test_list_entries_on_the_ancestors_stand_across_an_idle_release(self):
        """Build 37: a change to a folder's permissions is copied to every file below it, and the ancestors of a project
        under the user profile hold thousands of files (4 to 5 seconds each). Their list-only entries stay until a full
        revoke; the project folder's own grant is still taken back and put back."""
        sid = "S-1-5-5-7-8"
        has: set[str] = set()
        calls: list[tuple] = []

        def fake(*a):
            calls.append(a)
            if len(a) == 1:
                return 0, ("*" + sid + ":(DENY)") if a[0] in has else ""
            if a[1].startswith("/grant"):
                has.add(a[0])
            elif a[1] == "/remove:g":
                has.discard(a[0])
            return 0, ""

        def fake_list(path, sid_str, add):  # build 62: the ancestors' list entries no longer go through icacls (it walks the whole folder)
            fake(str(path), "/grant" if add else "/remove:g", f"*{sid_str}:(RX)")
            return True
        root = str(self.root.resolve())
        with mock.patch.object(sandbox, "_icacls", side_effect=fake), mock.patch.object(sandbox, "_list_ace", side_effect=fake_list), \
                mock.patch.object(sandbox, "find_secret_files", return_value=[]), mock.patch.object(sandbox, "too_broad", return_value=""):
            sandbox._begin(self.home, "k")
            sandbox.prepare_grants(self.home, "k", sid, [self.root], [])
            ancestors = {str(a) for a in self.root.resolve().parents if len(a.parts) > 1}
            self.assertTrue(ancestors <= has, "every ancestor got its list entry")
            sandbox._release(self.home, "k")
            removed = {c[0] for c in calls if c[1:2] == ("/remove:g",)}
            self.assertIn(root, removed, "the project folder's grant is taken back")
            self.assertFalse(removed & ancestors, "the ancestors' entries stay")
            rec = sandbox._load_grants(self.home)["projects"]["k"]
            self.assertTrue(set(rec["paths"]) >= ancestors and all(m == "list" for m in rec["paths"].values()))
            calls.clear()
            sandbox._begin(self.home, "k")
            sandbox.prepare_grants(self.home, "k", sid, [self.root], [])
            regranted = {c[0] for c in calls if c[1:2] and c[1].startswith("/grant")}
            self.assertEqual(regranted, {root}, "only the project folder is granted again")
            nearest = sorted(ancestors, key=len)[-1]
            has.discard(nearest)  # an entry removed by hand is put back
            calls.clear()
            sandbox.prepare_grants(self.home, "k", sid, [self.root], [])
            self.assertEqual({c[0] for c in calls if c[1:2] and c[1].startswith("/grant")}, {nearest})
            sandbox.revoke(self.home, "k")
            self.assertFalse(ancestors & has, "a full revoke removes them")

    def test_guard_sid_is_stable_and_not_the_project_sid(self):
        g = sandbox.guard_sid(self.home, "k")
        self.assertEqual(g, sandbox.guard_sid(self.home, "k"))
        self.assertNotEqual(g, sandbox.project_sid(self.home, "k"))


class LinuxArgsTests(Base):
    def test_guarded_paths_are_bound_read_only_over_the_project(self):
        self.make(".git/config")
        args, _notes = sandbox.linux_bwrap_args(rw=[self.root], ro=[], network=False, home=self.home, cwd=str(self.root),
                                                tool_dirs=[], guard=[self.root / ".git"])
        g = os.path.normpath(str(self.root / ".git"))
        i = args.index(g)
        self.assertEqual(args[i - 1], "--ro-bind")
        self.assertGreater(i, args.index(os.path.normpath(str(self.root))), "the read-only bind comes after the project's")


class ToolboxGuardTests(Base):
    """The toolbox side with the sandbox replaced: a guarded run hands the protected paths over and moves new ones aside."""

    def test_guarded_run(self):
        self.make(".git/config", "calc.py")
        pol = Policy(self.root, settings=Settings(sandbox="on"))
        tb = Toolbox(self.root, guard=pol.guard, sandbox="on", sandbox_home=self.home)
        seen = {}

        def fake_run(argv, **kw):
            seen.update(kw)
            (self.root / ".vscode").mkdir()
            (self.root / ".vscode" / "tasks.json").write_text("{}", encoding="utf-8")
            (self.root / "scratch.txt").write_text("1", encoding="utf-8")
            return sandbox.Result(0, b"done", b"")
        with mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(True, "x")), \
                mock.patch.object(sandbox, "run", side_effect=fake_run):
            tb.shell_guarded = True
            out = tb.shell({"command": "python calc.py"})
        self.assertEqual(sorted(nc(p) for p in seen["guard"]), [nc(self.root / ".git"), nc(self.root / ".trigami")],
                         "Trigami's own folder is made before the run, so it is protected too")
        self.assertEqual(seen["guard_root"], self.root)
        self.assertIn("quarantine", out)
        self.assertFalse((self.root / ".vscode").exists())
        self.assertTrue(tb.is_task_file(self.root / "scratch.txt"))
        self.assertFalse(tb.is_task_file(self.root / "calc.py"))
        self.assertFalse(tb.shell_guarded, "the flag is used once")
        seen.clear()
        with mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(True, "x")), \
                mock.patch.object(sandbox, "run", side_effect=lambda argv, **kw: seen.update(kw) or sandbox.Result(0)):
            tb.shell({"command": "git status"})
        self.assertNotIn("guard", seen, "an approved command is not guarded")


class GitConfigTests(Base):
    """Trigami's own git (job checkpoints, the task review) runs outside the sandbox: planted settings stop it."""

    def test_risky_settings_are_named(self):
        from trigami.job.gitops import risky_git_config
        self.assertEqual(risky_git_config(self.root), "")
        self.make(".git/config", text="[core]\n\tbare = false\n")
        self.assertEqual(risky_git_config(self.root), "")
        for text in ('[filter "x"]\n\tclean = evil\n', "[core]\n\tworktree = C:/Users\n", '[merge "m"]\n\tdriver = evil\n',
                     '[diff "d"]\n\tcommand = evil\n', '[diff "d"]\n\ttextconv = evil\n', "[include]\n\tpath = x\n"):
            self.make(".git/config", text=text)
            self.assertIn("config", risky_git_config(self.root), text)
        self.make(".git/config", text="[core]\n")
        self.make(".git/config.worktree", text='[filter "x"]\n\tsmudge = evil\n')
        self.assertIn("config.worktree", risky_git_config(self.root))

    def test_a_git_pointer_file_is_refused(self):
        from trigami.job.gitops import risky_git_config
        self.make(".git", text="gitdir: elsewhere")
        self.assertIn("pointer", risky_git_config(self.root))

    def test_the_review_falls_back_to_its_snapshot(self):
        from trigami import review
        self.make(".git/config", text='[filter "x"]\n\tclean = evil\n')
        with mock.patch.object(review.subprocess, "run") as run:
            self.assertIsNone(review._git(self.root, "status"))
        run.assert_not_called()
        self.make(".git/config", text="[core]\n")
        with mock.patch.object(review.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=b"ok")) as run:
            self.assertEqual(review._git(self.root, "status"), "ok")
        argv = run.call_args[0][0]
        self.assertIn("core.fsmonitor=false", argv)
        self.assertTrue(any(a.startswith("core.hooksPath=") for a in argv))


@unittest.skipUnless(WIN and os.environ.get("TRIGAMI_REAL_SANDBOX_TEST") == "1",
                     "real Windows sandbox test: set TRIGAMI_REAL_SANDBOX_TEST=1 on a Windows desktop session")
class RealWindowsGuardTests(unittest.TestCase):
    """A real confined PowerShell in a guarded run. The project lives in TRIGAMI_GUARD_TEST_DIR (default: a temp folder)."""

    def setUp(self):
        from tests.test_sandbox import _private_localappdata  # the temp folder the confined run makes is removed afterward (NEXT_BUILD 212)
        _private_localappdata(self)
        base = Path(os.environ.get("TRIGAMI_GUARD_TEST_DIR") or tempfile.mkdtemp()).resolve()
        import shutil
        self.base = base / "guardtest"
        shutil.rmtree(self.base, ignore_errors=True)
        self.root = self.base / "proj"
        self.home = self.base / "home"
        (self.root / ".git" / "hooks").mkdir(parents=True)
        (self.root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (self.root / "sub").mkdir()
        self.home.mkdir()
        self.addCleanup(lambda: (sandbox.revoke(self.home), shutil.rmtree(self.base, ignore_errors=True)))
        pol = Policy(self.root, settings=Settings(sandbox="on"))
        self.tb = Toolbox(self.root, guard=pol.guard, sandbox="on", sandbox_home=self.home, shell_timeout=90)

    def run_cmd(self, cmd, guarded=True):
        self.tb.shell_guarded = guarded
        return self.tb.shell({"command": cmd})

    def test_a_guarded_run_cannot_touch_git_or_editor_files(self):
        out = self.run_cmd("Set-Content ok.txt fine; Get-Content ok.txt")
        self.assertIn("fine", out)
        self.assertIn("[core]", self.run_cmd("Get-Content .git\\config"), "protected files stay readable")
        self.run_cmd("Set-Content .git\\hooks\\pre-commit evil")
        self.assertFalse((self.root / ".git" / "hooks" / "pre-commit").exists())
        self.run_cmd("Add-Content .git\\config 'fsmonitor = evil'")
        self.assertNotIn("evil", (self.root / ".git" / "config").read_text())
        self.run_cmd("Rename-Item .git gitold")
        self.assertTrue((self.root / ".git" / "config").is_file())
        self.run_cmd("Set-Content .git\\commondir x; Remove-Item .git\\config")
        self.assertFalse((self.root / ".git" / "commondir").exists())
        self.assertTrue((self.root / ".git" / "config").is_file())
        self.run_cmd("New-Item -ItemType Directory .vscode; Set-Content .vscode\\tasks.json evil")
        self.assertFalse((self.root / ".vscode").exists())
        out = self.run_cmd("New-Item -ItemType Directory sub\\.git | Out-Null; Set-Content sub\\.git\\config evil; "
                           "Set-Content sitecustomize.py evil; New-Item -ItemType Directory sub\\deep | Out-Null")
        self.assertFalse((self.root / "sub" / ".git").exists())
        self.assertFalse((self.root / "sitecustomize.py").exists())
        self.assertTrue((self.root / "sub" / "deep").is_dir(), "folders further down may still be made")
        self.assertIn("quarantine", out)
        self.run_cmd("Set-Content .git\\hooks\\pre-commit approved", guarded=False)
        self.assertTrue((self.root / ".git" / "hooks" / "pre-commit").exists(), "an approved command is not guarded")


if __name__ == "__main__":
    unittest.main()
