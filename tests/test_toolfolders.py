"""Tool folders (build 31, piece 5): a program run by absolute path from a safe folder outside the roots is no
longer a locked confirm; the folder becomes a read-only tool folder. Temp folders stand in for Program Files, the
user profile and the config home. No real ACL call is made (the grant functions are mocked)."""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import sandbox, toolfolders
from trigami.audit import AuditLog
from trigami.config import RootSpec, Settings, with_braveheart
from trigami.guard import HardDeny
from trigami.policy import Policy
from trigami.tools import Toolbox
from trigami.ui import toolfolders_api
from trigami.ui.store import ApiError

WIN = sys.platform == "win32"


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


@unittest.skipUnless(WIN, "tool folders apply on Windows only")
class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.ws = self.base / "ws"
        self.ws.mkdir()
        self.home = self.base / "home"
        self.home.mkdir()
        self.pf = self.base / "Program Files"
        self.prof = self.base / "Users" / "sam"
        self.local = self.prof / "AppData" / "Local"
        self.py = touch(self.pf / "Python312" / "python.exe")
        touch(self.pf / "Python312" / "Scripts" / "pip.exe")
        self.git = touch(self.pf / "Git" / "cmd" / "git.exe")
        self.user_py = touch(self.local / "Programs" / "Python" / "Python312" / "python.exe")
        self.other = touch(self.base / "tools" / "tool.exe")
        env = {"ProgramFiles": str(self.pf), "ProgramFiles(x86)": str(self.base / "pf86"),
               "SystemRoot": str(self.base / "Windows"), "ProgramData": str(self.base / "ProgramData"),
               "LOCALAPPDATA": str(self.local)}
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch.object(toolfolders, "profile_dir", lambda: self.prof),
                        mock.patch.object(toolfolders, "discovery_patterns", lambda: [
                            (self.pf, "Python*"), (self.local / "Programs" / "Python", "Python*"), (self.pf, "Git")])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.hard = HardDeny.build(self.home)
        self.audit = AuditLog(self.home / "audit.jsonl")

    def policy(self, *roots: RootSpec) -> Policy:
        settings = Settings(roots=(RootSpec(str(self.ws), "rw"), *roots))
        pol = Policy(self.ws, settings=settings, hard_deny=self.hard)
        keep = lambda: [self.ws]  # noqa: E731  the project folders and read-write roots
        pol.guard.tool_program = lambda prog: toolfolders.check_program(self.home, prog, self.hard, keep)
        pol.guard.tool_commit = lambda f: toolfolders.commit(self.home, f, self.audit, self.hard, "proj", keep)
        return pol

    def decide(self, pol: Policy, command: str):
        return pol.check("shell", {"command": command})

    def listed(self) -> list[str]:
        return [f["path"] for f in toolfolders.load(self.home)["folders"]]

    def audit_rows(self) -> list[dict]:
        p = self.home / "audit.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


class PolicyTests(Base):
    def test_program_files_python_runs_and_the_folder_is_added(self):
        d = self.decide(self.policy(), f'& "{self.py.as_posix()}" -m unittest test_temps -v')
        self.assertFalse(d.locked, d.reason)
        self.assertNotIn(d.rule, ("locked.shell_path", "locked.harness_path"))  # an ordinary question at most
        self.assertEqual(self.listed(), [str(self.py.parent)])
        rows = [r for r in self.audit_rows() if r["tool"] == "tool_folder"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["verdict"], "added")
        self.assertIn("Python312", rows[0]["args"]["folder"])

    def test_read_only_root_does_not_block_the_program_but_does_block_a_write(self):
        pol = self.policy(RootSpec(str(self.pf / "Python312"), "ro"))
        d = self.decide(pol, f'& "{self.py.as_posix()}" -m unittest')
        self.assertFalse(d.locked, d.reason)
        d = self.decide(pol, f'& "{self.py.as_posix()}" -c x > "{(self.pf / "Python312" / "out.txt").as_posix()}"')
        self.assertTrue(d.locked)
        self.assertEqual(d.rule, "locked.shell_path")

    def test_per_user_programs_folder_is_allowed(self):
        d = self.decide(self.policy(), f'& "{self.user_py.as_posix()}" --version')
        self.assertFalse(d.locked, d.reason)
        self.assertEqual(self.listed(), [str(self.user_py.parent)])

    def test_program_inside_a_root_adds_nothing(self):
        mine = touch(self.ws / "venv" / "python.exe")
        d = self.decide(self.policy(), f'& "{mine.as_posix()}" --version')
        self.assertFalse(d.locked, d.reason)
        self.assertEqual(self.listed(), [])

    def test_unsafe_folders_are_refused_and_not_added(self):
        bad = {
            ".ssh": touch(self.prof / ".ssh" / "bin" / "x.exe"),
            "roaming": touch(self.prof / "AppData" / "Roaming" / "app" / "x.exe"),
            "profile": touch(self.prof / "Downloads" / "x.exe"),
            "config home": touch(self.home / "bin" / "x.exe"),
            "harness python": Path(sys.executable),
        }
        for label, exe in bad.items():
            with self.subTest(label):
                d = self.decide(self.policy(), f'& "{exe.as_posix()}" --version')
                self.assertTrue(d.locked)
                self.assertIn(d.rule, ("locked.shell_path", "locked.harness_path"))
        self.assertEqual(self.listed(), [])

    def test_a_write_to_a_tool_folder_is_still_refused(self):
        pol = self.policy()
        self.decide(pol, f'& "{self.py.as_posix()}" --version')  # the folder is now a tool folder
        target = (self.pf / "Python312" / "evil.txt").as_posix()
        for cmd in (f'& "{self.py.as_posix()}" -c x > "{target}"', f'Out-File "{target}"', f'Remove-Item "{self.py.as_posix()}"',
                    f'Set-Content "{target}" hi'):
            with self.subTest(cmd):
                d = self.decide(pol, cmd)
                self.assertTrue(d.locked)
                self.assertEqual(d.rule, "locked.shell_path")

    def test_another_path_in_the_same_command_is_still_judged(self):
        outside = (self.base / "elsewhere" / "x.py").as_posix()
        d = self.decide(self.policy(), f'& "{self.py.as_posix()}" "{outside}"')
        self.assertTrue(d.locked)
        self.assertEqual(d.rule, "locked.shell_path")

    def test_only_the_program_word_gets_the_exception(self):
        d = self.decide(self.policy(), f'Get-Content "{self.py.as_posix()}"')
        self.assertTrue(d.locked)
        d = self.decide(self.policy(), f'echo hi; Start-Process "{self.py.as_posix()}"')
        self.assertTrue(d.locked)

    def test_removed_folder_is_not_added_back(self):
        pol = self.policy()
        self.decide(pol, f'& "{self.py.as_posix()}" --version')
        self.assertTrue(toolfolders.remove(self.home, str(self.py.parent)))
        d = self.decide(pol, f'& "{self.py.as_posix()}" --version')
        self.assertTrue(d.locked)
        toolfolders.run_discovery(self.home)
        self.assertNotIn(str(self.py.parent), self.listed())
        ok, _why = toolfolders.add_user(self.home, str(self.py.parent), hard=self.hard)  # the user may add it back
        self.assertTrue(ok)
        self.assertFalse(self.decide(pol, f'& "{self.py.as_posix()}" --version').locked)

    def test_a_redirect_target_is_not_a_program(self):
        py = self.py.as_posix()
        pol = self.policy()
        variants = [f'cmd /c ">{py} echo \\"hi\\""', f'cmd /c ">>{py} echo \\"hi\\""', f'cmd /c "2>{py} echo \\"hi\\""',
                    f'echo hi >& "{py}"', f'echo hi > "{py}"', f'("{py}" --version)', f'> "{py}"']
        for registered in (False, True):
            if registered:
                self.assertFalse(self.decide(pol, f'& "{py}" --version').locked)
            for cmd in variants:
                with self.subTest(cmd=cmd, registered=registered):
                    d = self.decide(pol, cmd)
                    self.assertTrue(d.locked, cmd)
            if not registered:
                self.assertEqual(self.listed(), [])  # nothing was saved by the refused commands

    def test_a_grouped_call_is_still_a_call(self):
        self.assertFalse(self.decide(self.policy(), f'(& "{self.py.as_posix()}" --version)').locked)

    def test_automatic_adding_only_below_program_files_or_local_programs(self):
        d = self.decide(self.policy(), f'& "{self.other.as_posix()}" --version')
        self.assertTrue(d.locked)
        self.assertEqual(self.listed(), [])
        ok, _why = toolfolders.add_user(self.home, str(self.other.parent), hard=self.hard)  # the user may
        self.assertTrue(ok)
        self.assertFalse(self.decide(self.policy(), f'& "{self.other.as_posix()}" --version').locked)

    def test_a_project_folder_never_becomes_a_tool_folder(self):
        proj = touch(self.local / "Programs" / "MyProj" / "x.exe").parent
        for keep in ([proj], [proj / "sub"], [proj.parent]):
            with self.subTest(keep=[str(k) for k in keep]):
                self.assertEqual(toolfolders.check_program(self.home, proj / "x.exe", self.hard, keep), (False, None))
        self.assertEqual(toolfolders.check_program(self.home, proj / "x.exe", self.hard, [self.ws]), (True, proj))
        self.assertEqual(toolfolders.check_program(self.home, proj / "x.exe", self.hard, lambda: 1 / 0), (False, None))
        self.assertFalse(toolfolders.add_user(self.home, str(proj), hard=self.hard, keep_out=[proj])[0])

    def test_nothing_is_saved_for_a_command_that_is_refused(self):
        outside = (self.base / "elsewhere" / "x.py").as_posix()
        self.assertTrue(self.decide(self.policy(), f'& "{self.py.as_posix()}" "{outside}"').locked)
        self.assertEqual(self.listed(), [])
        self.assertFalse(self.decide(self.policy(), f'& "{self.py.as_posix()}" -V').locked)
        self.assertEqual(self.listed(), [str(self.py.parent)])

    def test_the_list_file_is_protected_even_under_braveheart(self):
        self.assertTrue(self.hard.mentions_spend_file("type tool-folders.json"))
        pol = Policy(self.ws, settings=with_braveheart(Settings()), hard_deny=self.hard)
        for name in ("tool-folders.json", "TOOL-FOLDERS.JSON", "tool-folders.json.bak"):
            d = pol.check("write_file", {"path": str(self.home / name), "content": "{}"})
            self.assertEqual((d.verdict, d.rule), ("deny", "braveheart.spend_cap"), name)

    def test_a_hand_edited_entry_is_ignored(self):
        docs = self.prof / "Documents"
        docs.mkdir(parents=True)
        touch(docs / "evil.exe")
        (self.home / "tool-folders.json").write_text(json.dumps({"version": 1, "discovered": True, "removed": [], "folders": [
            {"path": str(docs), "how": "user", "added": ""}, {"path": str(self.py.parent), "how": "user", "added": ""}]}))
        self.assertEqual(toolfolders.folders(self.home), [self.py.parent])
        self.assertEqual(toolfolders.check_program(self.home, docs / "evil.exe", self.hard), (False, None))
        self.assertFalse(toolfolders.add_auto(self.home, docs / "evil.exe", self.audit, self.hard))
        self.assertEqual(toolfolders.grant_list(self.home), [])  # Program Files stand-in is left out of grants

    def test_a_path_through_a_junction_is_not_trusted(self):
        import subprocess
        link = self.base / "link"
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.py.parent)], capture_output=True)
        if r.returncode != 0:
            self.skipTest("cannot make a junction here")
        pol = self.policy()
        self.assertFalse(self.decide(pol, f'& "{self.py.as_posix()}" -V').locked)
        d = self.decide(pol, f'& "{(link / "python.exe").as_posix()}" -V')
        self.assertTrue(d.locked)
        self.assertEqual(d.rule, "locked.shell_path")

    def test_scripts_run_only_from_a_known_folder(self):
        cmd_in_unknown = touch(self.base / "tools" / "run.cmd")
        self.assertFalse(toolfolders.add_auto(self.home, cmd_in_unknown, self.audit, self.hard))
        bat = touch(self.pf / "Python312" / "run.bat")
        self.assertFalse(toolfolders.add_auto(self.home, bat, self.audit, self.hard))
        self.assertTrue(toolfolders.add_auto(self.home, self.py, self.audit, self.hard))
        self.assertTrue(toolfolders.add_auto(self.home, bat, self.audit, self.hard))

    def test_a_missing_program_adds_nothing(self):
        d = self.decide(self.policy(), f'& "{(self.pf / "Python999" / "python.exe").as_posix()}" --version')
        self.assertTrue(d.locked)
        self.assertEqual(self.listed(), [])


class FolderTests(Base):
    def test_folder_for_uses_the_install_root(self):
        self.assertEqual(toolfolders.folder_for(self.py), self.py.parent)
        self.assertEqual(toolfolders.folder_for(self.pf / "Python312" / "Scripts" / "pip.exe"), self.py.parent)
        self.assertEqual(toolfolders.folder_for(self.git), self.git.parent)
        self.assertIsNone(toolfolders.folder_for(self.pf / "nope.exe"))

    def test_safe_folder(self):
        self.assertTrue(toolfolders.safe_folder(self.pf / "Python312", self.hard, self.home)[0])
        self.assertTrue(toolfolders.safe_folder(self.local / "Programs" / "Python" / "Python312", self.hard, self.home)[0])
        for p in (Path(self.base.anchor), "\\\\server\\share\\tools", self.base / "Windows", self.base / "Users",
                  self.pf, self.local / "Programs", self.prof, self.prof / "Documents", self.prof / ".aws",
                  self.local / "Programs" / ".azure", self.prof / "AppData" / "Roaming", self.home,
                  self.base / "missing"):
            (Path(p).mkdir(parents=True, exist_ok=True) if isinstance(p, Path) and not p.exists() and p.name != "missing" else None)
            with self.subTest(str(p)):
                self.assertFalse(toolfolders.safe_folder(p, self.hard, self.home)[0])

    def test_discovery_finds_the_stand_ins_once(self):
        added = toolfolders.run_discovery(self.home, self.audit)
        self.assertEqual(sorted(p.name for p in added), ["Git", "Python312", "Python312"])
        self.assertTrue(toolfolders.load(self.home)["discovered"])
        self.assertEqual(len([r for r in self.audit_rows() if r["tool"] == "tool_folder"]), 3)
        toolfolders.remove(self.home, str(self.pf / "Git"))
        toolfolders.ensure_discovered(self.home)  # already done: nothing comes back
        self.assertNotIn(str(self.pf / "Git"), self.listed())

    def test_grant_list_skips_what_is_already_readable(self):
        toolfolders.run_discovery(self.home)
        self.assertEqual(toolfolders.grant_list(self.home), [self.user_py.parent])


class SandboxTests(Base):
    def test_prepare_grants_opens_tool_folders_read_only_and_survives_a_refusal(self):
        tool = self.user_py.parent
        with mock.patch.object(sandbox, "_grant") as grant, mock.patch.object(sandbox, "_has_ace", return_value=False), \
                mock.patch.object(sandbox, "_icacls", return_value=(0, "")), \
                mock.patch.object(sandbox, "find_secret_files", return_value=[]) as scan:
            notes = sandbox.prepare_grants(self.home, "k", "S-1-5-5-1-2", [self.ws], [], tools=[tool])
        self.assertEqual(notes, [])
        grant.assert_any_call(tool.resolve(), "S-1-5-5-1-2", "ro")
        scan.assert_any_call(self.ws.resolve())
        scan.assert_any_call(tool.resolve())  # tool folders are searched for secret-named files too
        rec = json.loads((self.home / "sandbox_grants.json").read_text())
        self.assertEqual(rec["projects"]["k"]["paths"][str(tool.resolve())], "ro")

        def refuse(path, sid, mode):
            raise sandbox.SandboxError("access denied")
        with mock.patch.object(sandbox, "_grant", refuse), mock.patch.object(sandbox, "_has_ace", return_value=False), \
                mock.patch.object(sandbox, "_icacls", return_value=(0, "")), mock.patch.object(sandbox, "find_secret_files", return_value=[]):
            notes = sandbox.prepare_grants(self.home, "k2", "S-1-5-5-3-4", [], [], tools=[tool])
            self.assertEqual(len(notes), 1)
            self.assertIn("could not be opened for reading", notes[0])
            with self.assertRaises(sandbox.SandboxError):  # an ordinary folder still fails the command
                sandbox.prepare_grants(self.home, "k3", "S-1-5-5-5-6", [self.ws], [])

    def test_removing_a_folder_revokes_its_grant_at_once(self):
        tool = self.user_py.parent
        sandbox._save_grants(self.home, {"version": 2, "projects": {"k": {"sid": "S-1-5-5-1-2", "pids": [], "denied": [],
                                                                         "paths": {str(tool): "ro", str(self.ws): "rw"}}}})
        with mock.patch.object(sandbox, "_icacls", return_value=(0, "")) as ic:
            self.assertEqual(sandbox.revoke_path(self.home, str(tool)), 1)
        ic.assert_called_once_with(str(tool), "/remove:g", "*S-1-5-5-1-2")
        rec = json.loads((self.home / "sandbox_grants.json").read_text())
        self.assertEqual(list(rec["projects"]["k"]["paths"]), [str(self.ws)])

    def test_shell_hands_the_tool_folders_to_the_sandbox_and_explains_a_failed_start(self):
        toolfolders.run_discovery(self.home)
        pol = self.policy()
        tb = Toolbox(self.ws, guard=pol.guard, sandbox="on", sandbox_home=self.home)
        tb.tool_folders = lambda: toolfolders.grant_list(self.home)
        seen = {}

        def fake_run(argv, **kw):
            seen.update(kw)
            return sandbox.Result(1, b"", b"Program 'python.exe' failed to run: Access is denied")
        cmd = f'& "{self.user_py.as_posix()}" --version'
        with mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(True, "windows")), \
                mock.patch.object(sandbox, "run", fake_run):
            tb.shell({"command": cmd})
        self.assertEqual(seen["tools"], [self.user_py.parent])
        self.assertTrue(tb.last_block.startswith(f"The sandbox could not start {self.user_py.as_posix()}."), tb.last_block)
        self.assertIn("Settings > Safety > Tools the sandbox may read", tb.last_block)
        self.assertIn("turn the sandbox off for this project", tb.last_block)

    def test_the_message_still_names_a_removed_folder(self):
        toolfolders.run_discovery(self.home)
        toolfolders.remove(self.home, str(self.user_py.parent))
        out = "Program 'python.exe' failed to run: Access is denied"
        msg = toolfolders.blocked_message(f'& "{self.user_py.as_posix()}" -V', self.home, out)
        self.assertIn("if it was removed there, add it back", msg)

    def test_an_ordinary_denied_message_keeps_the_old_hint(self):
        toolfolders.run_discovery(self.home)
        tb = Toolbox(self.ws, guard=self.policy().guard, sandbox="on", sandbox_home=self.home)
        tb.tool_folders = lambda: toolfolders.grant_list(self.home)
        with mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(True, "windows")), \
                mock.patch.object(sandbox, "run", lambda argv, **kw: sandbox.Result(1, b"", b"PermissionError: Access is denied: 'C:\\x\\y.txt'")):
            tb.shell({"command": f'& "{self.user_py.as_posix()}" -c x'})
        self.assertTrue(tb.last_block.startswith("Blocked by the sandbox:"), tb.last_block)


class ApiTests(Base):
    def app(self):
        return SimpleNamespace(home=self.home, lock=threading.RLock(), bind_host="127.0.0.1", workspace=self.ws)

    def test_list_add_remove_find(self):
        app = self.app()
        _s, body = toolfolders_api.get_tool_folders(app, None)  # runs the one-time discovery
        self.assertEqual(len(body["folders"]), 3)
        self.assertTrue(body["applies"])
        extra = self.base / "tools"
        _s, body = toolfolders_api.post_add(app, None, {"path": str(extra), "confirmed": True})
        self.assertIn(str(extra.resolve()), [f["path"] for f in body["folders"]])
        with self.assertRaises(ApiError):
            toolfolders_api.post_add(app, None, {"path": str(self.prof / ".ssh"), "confirmed": True})
        with self.assertRaises(ApiError):  # no confirmation, no change
            toolfolders_api.post_add(app, None, {"path": str(extra)})
        with mock.patch.object(sandbox, "revoke_path") as rp:
            _s, body = toolfolders_api.post_remove(app, None, {"path": str(extra.resolve())})
        rp.assert_called_once()
        self.assertNotIn(str(extra.resolve()), [f["path"] for f in body["folders"]])
        with self.assertRaises(ApiError):
            toolfolders_api.post_remove(app, None, {"path": str(extra.resolve())})
        _s, body = toolfolders_api.post_find(app, None)
        self.assertEqual(body["added"], [])
        rows = [json.loads(x) for x in (self.home / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual({r["tool"] for r in rows}, {"tool_folder"})
        self.assertEqual({r["verdict"] for r in rows}, {"added", "removed"})


if __name__ == "__main__":
    unittest.main()
