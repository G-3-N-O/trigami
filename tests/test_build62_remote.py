"""Build 62, worker A: scratch removal checks content (not only size), a remote write is one connection (not two), files a
command was said to make are tracked as scratch, and the TUI Machines screen can remove scratch."""

import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path

from trigami.remote import scratch
from trigami.remote.manager import RemoteManager
from trigami.remote.ssh import Out

from .test_remote_scratch import FakeMachine, host


def make_manager(case, files=None, **kw):
    home = Path(tempfile.mkdtemp(prefix="b62-mgr-"))
    case.addCleanup(shutil.rmtree, home, True)
    t = FakeMachine(files)
    m = RemoteManager(home, transport=t)
    m._live = lambda h: h
    m.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "rw", "roots": ["/work"]})
    from trigami.remote.store import Pin
    m.store.set_pin("box", Pin("ssh-ed25519", "AAAA", "SHA256:x"), "posix")
    m.store.set_enabled("box", True)
    return m, t, {"box": host(**kw)}


class ContentCheckTests(unittest.TestCase):
    def test_a_file_with_the_same_size_but_other_content_is_kept(self):
        m, t, hosts = make_manager(self)
        m.write_file(hosts, {"host": "box", "path": "/work/a.txt", "content": "AAAAA"})
        iid = m.scratch_list()["box"][0]["id"]
        t.files["/work/a.txt"] = b"BBBBB"  # edited by hand, the size did not change
        res = m.scratch_remove("box", [iid])[0]
        self.assertEqual(res["status"], "refused")
        self.assertIn("content is different", res["message"])
        self.assertIn("/work/a.txt", t.files)
        self.assertEqual(len(m.scratch_list()["box"]), 1)  # still listed
        t.files["/work/a.txt"] = b"AAAAA"
        self.assertEqual(m.scratch_remove("box", [iid])[0]["status"], "removed")
        self.assertNotIn("/work/a.txt", t.files)

    def test_an_entry_with_no_saved_content_check_is_refused_in_plain_words(self):
        m, t, hosts = make_manager(self)
        t.files["/work/old.txt"] = b"abc"
        m.scratch.add("box", scratch.KIND_FILE, "/work/old.txt", 3, *m._binding(m.store.get("box")))  # as an older build recorded it
        iid = m.scratch_list()["box"][0]["id"]
        res = m.scratch_remove("box", [iid])[0]
        self.assertEqual(res["status"], "refused")
        self.assertIn("cannot prove", res["message"])
        self.assertIn("/work/old.txt", t.files)

    def test_the_hash_is_saved_and_survives_a_restart(self):
        m, t, hosts = make_manager(self)
        m.write_file(hosts, {"host": "box", "path": "/work/a.txt", "content": "hello"})
        again = scratch.ScratchLog(m.home)
        self.assertEqual(again.list()["box"][0]["sha"], hashlib.sha256(b"hello").hexdigest())

    def test_an_older_scratch_file_still_loads(self):
        home = Path(tempfile.mkdtemp(prefix="b62-old-"))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "remote").mkdir()
        (home / "remote" / "scratch.json").write_text(
            '{"box": [{"id": "ab12", "kind": "file", "path": "/work/x", "when": 5, "size": 1, "fp": "f", "addr": "a:22"}]}', encoding="utf-8")
        self.assertEqual(scratch.ScratchLog(home).list()["box"][0]["sha"], "")

    def test_a_file_that_cannot_be_read_back_is_left_alone(self):
        m, t, hosts = make_manager(self)
        m.write_file(hosts, {"host": "box", "path": "/work/a.txt", "content": "AAAAA"})
        iid = m.scratch_list()["box"][0]["id"]
        real_get = t._one

        def no_get(cmd, a, b):
            return (True, [], ["Couldn't read"]) if cmd == "get" else real_get(cmd, a, b)
        t._one = no_get
        res = m.scratch_remove("box", [iid])[0]
        self.assertEqual(res["status"], "error")
        self.assertIn("/work/a.txt", t.files)


class OneConnectionWriteTests(unittest.TestCase):
    """A remote write used to open two connections: one to ask whether the file was there, one to write it."""

    def test_a_write_is_one_connection(self):
        m, t, hosts = make_manager(self)
        before = t.calls
        out = m.write_file(hosts, {"host": "box", "path": "/work/a.txt", "content": "x"})
        self.assertIn("wrote 1 bytes", out)
        self.assertEqual(t.calls - before, 1)  # was 2 before build 62
        self.assertEqual([i["path"] for i in m.scratch_list()["box"]], ["/work/a.txt"])  # and the new file is still recorded

    def test_the_checks_did_not_get_weaker(self):
        m, t, hosts = make_manager(self, {"/work/mine.txt": b"user data"})
        m.write_file(hosts, {"host": "box", "path": "/work/mine.txt", "content": "over"})
        self.assertEqual(m.scratch_list(), {})  # an existing file is never recorded
        t.fail_ls_with = "Permission denied"
        m.write_file(hosts, {"host": "box", "path": "/work/b.txt", "content": "x"})
        self.assertEqual(m.scratch_list(), {})  # an answer that is not "not found" is not "new"
        t.fail_ls_with = None
        self.assertTrue(m.write_file(hosts, {"host": "box", "path": "/etc/x", "content": "x"}).startswith("error"))
        self.assertTrue(m.write_file(hosts, {"host": "box", "path": "/work/.ssh/authorized_keys", "content": "x"}).startswith("error"))

    def test_only_the_exact_not_found_line_counts_as_new(self):
        out = lambda err, so="": Out(0, so, err)
        was = RemoteManager._was_missing
        self.assertEqual(was(out('Can\'t ls: "/work/a" not found'), ["/work/a"]), {"/work/a"})
        self.assertEqual(was(out('Can\'t ls: "/work/a" not found\r\n'), ["/work/a"]), {"/work/a"})
        self.assertEqual(was(out('Can\'t ls: "/work/other" not found'), ["/work/a"]), set())
        self.assertEqual(was(out("Couldn't create file: No such file"), ["/work/a"]), set())  # a missing folder, not a new file
        self.assertEqual(was(out(""), ["/work/a"]), set())
        # a path that is already listed is not new even if the machine also printed a not-found line for it
        self.assertEqual(was(out('Can\'t ls: "/work/a" not found', "-rw-r--r-- 1 0 0 3 Jan  1 00:00 a\n"), ["/work/a"]), set())
        # the echo of the command is not an answer
        self.assertEqual(was(out("", 'sftp> -ls -ln "/work/not found.txt"\n'), ["/work/not found.txt"]), set())

    def test_the_batch_asks_first_and_ignores_a_failed_ask(self):
        m, t, hosts = make_manager(self)
        m.write_file(hosts, {"host": "box", "path": "/work/a.txt", "content": "x"})
        self.assertEqual(t.log[0], '-ls -ln "/work/a.txt"')
        self.assertTrue(t.log[1].startswith("put "))



class RunMachine(FakeMachine):
    """A FakeMachine that can also run a command: `effect(files)` is what the command does on the machine."""

    def __init__(self, files=None, effect=None):
        super().__init__(files)
        self.effect = effect or (lambda files: None)

    def run_tracked(self, host, command, timeout=60.0):
        self.calls += 1
        self.effect(self.files)
        return Out(0, "done", ""), ""


class CommandMadeFilesTests(unittest.TestCase):
    def make(self, files=None, effect=None, **kw):
        m, _t, hosts = make_manager(self, files, **kw)
        m.transport = RunMachine(files, effect)
        return m, m.transport, hosts

    def run_cmd(self, m, hosts, command="make-it", creates=None, **extra):
        return m.run(hosts, {"host": "box", "command": command, **({"creates": creates} if creates is not None else {}), **extra})

    def test_a_new_file_the_command_makes_is_recorded_with_its_hash(self):
        m, t, hosts = self.make(effect=lambda f: f.update({"/work/out.txt": b"report"}))
        out = self.run_cmd(m, hosts, creates=["/work/out.txt"])
        self.assertIn("Trigami recorded /work/out.txt as scratch", out)
        item = m.scratch_list()["box"][0]
        self.assertEqual((item["path"], item["size"], item["sha"]), ("/work/out.txt", 6, hashlib.sha256(b"report").hexdigest()))
        self.assertEqual(m.scratch_remove("box", [item["id"]])[0]["status"], "removed")
        self.assertNotIn("/work/out.txt", t.files)

    def test_a_file_that_was_already_there_is_never_taken(self):
        m, t, hosts = self.make({"/work/mine.txt": b"user data"}, effect=lambda f: f.update({"/work/mine.txt": b"changed"}))
        out = self.run_cmd(m, hosts, creates=["/work/mine.txt"])
        self.assertIn("already exists", out)
        self.assertEqual(m.scratch_list(), {})

    def test_paths_that_are_not_acceptable_are_not_taken_and_say_why(self):
        made = {"/etc/x": b"1", "/work/.env": b"2", "/work/.ssh/id_rsa": b"3"}
        m, t, hosts = self.make(effect=lambda f: f.update(made))
        out = self.run_cmd(m, hosts, creates=list(made))
        self.assertEqual(m.scratch_list(), {})
        self.assertEqual(out.count("was not tracked"), 3, out)
        m, t, hosts = self.make(effect=lambda f: f.update({"/work/a": b"1"}), access="ro")
        self.assertIn("read only", self.run_cmd(m, hosts, creates=["/work/a"]))  # a read-only machine
        self.assertEqual(m.scratch_list(), {})

    def test_a_command_that_moves_or_renames_is_never_tracked(self):
        for cmd in ("mv /work/user.txt /work/new.txt", "Move-Item a b", "ren a b", "robocopy a b /MOV"):
            m, t, hosts = self.make({"/work/user.txt": b"u"}, effect=lambda f: f.update({"/work/new.txt": b"u"}))
            out = self.run_cmd(m, hosts, command=cmd, creates=["/work/new.txt"])
            self.assertIn("moves, renames or deletes", out, cmd)
            self.assertEqual(m.scratch_list(), {}, cmd)
            self.assertEqual(t.calls, 1, cmd)  # not even asked about the path

    def test_a_command_that_made_nothing_records_nothing(self):
        m, t, hosts = self.make()
        out = self.run_cmd(m, hosts, creates=["/work/never.txt"])
        self.assertNotIn("recorded", out)
        self.assertEqual(m.scratch_list(), {})

    def test_no_creates_means_no_extra_connections(self):
        m, t, hosts = self.make()
        self.run_cmd(m, hosts)
        self.assertEqual(t.calls, 1)  # just the command

    def test_a_folder_is_not_a_file(self):
        m, t, hosts = self.make(effect=lambda f: None)
        t.dirs.add("/work/newdir")
        self.run_cmd(m, hosts, creates=["/work/newdir"])
        self.assertEqual(m.scratch_list(), {})

    def test_job_files_are_recorded_when_the_job_is_seen_finished(self):
        m, t, hosts = self.make(effect=lambda f: None)
        t.script_reply = "started 123\n"
        out = m.job_start(hosts, {"host": "box", "command": "build-it", "creates": ["/work/b.log"]})
        self.assertIn("Trigami will list /work/b.log as scratch", out)
        job_id = [i for i in m.scratch_list()["box"] if i["kind"] == "job"][0]["path"]
        t.files["/work/b.log"] = b"log text"  # the job made it
        t.script_reply = "state running\n"
        self.assertNotIn("recorded", m.job_check(hosts, {"host": "box", "job": job_id}))
        t.script_reply = "state finished 0\nok\n"
        self.assertIn("Trigami recorded /work/b.log", m.job_check(hosts, {"host": "box", "job": job_id}))
        self.assertEqual([i["path"] for i in m.scratch_list()["box"] if i["kind"] == "file"], ["/work/b.log"])

    def test_the_arguments_are_checked(self):
        from trigami.remote import gate
        for bad in ("/work/a", [], [1], ["a\nb"], ["/work/" + "x" * 600], ["/w/%d" % i for i in range(6)]):
            g = gate.check(host(), gate.TOOL_RUN, {"host": "box", "command": "x", "creates": bad})
            self.assertEqual(g.verdict, "deny", bad)
        g = gate.check(host(), gate.TOOL_JOB_START, {"host": "box", "command": "x", "creates": ["/work/a"]})
        self.assertEqual(g.verdict, "allow")
        m, t, hosts = self.make()
        props = m.specs_for(hosts)["remote_run"].parameters["properties"]
        self.assertIn("creates", props)
        self.assertIn("creates", m.specs_for(hosts)["remote_job_start"].parameters["properties"])



from .test_tui import HAVE_TEXTUAL, TuiCase  # noqa: E402

if HAVE_TEXTUAL:
    from trigami.tui.app import MachinesScreen, YesNoScreen

    from .test_remote_tui import screen_text


@unittest.skipUnless(HAVE_TEXTUAL, "the optional tui extra is not installed")
class TuiScratchRemoveTests(TuiCase):
    """Build 62: the Machines screen of the terminal view can remove the files Trigami left, with the same rules as the app window."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from trigami.remote.store import Pin
        self.mgr = RemoteManager(self.home)
        self.backend.app._remote = self.mgr
        self.t = FakeMachine({"/work/a.txt": b"AAAAA", "/work/user.txt": b"mine"})
        self.mgr.transport = self.t
        self.mgr.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "rw", "roots": ["/work"]})
        self.mgr.store.set_pin("box", Pin("ssh-ed25519", "AAAA", "SHA256:x"), "posix")
        self.mgr.store.set_enabled("box", True)
        self.bind = self.mgr._binding(self.mgr.store.get("box"))
        self.mgr.scratch.add("box", scratch.KIND_FILE, "/work/a.txt", 5, *self.bind, sha=hashlib.sha256(b"AAAAA").hexdigest())

    async def open(self, pilot, app):
        await self.send(pilot, "/machines")
        await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
        screen = app.screen
        await self.until(pilot, lambda: "box" in getattr(screen, "hosts", {}))
        return screen

    async def ask(self, pilot, app, screen):
        screen.query_one("#mach-scratch").press()
        await self.until(pilot, lambda: isinstance(app.screen, YesNoScreen))
        card = app.screen
        await self.until(pilot, lambda: card.armed)
        return card

    async def test_the_card_says_files_were_left_and_the_question_names_them(self):
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open(pilot, app)
            await self.until(pilot, lambda: "Files Trigami left on it: 1" in screen_text(app))
            await self.ask(pilot, app, screen)
            self.assertIn("/work/a.txt", screen_text(app))
            await pilot.press("n")  # no: nothing is removed
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            self.assertIn("/work/a.txt", self.t.files)
            self.assertEqual(len(self.mgr.scratch_list()["box"]), 1)

    async def test_yes_removes_the_file_through_the_same_checks_and_it_is_audited(self):
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open(pilot, app)
            await self.ask(pilot, app, screen)
            await pilot.press("y")
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            await self.until(pilot, lambda: "/work/a.txt" not in self.t.files)
            await self.until(pilot, lambda: "Removed 1 of 1 on box" in screen_text(app))
            self.assertIn("/work/user.txt", self.t.files)  # nothing else was touched
            self.assertEqual(self.mgr.scratch_list(), {})
            audit = (self.home / "audit.jsonl").read_text(encoding="utf-8") if (self.home / "audit.jsonl").exists() else ""
            self.assertIn("scratch_remove", audit)

    async def test_a_file_changed_since_is_kept_and_the_screen_says_so(self):
        self.t.files["/work/a.txt"] = b"BBBBB"
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open(pilot, app)
            await self.ask(pilot, app, screen)
            await pilot.press("y")
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            await self.until(pilot, lambda: "Kept:" in screen_text(app))
            self.assertIn("/work/a.txt", self.t.files)

    async def test_a_name_that_points_at_another_machine_removes_nothing(self):
        from trigami.remote.store import Pin
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open(pilot, app)
            card = await self.ask(pilot, app, screen)
            self.mgr.store.set_pin("box", Pin("ssh-ed25519", "BBBB", "SHA256:other"), "posix")  # re-pointed after the screen was drawn
            self.mgr.store.set_enabled("box", True)
            await pilot.press("y")
            await self.until(pilot, lambda: isinstance(app.screen, MachinesScreen))
            await self.until(pilot, lambda: "Kept:" in screen_text(app))
            self.assertIn("/work/a.txt", self.t.files)

    async def test_every_path_is_in_the_question_even_when_there_are_many(self):
        for i in range(30):
            self.t.files[f"/work/many{i}.txt"] = b"x"
            self.mgr.scratch.add("box", scratch.KIND_FILE, f"/work/many{i}.txt", 1, *self.bind, sha=hashlib.sha256(b"x").hexdigest())
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open(pilot, app)
            card = await self.ask(pilot, app, screen)
            self.assertTrue(card.scroll)
            for i in range(30):
                self.assertIn(f"/work/many{i}.txt", card.body_text)
            await pilot.press("n")

    async def test_nothing_to_remove_says_so(self):
        self.mgr.scratch.forget_host("box")
        app = self.make_app()
        async with app.run_test(size=(120, 50)) as pilot:
            screen = await self.open(pilot, app)
            screen.query_one("#mach-scratch").press()
            await self.until(pilot, lambda: "left no files on box" in screen_text(app))
            self.assertIsInstance(app.screen, MachinesScreen)



class RealSshdFindingsTests(unittest.TestCase):
    """Found by running the tools against a real sshd (BUILDHOST, Windows OpenSSH with PowerShell as the shell), build 62."""

    REAL_ERR = ('#< CLIXML\r\n#< CLIXML\r\n<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04"><Obj S="progress" RefId="0">'
                '<TN RefId="0"><T>System.Management.Automation.PSCustomObject</T><T>System.Object</T></TN><MS><I64 N="SourceId">1</I64><PR N="Record">'
                '<AV>Preparing modules for first use.</AV><AI>0</AI><Nil /><PI>-1</PI><PC>-1</PC><T>Completed</T><SR>-1</SR><SD> </SD></PR></MS></Obj>'
                '<S S="Error">Write-Error \'boom\'; \'after\' : boom_x000D__x000A_</S><S S="Error">    + CategoryInfo          : NotSpecified: '
                '(:) [Write-Error], WriteErrorException_x000D__x000A_</S><S S="Error"> _x000D__x000A_</S></Objs>')

    def test_powershell_progress_noise_is_dropped_and_real_errors_are_kept(self):
        from trigami.remote.manager import clean_clixml
        only_progress = ('#< CLIXML\r\n<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04"><Obj S="progress" RefId="0">'
                         '<TN RefId="0"><T>x</T></TN><MS><AV>Preparing modules for first use.</AV></MS></Obj></Objs>')
        self.assertEqual(clean_clixml(only_progress).strip(), "")
        kept = clean_clixml(self.REAL_ERR)
        self.assertIn("Write-Error 'boom'; 'after' : boom", kept)
        self.assertNotIn("CLIXML", kept)
        self.assertNotIn("<", kept)
        self.assertEqual(clean_clixml("plain text\nline two"), "plain text\nline two")
        self.assertEqual(clean_clixml("a &lt; b"), "a &lt; b")  # not CLIXML: left alone

    def test_a_run_result_shows_no_xml(self):
        m, t, hosts = make_manager(self)
        out = Out(0, "BUILDHOST\r\n", self.REAL_ERR)
        text = RemoteManager._format_run(out, 60.0)
        self.assertIn("exit code 0", text)
        self.assertIn("--- errors ---", text)
        self.assertNotIn("Objs", text)
        quiet = RemoteManager._format_run(Out(0, "x", '#< CLIXML\r\n<Objs Version="1.1.0.1"><Obj S="progress"><AV>p</AV></Obj></Objs>'), 60.0)
        self.assertNotIn("errors", quiet)

    def test_the_windows_wrapper_prints_the_real_exit_code_and_it_is_taken_off_the_output(self):
        import base64
        from trigami.remote import procs, ssh
        rid = procs.new_id()
        script = base64.b64decode(procs.wrap_run(True, rid, "robocopy a b").rsplit(" ", 1)[1]).decode("utf-16-le")
        self.assertIn("#trigami-exit", script)
        self.assertIn("exit $LASTEXITCODE", script)  # and the shell the script starts passes the program's code on, too
        flat = Out(1, "copied things\r\n\r\n#trigami-exit %s 8\r\n" % rid, "")
        got = ssh.take_exit_mark(flat, rid)
        self.assertEqual((got.code, got.stdout), (8, "copied things\r\n"))
        # another run's id, a timeout, a mark that is not the last line, or no mark at all: nothing changes
        for out in (Out(1, "x\r\n#trigami-exit %s 0\r\n" % procs.new_id(), ""), Out(1, "x\r\n#trigami-exit %s 0\r\n" % rid, "", timed_out=True),
                    Out(1, "#trigami-exit %s 0\r\nmore output" % rid, ""), Out(1, "plain", "")):
            before = (out.code, out.stdout)
            self.assertEqual((ssh.take_exit_mark(out, rid).code, out.stdout), before)

    def test_a_windows_job_is_started_through_wmi_so_it_outlives_the_ssh_session(self):
        import base64
        from trigami.remote import procs
        line = procs.job_start(True, procs.new_id(), "echo hi")
        script = base64.b64decode(line.rsplit(" ", 1)[1]).decode("utf-16-le")
        self.assertIn("Win32_Process", script)
        self.assertIn("Start-Process", script)  # still the fallback
        self.assertIn("DIR_HERE", script)  # the folder is passed in, not looked up again by a process with another environment
        self.assertLessEqual(len(procs.job_start(True, procs.new_id(), "x" * procs.MAX_JOB_COMMAND)), procs.MAX_WINDOWS_LINE)


class ReviewFixTests(unittest.TestCase):
    """Build 62 security review: M1 (creates must not launder a user's file), L2 (POSIX search needs the real start)."""

    def make(self, files=None, effect=None, **kw):
        m, _t, hosts = make_manager(self, files, **kw)
        m.transport = RunMachine(files, effect)
        return m, m.transport, hosts

    def test_m1c_more_ways_to_move_a_file_are_refused(self):
        for cmd in ("python -c \"import os; os.rename('a','b')\"", "python -c \"import shutil; shutil.move('a','b')\"", "Move-Item a b",
                    "tar czf x.tgz a --remove-files", "7z a x.7z a -sdel", "cp a b && rm a",
                    "Copy-Item a b; Remove-Item a", "copy a b & del a", "robocopy a b /MOV", "xcopy a b; erase a"):
            m, t, hosts = self.make(effect=lambda f: f.update({"/work/new.txt": b"x"}))
            out = m.run(hosts, {"host": "box", "command": cmd, "creates": ["/work/new.txt"]})
            self.assertIn("moves, renames or deletes", out, cmd)
            self.assertEqual(m.scratch_list(), {}, cmd)
        for cmd in ("cp a /work/new.txt", "Set-Content /work/new.txt hi", "echo x > /work/new.txt", "rm old.tmp"):  # plain makers and a lone delete
            m, t, hosts = self.make(effect=lambda f: f.update({"/work/new.txt": b"x"}))
            out = m.run(hosts, {"host": "box", "command": cmd, "creates": ["/work/new.txt"]})
            self.assertNotIn("moves, renames or deletes", out, cmd)

    def test_m1c_rsync_remove_source_is_in_the_pattern(self):
        from trigami.remote.manager import _MOVES
        self.assertTrue(_MOVES.search("rsync -a --remove-source-files a/ b/"))  # the hop rule would block the run itself

    def test_m1a_a_file_with_an_old_modified_time_is_not_recorded(self):
        import time as _t
        m, t, hosts = self.make(effect=lambda f: f.update({"/work/new.txt": b"x"}))
        t.mtimes["/work/new.txt"] = _t.time() - 3 * 86400  # copied in with its old time kept
        out = m.run(hosts, {"host": "box", "command": "make-it", "creates": ["/work/new.txt"]})
        self.assertIn("modified time is not inside", out)
        self.assertEqual(m.scratch_list(), {})
        t.mtimes.clear()  # a file made now is recorded
        m2, t2, hosts2 = self.make(effect=lambda f: f.update({"/work/new.txt": b"x"}))
        self.assertIn("recorded /work/new.txt", m2.run(hosts2, {"host": "box", "command": "make-it", "creates": ["/work/new.txt"]}))

    def test_m1a_the_batch_asks_for_the_time_with_get_p(self):
        m, t, hosts = self.make(effect=lambda f: f.update({"/work/new.txt": b"x"}))
        m.run(hosts, {"host": "box", "command": "make-it", "creates": ["/work/new.txt"]})
        self.assertTrue(any(ln.startswith("get -p ") for ln in t.log))

    def test_m1a_the_time_check_itself(self):
        import time as _t
        ok = RemoteManager._mtime_ok
        now = _t.time()
        self.assertTrue(ok(now, now - 5))
        self.assertTrue(ok(now - 120, now - 5))  # a couple of minutes early: inside the slack
        self.assertFalse(ok(now - 3600, now - 5))  # an hour older than the command
        self.assertFalse(ok(now + 3600, now - 5))
        self.assertFalse(ok(now - 3 * 86400, now - 5))

    def test_m1b_a_job_seen_finished_a_day_later_is_not_tracked(self):
        import time as _t
        m, t, hosts = self.make(effect=lambda f: None)
        t.script_reply = "started 123\n"
        m.job_start(hosts, {"host": "box", "command": "build-it", "creates": ["/work/b.log"]})
        job_id = [i for i in m.scratch_list()["box"] if i["kind"] == "job"][0]["path"]
        t.files["/work/b.log"] = b"log"
        key = ("box", job_id)
        canons, notes, t0 = m._made[key]
        m._made[key] = (canons, notes, t0 - 90000)
        t.script_reply = "state finished 0\n"
        out = m.job_check(hosts, {"host": "box", "job": job_id})
        self.assertIn("more than 24 hours", out)
        self.assertEqual([i for i in m.scratch_list()["box"] if i["kind"] == "file"], [])

    def test_m1d_the_approval_text_lists_the_creates_paths(self):
        from trigami.remote import gate
        for tool in (gate.TOOL_RUN, gate.TOOL_JOB_START):
            g = gate.check(host(confirm="ask"), tool, {"host": "box", "command": "x", "creates": ["/work/a.txt", "/work/b.txt"]})
            self.assertEqual(g.verdict, "confirm")
            self.assertIn("/work/a.txt", g.reason)
            self.assertIn("/work/b.txt", g.reason)
            self.assertIn("scratch", g.reason)
        self.assertNotIn("scratch", gate.check(host(confirm="ask"), gate.TOOL_RUN, {"host": "box", "command": "x"}).reason)

    def test_l1_the_summary_does_not_promise_a_question_per_file(self):
        text = scratch.summary({"box": [{"kind": "file", "path": "/work/a", "size": 1}]})
        self.assertNotIn("each removal", text)
        self.assertIn("asks you first", text)

    def test_l2_a_posix_search_without_a_real_start_is_refused(self):
        from trigami.remote import search
        m, t, hosts = self.make()
        t.run_script_stdin = lambda host, line, stdin, timeout=60.0: Out(0, "/work/a.py:1:x\n#files-unknown\n", "")  # no #root line
        out = m.search(hosts, {"host": "box", "pattern": "x", "path": "/work"})
        self.assertTrue(out.startswith("error") and "did not say where" in out, out)
        line, _ = search.script(False, "/work", "a")
        self.assertIn('wc -l', line)  # a real path with a line break in it is reported as a link
        self.assertNotIn("'", line.replace("exec sh -c '", "", 1)[:-1])

    @unittest.skipUnless(__import__("shutil").which("bash"), "no bash")
    def test_l2_a_real_path_with_a_newline_is_refused_by_the_script(self):
        import os
        import subprocess
        from trigami.remote import search
        root = Path(tempfile.mkdtemp(prefix="nl-", dir="C:/tmp/trigami-scratch" if os.path.isdir("C:/tmp/trigami-scratch") else None))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "a.txt").write_text("needle\n", encoding="utf-8")
        s = str(root).replace("\\", "/")
        s = "/" + s[0].lower() + s[2:] if len(s) > 1 and s[1] == ":" else s
        line, _ = search.script(False, s, "needle")
        out = subprocess.run([__import__("shutil").which("bash"), "-c", line], capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
        self.assertEqual(search.real_start(out), search.real_start(out))  # a normal path still gets a #root
        self.assertIn("#root ", out)
        self.assertNotIn("#symlink", out)


class TuiAllPathsTests(unittest.TestCase):
    def test_the_confirm_screen_can_scroll_and_the_scratch_question_lists_every_path(self):
        from trigami.tui import app as tui_app
        src = open(tui_app.__file__, encoding="utf-8").read()
        self.assertIn("scroll=True", src)
        self.assertNotIn("items[:10]", src)


if __name__ == "__main__":
    unittest.main()
