"""Build 61, item 7e: the files Trigami wrote on a network machine and left there are listed, and removed only after the user
confirms, and only if Trigami itself created them (the file did not exist before its write)."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from trigami.remote import gate, procs, scratch
from trigami.remote.manager import RemoteManager
from trigami.remote.ssh import Out
from trigami.remote.store import Host, Pin

from .load_helpers import run_until
from .test_remote_ui import RemoteGuiCase

WIN = sys.platform == "win32"
BASH = shutil.which("bash")


def host(**kw):
    base = dict(name="box", address="10.0.0.5", account="claude", os="posix", access="rw", confirm="allow", enabled=True,
                roots=["/work"], pin=Pin("ssh-ed25519", "AAAA", "SHA256:x"))
    base.update(kw)
    return Host(**base)


class FakeMachine:
    """A tiny sftp: files by canonical path. `ls -ln`, `put`, `get`, `cp`, `chmod 600` and `rm` in batches, a leading "-" ignoring a failure the way
    the real client does, and the messages of the real client (errors on stderr, `sftp> command` echoes on stdout)."""

    def __init__(self, files=None):
        self.files = dict(files or {})
        self.dirs = {"/work", "/work/sub"}
        self.log = []
        self.calls = 0  # connections made (one per sftp batch or script): the round trips
        self.scripts = []
        self.script_reply = "removed 3\n"
        self.fail_ls_with = None
        self.private = set()  # files closed to everyone else with `chmod 600`
        self.mtimes = {}  # path -> modified time (epoch) that `get -p` carries; now when not set

    def _one(self, cmd, a, b):
        """(failed, stdout lines, stderr lines) of one sftp command."""
        if cmd == "ls -ln":
            if self.fail_ls_with:
                return True, [], [self.fail_ls_with]
            if b in self.dirs:
                return False, [f"drwxr-xr-x 2 0 0 0 Jan  1 00:00 {b.rsplit('/', 1)[-1]}"], []
            if b not in self.files:
                return True, [], [f'Can\'t ls: "{b}" not found']
            return False, [f"-rw-r--r-- 1 0 0 {len(self.files[b])} {time.strftime("%b %d %H:%M")} {b.rsplit('/', 1)[-1]}"], []
        if cmd == "put":
            self.files[b] = Path(a).read_bytes()
            return False, [], []
        if cmd == "cp":  # the machine copies a file onto another itself (OpenSSH 9.0 and later)
            self.files[b] = self.files[a]
            return False, [], []
        if cmd == "chmod 600":
            self.private.add(b)
            return False, [], []
        if cmd.startswith("get"):
            if a not in self.files:
                return True, [], [f'File "{a}" not found.']
            Path(b).write_bytes(self.files[a])
            if cmd == "get -p":  # keep the time, as the real client does
                when = self.mtimes.get(a, time.time())
                os.utime(b, (when, when))
            return False, [], []
        if b in self.dirs:
            return True, [], [f'Couldn\'t remove file: "{b}": Failure']
        if b not in self.files:
            return True, [], [f'Couldn\'t remove file: "{b}": No such file']
        del self.files[b]
        return False, [], []

    def sftp(self, host, lines, timeout=60.0, watch=None, finish=False):
        self.calls += 1
        out, err = [], []
        for raw in lines:
            self.log.append(raw)
            ignore = raw.startswith("-")
            m = re.match(r'(ls -ln|put|rm|cp|chmod 600|get(?: -p)?) (?:"([^"]*)" )?"([^"]*)"$', raw[1:] if ignore else raw)
            failed, o, e = self._one(m.group(1), m.group(2), m.group(3))
            out += [f"sftp> {raw}"] + o
            err += e
            if failed and not ignore:
                return Out(1, "\n".join(out) + "\n", "\n".join(err))
        return Out(0, "\n".join(out) + "\n", "\n".join(err))

    def run_script(self, host, line, timeout=60.0):
        self.calls += 1
        self.scripts.append(line)
        return Out(0, self.script_reply, "")

    def kill_all(self):
        return 0

    def close(self):
        pass


class ManagerTests(unittest.TestCase):
    def make(self, files=None, **kw):
        self.home = Path(tempfile.mkdtemp(prefix="scratch-mgr-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.t = FakeMachine(files)
        self.m = RemoteManager(self.home, transport=self.t)
        self.m._live = lambda h: h
        self.m.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "rw",
                                 "roots": ["/work"]})
        self.m.store.set_pin("box", Pin("ssh-ed25519", "AAAA", "SHA256:x"), "posix")
        self.m.store.set_enabled("box", True)
        self.hosts = {"box": host(**kw)}
        return self.m

    def write(self, path, content="x"):
        return self.m.write_file(self.hosts, {"host": "box", "path": path, "content": content})

    def items(self):
        return self.m.scratch_list().get("box", [])

    def test_a_new_file_is_recorded_and_an_existing_one_is_not(self):
        self.make({"/work/mine.txt": b"user data"})
        self.assertIn("wrote", self.write("/work/_backup.ps1", "abc"))
        self.assertIn("wrote", self.write("/work/mine.txt", "overwritten by the model"))
        paths = [i["path"] for i in self.items()]
        self.assertEqual(paths, ["/work/_backup.ps1"])
        self.assertEqual(self.items()[0]["size"], 3)

    def test_when_the_machine_cannot_say_nothing_is_recorded(self):
        self.make()
        self.t.fail_ls_with = "Permission denied"
        self.write("/work/a.txt")
        self.assertEqual(self.items(), [])

    def test_writing_a_recorded_file_again_keeps_one_entry(self):
        self.make()
        self.write("/work/a.txt", "1")
        self.write("/work/a.txt", "22")
        self.assertEqual([(i["path"], i["size"]) for i in self.items()], [("/work/a.txt", 2)])

    def test_the_list_survives_a_restart(self):
        self.make()
        self.write("/work/a.txt")
        again = scratch.ScratchLog(self.home)
        self.assertEqual([i["path"] for i in again.list()["box"]], ["/work/a.txt"])

    def test_remove_deletes_only_listed_files(self):
        self.make({"/work/user.txt": b"keep"})
        self.write("/work/a.txt")
        iid = self.items()[0]["id"]
        res = self.m.scratch_remove("box", [iid, "deadbeef"])
        self.assertEqual([r["status"] for r in res], ["removed", "refused"])
        self.assertNotIn("/work/a.txt", self.t.files)
        self.assertIn("/work/user.txt", self.t.files)
        self.assertEqual(self.items(), [])
        # a path the model never wrote cannot be named: only ids from the list count
        self.assertEqual(self.m.scratch_remove("box", ["/work/user.txt"])[0]["status"], "refused")
        self.assertIn("/work/user.txt", self.t.files)

    def test_remove_rechecks_folders_access_and_kind(self):
        self.make()
        self.write("/work/a.txt")
        iid = self.items()[0]["id"]
        self.m.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "ro", "roots": ["/work"]})
        self.assertEqual(self.m.scratch_remove("box", [iid])[0]["status"], "refused")  # read only now
        self.m.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "rw", "roots": ["/other"]})
        self.assertEqual(self.m.scratch_remove("box", [iid])[0]["status"], "refused")  # folder no longer allowed
        self.assertIn("/work/a.txt", self.t.files)
        self.m.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "rw", "roots": ["/work"]})
        del self.t.files["/work/a.txt"]
        self.t.dirs.add("/work/a.txt")  # now a folder: left alone
        self.assertEqual(self.m.scratch_remove("box", [iid])[0]["status"], "refused")
        self.t.dirs.discard("/work/a.txt")
        self.assertEqual(self.m.scratch_remove("box", [iid])[0]["status"], "gone")  # already gone: the entry is dropped
        self.assertEqual(self.items(), [])

    def test_the_item_is_tied_to_the_machine_not_the_name(self):
        self.make()
        self.write("/work/a.txt")
        iid = self.items()[0]["id"]
        put = {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "rw", "roots": ["/work"]}
        self.m.store.put("box", {**put, "address": "10.9.9.9"})  # the name now points somewhere else
        self.assertEqual(self.m.scratch_remove("box", [iid])[0]["status"], "refused")
        self.assertIn("/work/a.txt", self.t.files)
        self.m.store.put("box", put)
        self.m.store.set_pin("box", Pin("ssh-ed25519", "BBBB", "SHA256:other"), "posix")  # a different key accepted for the same name
        self.m.store.set_enabled("box", True)
        res = self.m.scratch_remove("box", [iid])[0]
        self.assertEqual(res["status"], "refused")
        self.assertIn("different machine", res["message"])
        self.assertIn("/work/a.txt", self.t.files)
        self.assertEqual(len(self.items()), 1)  # still listed

    def test_an_item_from_before_the_binding_existed_is_not_removed(self):
        self.make()
        self.write("/work/a.txt")
        self.m.scratch.add("box", scratch.KIND_FILE, "/work/old.txt", 3)  # no fingerprint or address recorded
        self.t.files["/work/old.txt"] = b"abc"
        old = [i for i in self.items() if i["path"] == "/work/old.txt"][0]
        self.assertEqual(self.m.scratch_remove("box", [old["id"]])[0]["status"], "refused")
        self.assertIn("/work/old.txt", self.t.files)

    def test_a_file_changed_since_the_write_is_left_alone(self):
        self.make()
        self.write("/work/a.txt", "12345")
        iid = self.items()[0]["id"]
        self.t.files["/work/a.txt"] = b"the user edited this by hand"
        res = self.m.scratch_remove("box", [iid])[0]
        self.assertEqual(res["status"], "refused")
        self.assertIn("changed since", res["message"])
        self.assertIn("/work/a.txt", self.t.files)
        self.t.files["/work/a.txt"] = b"12345"  # same size again: removed
        self.assertEqual(self.m.scratch_remove("box", [iid])[0]["status"], "removed")

    def test_a_machine_that_is_off_removes_nothing(self):
        self.make()
        self.write("/work/a.txt")
        self.m.store.set_enabled("box", False)
        self.assertEqual(self.m.scratch_remove("box", [self.items()[0]["id"]])[0]["status"], "refused")
        self.assertIn("/work/a.txt", self.t.files)

    def test_job_files_are_recorded_and_removed_when_the_job_is_over(self):
        self.make()
        self.t.script_reply = "started 123\n"
        self.assertIn("started", self.m.job_start(self.hosts, {"host": "box", "command": "echo hi"}))
        job = self.items()[0]
        self.assertEqual(job["kind"], "job")
        self.assertEqual(self.m.scratch_remove("box", [job["id"]])[0]["status"], "refused")  # still listed as running
        self.m._jobs = {}
        self.t.script_reply = "busy\n"
        self.assertEqual(self.m.scratch_remove("box", [job["id"]])[0]["status"], "refused")
        self.t.script_reply = "removed 3\n"
        self.assertEqual(self.m.scratch_remove("box", [job["id"]])[0]["status"], "removed")
        self.assertEqual(self.items(), [])
        self.assertIn(job["path"], self.t.scripts[-1] if procs.RID_RE.fullmatch(job["path"]) else "")  # posix: the id is in the line in clear

    def test_summary_names_the_files_and_the_limits(self):
        self.make()
        self.write("/work/a.ps1", "abc")
        text = self.m.scratch_summary()
        self.assertIn("/work/a.ps1", text)
        self.assertIn("Machines screen", text)
        self.assertIn("command made", text)
        self.assertEqual(self.m.scratch_summary(since=int(time.time()) + 100), "")
        self.assertEqual(scratch.summary({}), "")

    def test_no_model_tool_removes_anything(self):
        self.make()
        specs = self.m.specs_for(self.hosts)
        self.assertFalse([n for n in specs if "remove" in n or "delete" in n or "scratch" in n])
        self.assertFalse([n for n in gate.REMOTE_TOOLS if "remove" in n or "delete" in n or "scratch" in n])


class ScratchLogTests(unittest.TestCase):
    def test_cap_and_bad_file(self):
        home = Path(tempfile.mkdtemp(prefix="scratch-log-"))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "remote").mkdir()
        (home / "remote" / "scratch.json").write_text("{not json", encoding="utf-8")
        log = scratch.ScratchLog(home)
        for i in range(scratch.MAX_ITEMS_PER_HOST + 5):
            log.add("box", scratch.KIND_FILE, f"/work/f{i}", i)
        self.assertEqual(len(log.list()["box"]), scratch.MAX_ITEMS_PER_HOST)
        (home / "remote" / "scratch.json").write_text('{"box": [{"id": "x", "kind": "evil", "path": "/etc/passwd", "when": 1, "size": 1}]}', encoding="utf-8")
        self.assertEqual(scratch.ScratchLog(home).list(), {})  # an entry of an unknown kind is ignored


class JobCleanScriptTests(unittest.TestCase):
    @unittest.skipUnless(BASH, "no bash")
    def test_posix_line_parses_and_carries_only_the_id(self):
        rid = procs.new_id()
        line = procs.job_clean(False, rid)
        self.assertEqual(subprocess.run([BASH, "-n"], input=line, capture_output=True, text=True).returncode, 0)
        self.assertRaises(ValueError, procs.job_clean, False, "x; rm -rf /")
        self.assertEqual(procs.parse_clean("busy\n"), "busy")
        self.assertEqual(procs.parse_clean("noise\nremoved 4\n"), "removed 4")
        self.assertEqual(procs.parse_clean("removed 4; rm"), "")

    @unittest.skipUnless(WIN, "Windows only")
    def test_windows_script_removes_a_finished_jobs_files_and_not_a_running_ones(self):
        d = Path(os.environ["TEMP"]) / "trigami-jobs"
        rid, rid2 = procs.new_id(), procs.new_id()
        other = d / "someone-elses-file.txt"
        self.addCleanup(lambda: [(d / f"{r}.{e}").unlink(missing_ok=True) for r in (rid, rid2) for e in ("out", "err", "code", "pid")])
        self.addCleanup(other.unlink, True)
        run_until(procs.job_start(True, rid, "echo hi"), lambda r: "started" in r.stdout, capture_output=True, text=True, timeout=120)
        end = time.time() + 150  # under load PowerShell needs a long time to start
        while time.time() < end and not (d / f"{rid}.code").exists():
            time.sleep(0.5)
        self.assertTrue((d / f"{rid}.code").exists(), "the finished job never wrote its exit code")
        other.write_text("keep", encoding="utf-8")
        res = run_until(procs.job_clean(True, rid), lambda r: procs.parse_clean(r.stdout) != "", capture_output=True, text=True, timeout=120)
        self.assertTrue(procs.parse_clean(res.stdout).startswith("removed"), res.stdout + res.stderr)
        self.assertFalse(list(d.glob(f"{rid}.*")))
        self.assertTrue(other.exists())
        run_until(procs.job_start(True, rid2, "ping -n 90 127.0.0.1"), lambda r: "started" in r.stdout, capture_output=True, text=True, timeout=120)
        end = time.time() + 150  # the running job must have written its process file before the clean script can see it as busy
        while time.time() < end and not (d / f"{rid2}.pid").exists():
            time.sleep(0.5)
        self.assertTrue((d / f"{rid2}.pid").exists(), "the running job never wrote its process file")
        time.sleep(1)
        res = run_until(procs.job_clean(True, rid2), lambda r: procs.parse_clean(r.stdout) != "", capture_output=True, text=True, timeout=120)
        self.assertEqual(procs.parse_clean(res.stdout), "busy", res.stdout + res.stderr)
        subprocess.run(procs.job_stop(True, rid2), capture_output=True, text=True, timeout=120)


class ApiTests(RemoteGuiCase):
    def setUp(self):
        super().setUp()
        self.m = self.inst.app._remote
        self.t = FakeMachine()
        self.m.transport = self.t
        self.m.store.put("box", {"address": "10.0.0.5", "account": "claude", "auth": "agent", "os": "posix", "access": "rw",
                                 "roots": ["/work"]})
        self.m.store.set_pin("box", Pin("ssh-ed25519", "AAAA", "SHA256:x"), "posix")
        self.m.store.set_enabled("box", True)
        self.m.scratch.add("box", scratch.KIND_FILE, "/work/a.ps1", 5, *self.m._binding(self.m.store.get("box")), sha=hashlib.sha256(b"12345").hexdigest())
        self.t.files["/work/a.ps1"] = b"12345"
        self.iid = self.m.scratch_list()["box"][0]["id"]

    def test_listed_on_the_card_and_in_the_scratch_route(self):
        status, _h, body = self.c.get("/api/remote")
        self.assertEqual(body["hosts"][0]["scratch"][0]["path"], "/work/a.ps1")
        status, _h, body = self.c.get("/api/remote/scratch")
        self.assertEqual(status, 200)
        self.assertIn("/work/a.ps1", body["summary"])

    def test_removal_needs_the_confirmation(self):
        status, _h, err = self.c.post("/api/remote/scratch/remove", {"host": "box", "ids": [self.iid]})
        self.assertEqual(status, 400)
        self.assertIn("/work/a.ps1", self.t.files)
        for bad in ({"host": "box"}, {"host": "box", "ids": []}, {"host": "box", "ids": [5]}, {"ids": ["a"], "confirm": True}):
            self.assertEqual(self.c.post("/api/remote/scratch/remove", bad)[0], 400, bad)
        self.assertEqual(self.c.post("/api/remote/scratch/remove", {"host": "nope", "ids": ["a"], "confirm": True})[0], 404)

    def test_confirmed_removal_works_and_is_audited(self):
        status, _h, body = self.c.post("/api/remote/scratch/remove", {"host": "box", "ids": [self.iid], "confirm": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["results"][0]["status"], "removed")
        self.assertNotIn("/work/a.ps1", self.t.files)
        self.assertEqual(body["machines"], {})
        self.assertTrue(any(a["tool"] == "remote_scratch_remove" and a.get("confirmed") for a in self.audit_lines()))

    def test_a_remote_gui_is_refused(self):
        self.inst.app.bind_host = "0.0.0.0"
        try:
            status, _h, _b = self.c.post("/api/remote/scratch/remove", {"host": "box", "ids": [self.iid], "confirm": True})
        finally:
            self.inst.app.bind_host = "127.0.0.1"
        self.assertEqual(status, 403)
        self.assertIn("/work/a.ps1", self.t.files)


if __name__ == "__main__":
    unittest.main()


class ReviewFixTests(unittest.TestCase):
    """Build 61 security review: M2 (a name re-pointed at another machine) and M1 (remote/ is a protected config tree)."""

    def test_entry_counts_only_on_the_same_machine(self):
        home = Path(tempfile.mkdtemp(prefix="scratch-m2-"))
        self.addCleanup(shutil.rmtree, home, True)
        log = scratch.ScratchLog(home)
        log.add("lab", scratch.KIND_FILE, "/E:/proj/out.txt", 5, "fpA", "10.0.0.1:22")
        self.assertTrue(log.has("lab", scratch.KIND_FILE, "/E:/proj/out.txt", "fpA", "10.0.0.1:22"))
        self.assertFalse(log.has("lab", scratch.KIND_FILE, "/E:/proj/out.txt", "fpB", "10.0.0.2:22"))
        log.add("lab", scratch.KIND_FILE, "/E:/proj/out.txt", 9, "fpB", "10.0.0.2:22")  # a new file on the other machine
        items = log.list()["lab"]
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]["fp"], items[0]["addr"], items[0]["size"]), ("fpB", "10.0.0.2:22", 9))

    def test_remote_folder_is_a_protected_config_tree(self):
        from trigami import guard
        home = Path(tempfile.mkdtemp(prefix="scratch-m1-"))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "remote").mkdir()
        hard = guard.HardDeny.build(home)
        for name in ("scratch.json", "hosts.json"):
            (home / "remote" / name).write_text("{}", encoding="utf-8")
            self.assertTrue(hard.is_config_path((home / "remote" / name).resolve()), name)
        self.assertFalse(hard.is_config_path(home / "notes.txt"))
