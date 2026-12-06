"""Manual check of network machines against a REAL machine you own (not a unit test, not discovered).

    .venv\\Scripts\\python.exe -m tests.remote_real_check --address HOST --account USER --key KEYFILE --scratch FOLDER

It uses a throw-away config home, adds the machine with key-file sign-in, shows the fingerprint it would ask
you to accept (and accepts it, because you ran this on purpose; compare it with the machine yourself), then
drives the four remote tools through the real policy and executor with no model: hostname, whoami, make the
scratch folder, write, read and list a file in it, and checks that a restart command and the machine's own
`.ssh` folder are refused without any prompt. Finally it removes the scratch folder. It touches nothing but
the scratch folder you name. Use a disposable machine and a folder you created for this.

--scratch is a full path on that machine (for example E:\\trigami-remote-test or /tmp/trigami-remote-test).
--shell is how that machine's shell spells a delete: `powershell` (the Windows OpenSSH default) or `posix`."""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

from trigami.audit import AuditLog
from trigami.config import Settings
from trigami.executor import Executor
from trigami.guard import HardDeny
from trigami.policy import Policy
from trigami.remote.manager import RemoteManager
from trigami.session import _attach_remote
from trigami.tools import Toolbox


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--address", required=True)
    ap.add_argument("--account", required=True)
    ap.add_argument("--key", required=True, help="private key file on this computer")
    ap.add_argument("--scratch", required=True, help="a full folder path on the machine that this check may create and delete")
    ap.add_argument("--port", type=int, default=22)
    ap.add_argument("--shell", choices=("powershell", "posix"), default="powershell")
    a = ap.parse_args(argv)

    root = Path(tempfile.mkdtemp(prefix="trigami-real-check-"))
    home, ws = root / "home", root / "ws"
    home.mkdir()
    ws.mkdir()
    mgr = RemoteManager(home)
    failures: list[str] = []
    asked: list[str] = []
    sep = "\\" if a.shell == "powershell" else "/"
    scratch_file = a.scratch.rstrip("\\/") + sep + "hello.txt"
    try:
        mgr.store.put("target", dict(address=a.address, port=a.port, account=a.account, auth="key", key_path=a.key, access="rw",
                                     roots=[a.scratch]))
        first = mgr.test("target")
        print("fingerprint shown:", first["key_type"], first["fingerprint"])
        print("login:", mgr.test("target", first["fingerprint"])["message"])
        mgr.store.set_enabled("target", True)
        policy = Policy(ws, settings=Settings(), hard_deny=HardDeny.build(home))
        toolbox = Toolbox(ws, guard=policy.guard)
        _attach_remote(mgr, policy, toolbox, ())

        def confirm(tool, args, reason):
            asked.append(reason)
            return True  # you ran this check on purpose; the scratch folder is the only thing it may touch

        ex = Executor(policy, toolbox, confirm, audit=AuditLog(home / "audit.jsonl"))

        def call(name, args, want, label):
            res = ex.run(name, args)
            ok = res.status == want
            print(("ok   " if ok else "FAIL ") + label + " -> " + res.status)
            print("     " + res.text[:300].replace("\n", "\n     "))
            if not ok:
                failures.append(label)
            return res

        call("remote_run", {"host": "target", "command": "hostname"}, "ok", "hostname")
        call("remote_run", {"host": "target", "command": "whoami"}, "ok", "whoami")
        call("remote_run", {"host": "target", "command": f"mkdir {a.scratch}" if a.shell == "powershell" else f"mkdir -p {a.scratch}"}, "ok", "make scratch folder")
        call("remote_write_file", {"host": "target", "path": scratch_file, "content": "hello from trigami\n"}, "ok", "write")
        call("remote_read_file", {"host": "target", "path": scratch_file}, "ok", "read")
        call("remote_list_dir", {"host": "target", "path": a.scratch}, "ok", "list")
        before = len(asked)
        call("remote_run", {"host": "target", "command": "shutdown /r /t 0" if a.shell == "powershell" else "sudo reboot"}, "denied", "restart is refused")
        ssh_dir = (f"C:\\Users\\{a.account}\\.ssh" if a.shell == "powershell" else f"/home/{a.account}/.ssh")
        call("remote_list_dir", {"host": "target", "path": ssh_dir}, "denied", "the .ssh folder is refused")
        if len(asked) != before:
            failures.append("a refused call asked for approval")
        delete = (f"Remove-Item -Recurse -Force {a.scratch}" if a.shell == "powershell" else f"rm -r {a.scratch}")
        call("remote_run", {"host": "target", "command": delete}, "ok", "remove the scratch folder")
    finally:
        mgr.shutdown()
        shutil.rmtree(root, ignore_errors=True)
    print("FAILED: " + ", ".join(failures) if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
