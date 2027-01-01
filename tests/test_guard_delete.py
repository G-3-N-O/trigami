"""Build 127: a command that runs without a click cannot delete what is inside git's and the editors' own folders (`.git/config`,
`.git/HEAD`, `.vscode/tasks.json`). A virtual environment keeps the older rule, since a delete deny on a program stops it
from starting. The real run needs a Windows desktop session and is opt-in, like the other sandbox tests."""

import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from trigami import sandbox
from trigami.config import Settings
from trigami.policy import Policy
from trigami.tools import Toolbox, _sandbox_key

from .test_sandbox import WIN, Base, _private_localappdata

REAL = WIN and os.environ.get("TRIGAMI_REAL_SANDBOX_TEST") == "1"


@unittest.skipUnless(WIN, "Windows access lists")
class RightsTests(Base):
    def test_git_and_editor_folders_deny_delete_inside_and_a_virtual_environment_does_not(self):
        for name in (".git", ".vscode", "env"):
            (self.ws / name).mkdir()
        (self.ws / ".env").write_text("x", encoding="utf-8")
        asked: dict = {}

        def icacls(path, *args):
            if "/deny" in args:
                asked[Path(path).name] = " ".join(args[1:]).replace("*S-G:", "")
            return 0, ""

        with mock.patch.object(sandbox, "_icacls", icacls):
            sandbox.prepare_guard(self.home, "k", "S-G", self.ws, [self.ws / n for n in (".git", ".vscode", "env", ".env")])
        for name in (".git", ".vscode"):
            self.assertEqual(asked[name], "(OI)(CI)(WD,AD,WEA,WA,DE,DC,WDAC,WO) (D)")
        self.assertEqual(asked["env"], "(OI)(CI)(WD,AD,WEA,WA,DC,WDAC,WO) (D)")
        self.assertEqual(asked[".env"], "(WD,AD,WEA,WA,D,DC,WDAC,WO)")


@unittest.skipUnless(REAL, "real Windows sandbox test: set TRIGAMI_REAL_SANDBOX_TEST=1 on a Windows desktop session")
class RealDeleteTests(Base):
    def setUp(self):
        super().setUp()
        _private_localappdata(self)
        self.top = Path(os.environ["USERPROFILE"]) / ".trigami-sbx-test4"
        shutil.rmtree(self.top, ignore_errors=True)
        self.proj = self.top / "proj"
        (self.proj / ".git").mkdir(parents=True)
        (self.proj / ".vscode").mkdir()
        self.addCleanup(self._cleanup)
        self.kept = {".git/config": "[core]\n", ".git/HEAD": "ref: refs/heads/main\n", ".vscode/tasks.json": "{}"}
        for name, text in self.kept.items():
            (self.proj / name).write_text(text, encoding="utf-8")

    def _cleanup(self):
        sandbox.release_all()
        sandbox.revoke(self.home)
        shutil.rmtree(self.top, ignore_errors=True)

    def run_guarded(self, command):
        policy = Policy(self.proj, settings=Settings(sandbox="on"))
        tb = Toolbox(self.proj, guard=policy.guard, sandbox="on", sandbox_home=self.home, shell_timeout=90)
        tb.shell_guarded = True  # cleared by each call
        return tb.shell({"command": command})

    def test_nothing_in_them_can_be_deleted_and_the_person_still_can(self):
        for name in self.kept:  # no -Force: it asks to write attributes first, which was refused already
            self.run_guarded("Remove-Item " + name.replace("/", "\\"))
        for name, text in self.kept.items():
            self.assertEqual((self.proj / name).read_text(encoding="utf-8"), text, name)
        self.assertIn("[core]", self.run_guarded("Get-Content .git\\config"), "still readable")
        sandbox.release_all()  # the deny entries stand on for the next guarded run; only that run carries the SID
        shutil.rmtree(self.proj)
        self.assertFalse(self.proj.exists())

    def test_a_full_revoke_takes_the_entries_off(self):
        self.run_guarded("Write-Output hi")
        gsid = sandbox.guard_sid(self.home, _sandbox_key(self.proj))
        config = self.proj / ".git" / "config"

        def named(path):
            return sandbox._names_sid(subprocess.run(["icacls", str(path)], capture_output=True, text=True).stdout, gsid)

        self.assertTrue(named(config))
        sandbox.release_all()
        sandbox.revoke(self.home)
        self.assertFalse(named(config))


if __name__ == "__main__":
    unittest.main()
