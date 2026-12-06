"""Build 33, policy side: inline interpreter code and the quote rule, the job's own acceptance commands, the
config-home files under Braveheart, and the read-first check before an approval card."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from trigami.config import Settings, with_braveheart
from trigami.executor import Executor
from trigami.guard import RW, HardDeny, PathGuard, RootSet
from trigami.policy import ALLOW, CONFIRM, DENY, Policy
from trigami.tools import Toolbox

from .test_policy import fake_which, public_resolver


class InlineCodeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.home = base / "cfg"
        self.home.mkdir()
        self.root = base / "Net Work"
        self.root.mkdir()
        self.guard = PathGuard(RootSet([(self.root, RW)]), self.root, HardDeny.build(self.home))

    def scan(self, cmd):
        return self.guard.scan_shell(cmd)

    def test_quoted_literals_inside_python_code_are_not_a_path_being_built(self):
        for cmd in ('''python -c "print(['x'])"''',
                    '''python -c "d={'a':1}; print(d['a'])"''',
                    '''python -c "print('a'+'b')"''',
                    '''python.exe -c "assert __import__('greet').add(1, 2) == 3"''',
                    """python -c 'print(["x"])'""",
                    '''python -c "import unittest,sys; s=unittest.defaultTestLoader.discover('.', pattern='test_*.py'); '''
                    '''r=unittest.TextTestRunner().run(s); sys.exit(not r.wasSuccessful())"''',
                    '''cd . ; python3 -c "print({'k': [1, 2]})"''',
                    '''python -I -c "print(['x'])"'''):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.scan(cmd), "")

    def test_real_path_building_stays_locked(self):
        for cmd in ('''python -c "print('a')" ab'c'd''',                      # splice in a path argument after -c
                    '''python -c "print('a')" $HOME/x.txt''',                  # variable in a path argument
                    '''python -c "open('C:/elsewhere/x','w')"''',              # a literal naming a place outside the roots
                    '''python -c "open(f'{root}/x.txt')"''',                   # a path built at run time
                    '''python -c "print('$env:USERPROFILE')"''',               # the shell expands this one
                    '''git -c core.x="a'b'" status ab'c'd'''):                 # -c of another program is no code
            with self.subTest(cmd=cmd):
                self.assertNotEqual(self.scan(cmd), "")

    def test_only_a_balanced_command_position_literal_is_rewritten(self):
        from trigami.guard import _elide_interpreter_code
        for cmd in ('''echo "a;python -c "; evil; echo "b"''', '''git -c user.name='x y' status''',
                    '''echo python -c "print(1)"''', '''python -c "print($x)"'''):
            with self.subTest(cmd=cmd):
                self.assertEqual(_elide_interpreter_code(cmd), cmd)

    def test_a_python_path_with_spaces_is_found_as_the_program(self):
        exe = self.root / ".venv dir" / "python.exe"
        self.assertEqual(self.scan(f'''& "{exe}" -c "print(['x'])"'''), "")


class PolicyBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "cfg dir"
        self.home.mkdir()
        self.ws = self.base / "ws"
        self.ws.mkdir()
        self.hard = HardDeny.build(self.home)

    def policy(self, settings=None):
        return Policy(self.ws, settings=settings or Settings(), hard_deny=self.hard, resolver=public_resolver,
                      which=fake_which)


class AcceptanceCommandTests(PolicyBase):
    def executor(self, confirm):
        pol = self.policy()
        return Executor(pol, Toolbox(self.ws, guard=pol.guard), confirm=confirm)

    def test_the_job_acceptance_command_does_not_prompt_in_safe_mode(self):
        asked = []
        ex = self.executor(lambda n, a, r: asked.append(r) or False)
        cmd = '''python -c "print(['x'])"'''
        self.assertEqual(self.policy().check("shell", {"command": cmd}).verdict, CONFIRM)
        ex.run("shell", {"command": cmd}, harness_command=True)
        self.assertEqual(asked, [], "no card for the harness's own command")
        ex.run("shell", {"command": cmd})
        self.assertEqual(len(asked), 1, "the model's own call to the same command still asks")

    def test_ask_mode_and_secret_files_still_prompt_for_the_harness_command(self):
        from dataclasses import replace
        asked = []
        (self.ws / ".env").write_text("K=V", encoding="utf-8")
        pol = self.policy(replace(Settings(), shell="ask"))
        ex = Executor(pol, Toolbox(self.ws, guard=pol.guard), confirm=lambda n, a, r: asked.append(r) or False)
        ex.run("shell", {"command": '''python -c "print(['x'])"'''}, harness_command=True)
        self.assertEqual(len(asked), 1, "the person chose to be asked about every command")
        pol = self.policy()
        ex = Executor(pol, Toolbox(self.ws, guard=pol.guard), confirm=lambda n, a, r: asked.append(r) or False)
        ex.run("shell", {"command": "type .env"}, harness_command=True)
        self.assertEqual(len(asked), 2, "a secret-looking file is still asked about")

    def test_a_locked_or_denied_command_is_not_waived(self):
        asked = []
        ex = self.executor(lambda n, a, r: asked.append(r) or False)
        res = ex.run("shell", {"command": "cat ../outside/x.txt"}, harness_command=True)
        self.assertEqual((res.status, len(asked)), ("declined", 1))  # locked: still asks
        res = ex.run("shell", {"command": "rm -rf /"}, harness_command=True)
        self.assertEqual(res.status, "denied")


class ConfigFilesUnderBraveheartTests(PolicyBase):
    def brave(self):
        return self.policy(with_braveheart(Settings()))

    def test_writes_to_the_config_home_files_are_denied(self):
        p = self.brave()
        for rel in ("config.toml", "gui.json", "worker.json", "logs/gui.log", "CONFIG.TOML", "gui.json::$DATA"):
            d = p.check("write_file", {"path": str(self.home / rel), "content": "x"})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"), rel)

    def test_reading_the_token_files_is_denied_but_config_toml_is_not(self):
        p = self.brave()
        for rel in ("gui.json", "logs/gui.log"):
            d = p.check("read_file", {"path": str(self.home / rel)})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"), rel)
        self.assertEqual(p.check("read_file", {"path": str(self.home / "config.toml")}).verdict, ALLOW)

    def test_a_project_file_with_the_same_name_is_unaffected(self):
        d = self.brave().check("write_file", {"path": str(self.ws / "config.toml"), "content": "x"})
        self.assertEqual(d.verdict, ALLOW)
        d = self.brave().check("shell", {"command": "hugo --config config.toml"})
        self.assertEqual(d.verdict, ALLOW)

    def test_shell_commands_naming_them_with_the_home_are_denied(self):
        p = self.brave()
        for cmd in (f'echo x >> "{self.home / "config.toml"}"', "type ~/.trigami/gui.json",
                    "Get-Content $env:USERPROFILE\\.trigami\\logs\\gui.log"):
            d = p.check("shell", {"command": cmd})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"), cmd)


    def test_shell_commands_naming_the_lessons_or_remote_folders_are_denied(self):
        """Review M3: under Braveheart a shell command could write the Wisdom bank (lessons/) or the machines' state (remote/)
        by naming the config home, as it could not for projects/."""
        p = self.brave()
        for cmd in (f'echo x >> "{self.home / "lessons" / "bank.json"}"', "type ~/.trigami/lessons/bank.json",
                    "Set-Content $env:USERPROFILE\\.trigami\\LESSONS\\bank.json x", "cat ~/.trigami/remote/hosts.json",
                    "Remove-Item $env:USERPROFILE\\.trigami\\Remote\\hosts.json", "cd ~/.trigami && echo x > lessons/bank.json"):
            d = p.check("shell", {"command": cmd})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"), cmd)
        d = p.check("shell", {"command": "ls remote/ lessons/"})  # no config home named: a project's own folders
        self.assertEqual(d.verdict, ALLOW)


    def test_naming_the_home_with_a_write_copy_move_remove_or_change_folder_step_is_denied(self):
        """Review recheck 1a: no trailing separator, Push-Location, Join-Path, Remove-Item and -EncodedCommand got past the folder check."""
        import base64
        p = self.brave()
        H, S = str(self.home), chr(92)
        enc = base64.b64encode(f"Set-Content '{H}{S}lessons{S}bank.json' x".encode("utf-16-le")).decode()
        for cmd in (f"Copy-Item -Force bank.json {H}{S}lessons", f"Move-Item -Force bank.json {H}{S}lessons",
                    f"Push-Location {H}{S}lessons; Set-Content bank.json x", f"Set-Content (Join-Path '{H}' lessons bank.json) x",
                    f"Remove-Item -Recurse -Force {H}{S}remote", f"powershell -EncodedCommand {enc}", f"powershell -enc {enc}",
                    f"cd {H} && copy x lessons", f"Rename-Item {H}{S}projects x", f"echo x > {H}/projects/a.json",
                    "powershell -EncodedCommand AAAAAAAAAAAAAAAAAAAAAAAA"):
            d = p.check("shell", {"command": cmd})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"), cmd)

    def test_naming_the_home_is_denied_unless_the_command_is_a_plain_read(self):
        """Final recheck 1: an allowlist of read-only commands, not a list of bad verbs. These all got past the verb list."""
        import base64
        p = self.brave()
        H, S = str(self.home), chr(92)
        L = f"{H}{S}lessons"

        def e(t):
            return base64.b64encode(t.encode("utf-16-le")).decode()
        bad = [f"xcopy evil {L}", f"robocopy . {L} b.json", f"Expand-Archive x.zip -DestinationPath {L}", f"tar -xf x.tar -C {L}",
               f"cmd /c mklink /J {L} C:{S}evil", f"New-Item -ItemType Junction -Path {L} -Target C:{S}evil", f"Invoke-WebRequest http://x -OutFile {L}{S}b.json",
               f"[IO.File]::Copy('a', '{L}{S}b.json')", f"$x | Export-Clixml {L}{S}b.xml", f"Set-Item -Path {L}{S}b.json -Value x",
               f"git clone https://x/y {L}", f"certutil -decode x.b64 {L}{S}b.json", f"7z x a.zip -o{L}", f"curl.exe -o {L}{S}b.json http://x",
               f"python -c \"open(r'{L}{S}b.json','w').write('x')\"", f"Start-Process python -ArgumentList w.py -WorkingDirectory {L}",
               f"cmd /c echo x > {L}{S}b.json", f"gc a | tee-object {L}{S}b", f"gc a | Out-File {L}{S}b", f"echo x 2> {L}{S}err.txt",
               f"Get-Content {L}{S}bank.json | Set-Content x", f"Rename-Item a.json {L}{S}b.json", f"ri {H}{S}remote -r",
               # encoded, every flag spelling, with and without the home inside
               f"pwsh -e {e('sc ' + L + '/b x')}", f"pwsh -enc:{e('sc ' + L + '/b x')}", f"powershell /enc {e('sc ' + L + '/b x')}",
               f"pwsh –enc {e('sc ' + L + '/b x')}", f"pwsh -\"enc\" {e('sc ' + L + '/b x')}", f"pwsh -^e^n^c {e('sc ' + L + '/b x')}",
               f"pwsh -enc {e('$p=$env:USERPROFILE+[char]92+[char]46+[char]116; sc $p/lessons/b x')}",
               # obfuscated spellings of the verb or the quotes
               f"Remove-It`em -Recurse {H}{S}remote", f"Re^move-Item {H}{S}remote", f"Copy-Item bank.json '{L}'", f"Set-Content \"{L}{S}b.json\" x"]
        for cmd in bad:
            d = p.check("shell", {"command": cmd})
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"), cmd)
        for cmd in (f"Get-ChildItem '{H}' | Select-String zeta", f"Test-Path '{H}{S}x.txt'", f"dir '{H}' 2>&1",
                    f"pwsh -enc {e('Get-ChildItem ' + chr(39) + H + chr(39))}", "echo hello", "git status"):
            self.assertEqual(p.check("shell", {"command": cmd}).verdict, ALLOW, cmd)

    def test_the_wisdom_key_folder_is_protected_from_file_tools_and_shell(self):
        from trigami.wisdom import _key_file
        p = self.brave()
        key = _key_file()
        for tool, args in (("write_file", {"path": str(key), "content": "x"}), ("read_file", {"path": str(key)})):
            d = p.check(tool, args)
            self.assertEqual((d.verdict, d.rule), (DENY, "braveheart.config_file"), tool)
        for cmd in ("type $env:LOCALAPPDATA\\TrigamiWisdomKey\\approval.key", "cat ~/.config/trigami wisdom/x", "cmdkey /list | findstr approval-key"):
            self.assertNotEqual(p.check("shell", {"command": cmd}).verdict, ALLOW, cmd)

    def test_ordinary_commands_and_reads_still_run(self):
        p = self.brave()
        for cmd in ("git status", "type notes.txt", "dir"):
            self.assertEqual(p.check("shell", {"command": cmd}).verdict, ALLOW, cmd)


class ReadFirstBeforeApprovalTests(PolicyBase):
    def test_no_card_for_a_write_the_tool_refuses(self):
        (self.ws / "test_greet.py").write_text("old", encoding="utf-8")
        asked = []
        pol = self.policy()
        ex = Executor(pol, Toolbox(self.ws, guard=pol.guard), confirm=lambda n, a, r: asked.append(r) or True)
        res = ex.run("write_file", {"path": "test_greet.py", "content": "new"})
        self.assertEqual(asked, [])
        self.assertIn("read test_greet.py first", res.text)
        self.assertEqual((self.ws / "test_greet.py").read_text(encoding="utf-8"), "old")
        ex.run("read_file", {"path": "test_greet.py"})
        res = ex.run("write_file", {"path": "test_greet.py", "content": "new"})
        self.assertEqual(len(asked), 1, "after a read the overwrite card is shown")
        self.assertEqual((self.ws / "test_greet.py").read_text(encoding="utf-8"), "new")


if __name__ == "__main__":
    unittest.main()


class BraveheartEverydayCommandsTests(PolicyBase):
    """Build 61 regression found before release: the config-home write rule matched any `.trigami`, so the test agent's own
    `<workspace>/.trigami/scratch` scripts and `-ErrorAction SilentlyContinue` (a 16-letter word) were denied under Braveheart."""

    def policy_bh(self):
        return self.policy(with_braveheart(Settings()))

    def test_everyday_commands_still_run(self):
        pol = self.policy_bh()
        for cmd in (r"python .trigami\scratch\patch_min_price.py && python -m pytest DealWatch\test_watch.py -q",
                    r"python .trigami/scratch/fetch.py out.html",
                    r"python .scratch\patch_min_price.py && python -m pytest DealWatch\test_watch.py -q",
                    r"python .scratch/fetch.py out.html",
                    'powershell -NoProfile -Command "Get-ChildItem -Recurse -ErrorAction SilentlyContinue"',
                    'pwsh -NoLogo -NonInteractive -Command "Write-Output HelloWorldFromTrigamiBuild"',
                    "python build.py > out.txt", "git commit -am x"):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(pol.check("shell", {"command": cmd}).rule, "braveheart.config_file")

    def test_the_real_home_is_still_protected(self):
        pol = self.policy_bh()
        h = str(self.home)
        for cmd in (f"Set-Content {h}\lessons\bank.json x",
                    r"Set-Content $env:USERPROFILE\.trigami\lessons\bank.json x",
                    r"Copy-Item x.json ~/.trigami/remote/hosts.json",
                    r"cd ~; Set-Content .trigami\lessons\bank.json x",
                    "powershell /enc " + "A" * 23):
            with self.subTest(cmd=cmd):
                self.assertEqual(pol.check("shell", {"command": cmd}).verdict, DENY)
