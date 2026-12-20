"""A tiny SSH server for tests, bound to 127.0.0.1 only (port chosen by the OS). Needs the optional
`asyncssh` package (the `test` extra); tests that use it skip cleanly without it. It is a fake
machine: it answers a few commands, serves SFTP out of a private folder, and records what it saw.
Nothing here talks to a real machine, a real model or the network beyond loopback."""

from __future__ import annotations

import asyncio
import subprocess
import tempfile
import threading
from pathlib import Path

try:
    import asyncssh
    HAVE_ASYNCSSH = True
except ImportError:  # pragma: no cover
    asyncssh = None
    HAVE_ASYNCSSH = False


def make_client_key(path: Path) -> str:
    """Write an ed25519 key pair with the system ssh-keygen (it sets private-file permissions the
    way ssh insists on, on Windows too). Returns the public key line."""
    from trigami.remote.ssh import _find  # the Windows OpenSSH build, not a Git-for-Windows copy on PATH
    subprocess.run([_find("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(path)],
                   check=True, capture_output=True, stdin=subprocess.DEVNULL)
    return Path(str(path) + ".pub").read_text().strip()


class FakeMachine:
    def __init__(self, *, user: str = "tester", password: str | None = None, authorized_key: str | None = None):
        if not HAVE_ASYNCSSH:
            raise RuntimeError("asyncssh is not installed")
        self.user = user
        self.password = password
        self.authorized_key = authorized_key
        self.root = Path(tempfile.mkdtemp(prefix="trigami-fakehost-"))
        self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.other_key = asyncssh.generate_private_key("ssh-ed25519")
        self.commands: list[str] = []
        self.logins: list[str] = []
        self.port = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._use_other_key = False

    # ---- what a test can read -------------------------------------------------------------
    def host_key_line(self, other: bool = False) -> str:
        key = self.other_key if other else self.host_key
        return key.export_public_key("openssh").decode().strip()

    def fingerprint(self) -> str:
        return self.host_key.get_fingerprint("sha256")

    # ---- server ---------------------------------------------------------------------------
    def _make_server(self):
        fx = self

        class Srv(asyncssh.SSHServer):
            def connection_made(self, conn):
                self._conn = conn

            def begin_auth(self, username):
                fx.logins.append(username)
                return True

            def password_auth_supported(self):
                return fx.password is not None

            def validate_password(self, username, password):
                return username == fx.user and fx.password is not None and password == fx.password

            def public_key_auth_supported(self):
                return fx.authorized_key is not None

            def validate_public_key(self, username, key):
                if username != fx.user or fx.authorized_key is None:
                    return False
                try:
                    return key == asyncssh.import_public_key(fx.authorized_key)
                except Exception:
                    return False

        return Srv

    async def _handle(self, process):
        cmd = process.command or ""
        if cmd.startswith("exec sh -c 'd=") and "printf %s " in cmd:  # build 61: a tracked command (trigami.remote.procs); run what it carries
            import base64
            import re as _re
            m = _re.search(r"printf %s ([A-Za-z0-9+/=]+) \|", cmd)
            cmd = base64.b64decode(m.group(1)).decode() if m else cmd
        elif cmd.startswith("exec sh -c 'f=") and "trigami-jobs" in cmd:  # the matching "end it" script: nothing was running
            self.kill_requests = getattr(self, "kill_requests", 0) + 1
            process.stdout.write("gone\n")
            process.exit(0)
            return
        self.commands.append(cmd)
        if cmd == "echo trigami-ok":
            process.stdout.write("trigami-ok\n")
            process.exit(0)
        elif cmd.startswith("sleep "):
            await asyncio.sleep(float(cmd.split()[1]))
            process.exit(0)
        elif cmd == "hostname":
            process.stdout.write("FAKEHOST\n")
            process.exit(0)
        elif cmd == "fail":
            process.stderr.write("nope\n")
            process.exit(3)
        elif cmd == "flood":
            for _ in range(40):
                process.stdout.write("x" * 100_000)
                await asyncio.sleep(0)
            process.exit(0)
        elif cmd == "printkey":
            process.stdout.write("-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----\nthe password is " + (self.password or "") + "\n")
            process.exit(0)
        elif cmd == "env":
            process.stdout.write("ENV\n")
            process.exit(0)
        else:
            process.stdout.write(f"ran: {cmd}\n")
            process.exit(0)

    async def _start(self):
        self._server = await asyncssh.create_server(
            self._make_server(), "127.0.0.1", 0, gss_host=None, server_host_keys=[self.other_key if self._use_other_key else self.host_key],
            process_factory=self._handle, sftp_factory=lambda chan: asyncssh.SFTPServer(chan, chroot=str(self.root)),
            allow_scp=False)
        self.port = self._server.sockets[0].getsockname()[1]

    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._start())
        self._ready.set()
        self._loop.run_forever()
        # Timeout tests can leave a simulated sleep running after the client disconnects.
        # This loop belongs only to this fixture. Drain its handlers before closing it.
        pending = asyncio.all_tasks(self._loop)
        for task in pending:
            task.cancel()
        if pending:
            self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))

    def start(self) -> "FakeMachine":
        self._thread.start()
        if not self._ready.wait(15):
            raise RuntimeError("the test SSH server did not start")
        return self

    def restart_with_other_key(self) -> None:
        """Same port, different host key."""
        port = self.port
        fut = asyncio.run_coroutine_threadsafe(self._swap(port), self._loop)
        fut.result(15)

    async def _swap(self, port: int):
        self._server.close()
        await self._server.wait_closed()
        self._use_other_key = True
        self._server = await asyncssh.create_server(
            self._make_server(), "127.0.0.1", port, gss_host=None, server_host_keys=[self.other_key],
            process_factory=self._handle, sftp_factory=lambda chan: asyncssh.SFTPServer(chan, chroot=str(self.root)),
            allow_scp=False)

    def stop(self) -> None:
        if self._loop is None:
            return
        def shut():
            if self._server is not None:
                self._server.close()
            self._loop.stop()
        self._loop.call_soon_threadsafe(shut)
        self._thread.join(10)
        try:
            self._loop.close()
        except RuntimeError:
            pass
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)
