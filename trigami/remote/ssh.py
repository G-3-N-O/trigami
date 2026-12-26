"""SSH transport on the system OpenSSH client (ARCHITECTURE 1.21): `ssh`, `sftp` and `ssh-keyscan`.

Why the system client: it is already on Windows 10+, macOS and Linux, it talks to the user's SSH
agent (including the Windows named pipe), the single-executable rule (1.10) stays intact, and the
host-key and cipher handling is code the world has already tested.

What every call does:
- `-F none`: the user's own ssh_config (ProxyJump, ForwardAgent, ControlMaster, LocalCommand) plays
  no part, and neither does the system-wide one. Only the options below apply.
- No forwarding of any kind (agent, X11, ports), no ProxyCommand/ProxyJump, no control socket, no
  local command: a remote command cannot reuse the stored login for a third machine.
- The host key is pinned: `StrictHostKeyChecking=yes` against a known_hosts file that holds only
  the one key the user accepted, under `HostKeyAlias=<host name>`, with `HostKeyAlgorithms` set to
  that key's type. A different key refuses with a plain message.
- No prompts: `BatchMode=yes` for keys and the agent. A password goes through SSH_ASKPASS with a
  one-time nonce (the password is never on a command line or in the child's environment).
- Connect, idle and total time limits; the whole process tree is killed on a timeout, on cancel
  and on close. Output is capped while it is read, so a runaway command cannot fill memory.
- Never a console window (CREATE_NO_WINDOW)."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ..guard import IS_WINDOWS
from .. import proctrack
from ..providers import cancelctl
from ..tools import default_path, system_exe, system_root
from . import rules
from .store import Host, Pin, password_account, remote_dir

CONNECT_TIMEOUT = 10
DEFAULT_TIMEOUT = 60.0
MAX_TIMEOUT = 600.0
FINISH_GRACE = 15.0  # how long a save that must not be cut short may still take after Stop or Ctrl+C
MAX_STREAM = 1_000_000  # bytes kept per stream; the rest is drained and dropped
KEY_PREFERENCE = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "rsa-sha2-512", "ssh-rsa")
_KEYSCAN_TYPES = "ed25519,ecdsa,rsa"
_SSH_ERR = re.compile(
    r"(?i)permission denied|connection (?:timed out|refused|closed|reset)|host key|remote host identification|"
    r"could not resolve|no matching|kex_|ssh:|load key|identity|authentication|passphrase|bad permissions|"
    r"no route to host|network is unreachable|banner exchange|not known")


# Build 62: the last line the Windows run wrapper prints (see procs._WIN_RUN_BODY): the real exit code of the command, because
# PowerShell as an SSH shell turns every failing program's code into 1. Taken off the output only when it carries this run's id.
EXIT_MARK = re.compile(r"\r?\n#trigami-exit ([0-9a-f]{12}) (-?\d{1,10})\r?\n?\Z")


def take_exit_mark(out: "Out", rid: str) -> "Out":
    m = EXIT_MARK.search(out.stdout or "")
    if m and m.group(1) == rid and not out.timed_out:
        out.stdout = out.stdout[:m.start()]
        out.code = int(m.group(2))
    return out


class SshError(Exception):
    """A failure worded for the person using the app. Never carries a secret."""
    out: "Out | None" = None  # what the client had said by then, when it ran at all; raw, for judging only, never shown


@dataclass
class Out:
    code: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False
    over_limit: bool = False
    interrupted: bool = False  # Ctrl+C came while a batch that is not cut short was running (see _spawn)


def _find(name: str) -> str:
    if IS_WINDOWS:
        p = system_exe("System32", "OpenSSH", name + ".exe")
        if os.path.isfile(p):
            return p
    clean = os.pathsep.join(e for e in os.environ.get("PATH", "").split(os.pathsep) if e and os.path.isabs(e))
    found = shutil.which(name, path=clean or default_path())
    if not found:
        raise SshError("The OpenSSH client (ssh) was not found on this computer. Install it, then try again.")
    return found


def fingerprint(key_b64: str) -> str:
    raw = base64.b64decode(key_b64.encode("ascii"), validate=True)
    return "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii").rstrip("=")


def _opt(key: str, value: str) -> list[str]:
    value = value.replace("%", "%%")
    if re.search(r'[\s"\\]', value):
        value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return ["-o", f"{key}={value}"]


def _fwd(path: str | Path) -> str:
    return str(path).replace("\\", "/")


def alg_for(key_type: str) -> str:
    return "rsa-sha2-512,rsa-sha2-256,ssh-rsa" if key_type == "ssh-rsa" else key_type


class Transport:
    def __init__(self, home: Path, secrets_store=None, *, askpass_python: str | None = None):
        self.home = Path(home)
        self.dir = remote_dir(home)
        self.secrets = secrets_store
        self._askpass_python = askpass_python or sys.executable
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen] = set()
        self._tracked: dict[str, Host] = {}  # tracked foreground commands in flight: run id -> machine (build 61)
        self._closed = False

    # ---- files kept per host -----------------------------------------------------------
    def known_hosts_path(self, name: str) -> Path:
        d = self.dir / "known_hosts"
        d.mkdir(parents=True, exist_ok=True)
        return d / name

    def known_hosts_file(self, host: Host) -> Path:
        return self.known_hosts_path(host.name)

    def _write_pin(self, host: Host, pin: Pin) -> Path:
        """known_hosts with only this host's accepted key. Written under the alias, and with the
        [alias]:port form too, because OpenSSH versions differ in how HostKeyAlias meets a port."""
        path = self.known_hosts_file(host)
        line = f"{pin.key_type} {pin.key_b64}"
        text = f"{host.name} {line}\n[{host.name}]:{host.port} {line}\n"
        if not path.exists() or path.read_text(encoding="utf-8", errors="replace") != text:
            path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def _empty_file(self) -> Path:
        d = self.dir / "known_hosts"
        d.mkdir(parents=True, exist_ok=True)
        p = d / ".none"
        if not p.exists():
            p.write_text("", encoding="utf-8")
        return p

    # ---- options ----------------------------------------------------------------------
    def _common(self, host: Host, *, connect_timeout: int = CONNECT_TIMEOUT, pin: Pin | None = None) -> list[str]:
        pin = pin or host.pin
        if pin is None:
            raise SshError("This machine's fingerprint has not been accepted yet. Test it first.")
        kh = self._write_pin(host, pin)
        opts = ["-F", "none"]
        for k, v in (
            ("User", host.account), ("ConnectTimeout", str(connect_timeout)), ("ServerAliveInterval", "5"),
            ("ServerAliveCountMax", "3"), ("StrictHostKeyChecking", "yes"), ("UserKnownHostsFile", _fwd(kh)),
            ("GlobalKnownHostsFile", _fwd(self._empty_file())), ("HostKeyAlias", host.name),
            ("HostKeyAlgorithms", alg_for(pin.key_type)), ("UpdateHostKeys", "no"), ("VerifyHostKeyDNS", "no"),
            ("CheckHostIP", "no"), ("HashKnownHosts", "no"), ("ClearAllForwardings", "yes"),
            ("ForwardAgent", "no"), ("ForwardX11", "no"), ("PermitLocalCommand", "no"), ("ProxyCommand", "none"),
            ("ProxyJump", "none"), ("ControlMaster", "no"), ("ControlPath", "none"), ("LogLevel", "ERROR"),
            ("RequestTTY", "no"), ("EscapeChar", "none"),
        ):
            opts += _opt(k, v)
        if host.auth == "key":
            opts += ["-i", host.key_path]
            for k, v in (("IdentitiesOnly", "yes"), ("IdentityAgent", "none"), ("BatchMode", "yes"),
                         ("PasswordAuthentication", "no"), ("KbdInteractiveAuthentication", "no"),
                         ("PreferredAuthentications", "publickey")):
                opts += _opt(k, v)
        elif host.auth == "agent":
            for k, v in (("BatchMode", "yes"), ("PasswordAuthentication", "no"),
                         ("KbdInteractiveAuthentication", "no"), ("PreferredAuthentications", "publickey")):
                opts += _opt(k, v)
        else:
            # BatchMode=no must come before sftp's own -b: sftp -b adds "-o BatchMode=yes" for the ssh it
            # starts, and ssh takes the first value it sees, so a later "no" would never be read and the
            # password prompt (answered by SSH_ASKPASS) would be refused. ssh itself defaults to "no".
            for k, v in (("BatchMode", "no"), ("PubkeyAuthentication", "no"), ("PasswordAuthentication", "yes"),
                         ("KbdInteractiveAuthentication", "no"), ("NumberOfPasswordPrompts", "1"),
                         ("PreferredAuthentications", "password,keyboard-interactive")):
                opts += _opt(k, v)
        return opts

    @staticmethod
    def base_env() -> dict[str, str]:
        """A small, fixed environment for the OpenSSH programs (not the parent's whole one)."""
        env: dict[str, str] = {"PATH": default_path()}
        if IS_WINDOWS:
            # OpenSSH for Windows fails to start (exit 255) without ProgramData and friends.
            for k in ("SystemRoot", "windir", "SystemDrive", "ProgramData", "ALLUSERSPROFILE", "USERPROFILE", "HOMEDRIVE",
                      "HOMEPATH", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERNAME", "COMPUTERNAME", "COMSPEC"):
                if os.environ.get(k):
                    env[k] = os.environ[k]
            env.setdefault("SystemRoot", system_root())
            env["NoDefaultCurrentDirectoryInExePath"] = "1"
        else:
            for k in ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG"):
                if os.environ.get(k):
                    env[k] = os.environ[k]
        return env

    def _env(self, host: Host, nonce: str | None) -> dict[str, str]:
        env = self.base_env()
        if host.auth == "agent" and os.environ.get("SSH_AUTH_SOCK"):
            env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]  # the user's own agent, never forwarded
        if nonce:
            env.update({"SSH_ASKPASS": str(self._askpass_shim()), "SSH_ASKPASS_REQUIRE": "force",
                        "DISPLAY": os.environ.get("DISPLAY", "trigami:0"), "TRIGAMI_ASKPASS_NONCE": nonce,
                        "TRIGAMI_HOME": str(self.home)})
            if getattr(self.secrets, "kind", "") == "file":
                env["TRIGAMI_ASKPASS_STORE"] = "file"  # the helper must open the same kind of store
        return env

    # ---- password hand-off ---------------------------------------------------------------
    def _askpass_shim(self) -> Path:
        d = self.dir / "askpass"
        d.mkdir(parents=True, exist_ok=True)
        script = Path(__file__).with_name("askpass.py")
        from .. import frozen
        packaged = frozen.is_frozen() and self._askpass_python == sys.executable  # the exe is its own helper
        py = frozen.executable_path() if packaged else self._askpass_python
        tail = frozen.ASKPASS if packaged else f'-I "{script}"'
        if IS_WINDOWS:
            p = d / "askpass.cmd"
            body = f'@"{py}" {tail}\r\n'
        else:
            p = d / "askpass.sh"
            body = f'#!/bin/sh\nexec "{py}" {tail}\n'
        data = body.encode("utf-8")
        if not p.exists() or p.read_bytes() != data:
            p.write_bytes(data)
            try:
                p.chmod(0o700)
            except OSError:
                pass
        return p

    def _nonce(self, host: Host) -> str | None:
        if host.auth != "password":
            return None
        if self.secrets is None or not self.secrets.get(password_account(host.name)):
            raise SshError("No password is stored for this machine. Enter it on the Machines screen.")
        n = secrets.token_hex(16)
        self.secrets.set(f"remote:askpass:{n}", host.name)
        return n

    def _drop_nonce(self, nonce: str | None) -> None:
        if nonce and self.secrets is not None:
            try:
                self.secrets.delete(f"remote:askpass:{nonce}")
            except Exception:
                pass

    # ---- processes ---------------------------------------------------------------------
    def _spawn(self, argv: list[str], env: dict[str, str], stdin: bytes | None, timeout: float,
               watch: tuple[Path, int] | None = None, finish: bool = False) -> Out:
        """`finish` (build 125): only the time limit ends this one. Stop, the sweep after a run and Ctrl+C do not cut it short, because sftp's
        `cp` empties a file one exchange before it asks for the copy; they leave it FINISH_GRACE seconds at most. Ctrl+C is handed back in
        Out.interrupted once it is over."""
        if self._closed:
            raise SshError("Remote access is shutting down.")
        extra: dict = {}
        if IS_WINDOWS:
            extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            extra["start_new_session"] = True
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=env, cwd=tempfile.gettempdir(), **extra)
            if not finish:
                proctrack.track(proc)
        except OSError as exc:
            raise SshError(f"Could not start the OpenSSH client ({type(exc).__name__}).") from None
        with self._lock:
            if self._closed:
                self._kill(proc)
                raise SshError("Remote access is shutting down.")
            if not finish:
                self._procs.add(proc)
        bufs: dict[str, bytearray] = {"out": bytearray(), "err": bytearray()}
        over = {"out": False, "err": False}

        def pump(stream, key):
            try:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        return
                    room = MAX_STREAM - len(bufs[key])
                    if room > 0:
                        bufs[key] += chunk[:room]
                    if len(chunk) > room:
                        over[key] = True
            except (OSError, ValueError):
                return

        threads = [threading.Thread(target=pump, args=(proc.stdout, "out"), daemon=True),
                   threading.Thread(target=pump, args=(proc.stderr, "err"), daemon=True)]
        for t in threads:
            t.start()

        def feed():
            try:
                if stdin:
                    proc.stdin.write(stdin)
                proc.stdin.close()
            except (OSError, ValueError):
                pass

        threading.Thread(target=feed, daemon=True).start()
        timed_out = False
        over_limit = False
        deadline = time.monotonic() + timeout
        interrupted = False
        hurry = False
        while finish:
            try:
                if proc.poll() is not None or time.monotonic() > deadline:
                    break
                if not hurry and (interrupted or cancelctl.run_is_canceled()):
                    hurry, deadline = True, min(deadline, time.monotonic() + FINISH_GRACE)
                time.sleep(0.02)
            except KeyboardInterrupt:
                interrupted = True
        try:
            while proc.poll() is None:
                if self._closed:
                    break
                if time.monotonic() > deadline:
                    timed_out = True
                    break
                if cancelctl.run_is_canceled():
                    timed_out = True  # build 69: Cancel ends it like a time limit, so run_tracked also ends the program on the other machine
                    break
                if watch is not None:
                    try:
                        if watch[0].stat().st_size > watch[1]:
                            over_limit = True  # a download bigger than it was said to be: stop it now
                            break
                    except OSError:
                        pass
                time.sleep(0.02)
        finally:
            if proc.poll() is None:
                self._kill(proc)
            with self._lock:
                self._procs.discard(proc)
        for t in threads:
            t.join(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
        code = proc.poll()
        return Out(code, bytes(bufs["out"]).decode("utf-8", "replace"), bytes(bufs["err"]).decode("utf-8", "replace"),
                   timed_out, over["out"] or over["err"], over_limit, interrupted)

    @staticmethod
    def _kill(proc: subprocess.Popen) -> None:
        """Kill ssh and everything it started. The direct child first (instant, so an oversized download stops
        within a few kilobytes), then the whole tree (taskkill can take a second under load)."""
        try:
            proc.kill()
        except OSError:
            pass
        try:
            if IS_WINDOWS:
                subprocess.run([system_exe("System32", "taskkill.exe"), "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, stdin=subprocess.DEVNULL, timeout=15,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                               env={"SystemRoot": system_root()})
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass
        try:
            proc.kill()
        except OSError:
            pass

    def kill_all(self) -> int:
        """Stop every running ssh process tree now (Stop button, app shutdown)."""
        with self._lock:
            procs = list(self._procs)
            tracked = dict(self._tracked)
        for p in procs:
            self._kill(p)
        # the programs those commands started on the machines must not keep running either (item 6b)
        workers = [threading.Thread(target=self.end_remote, args=(h, rid), daemon=True) for rid, h in tracked.items()]
        for t in workers:
            t.start()
        for t in workers:
            t.join(30)
        return len(procs)

    def close(self) -> None:
        self.kill_all()
        self._closed = True

    # ---- operations ---------------------------------------------------------------------
    def _run_ssh(self, host: Host, argv_tail: list[str], tool: str, stdin: bytes | None, timeout: float,
                 pin: Pin | None = None, watch: tuple[Path, int] | None = None, finish: bool = False) -> Out:
        timeout = max(1.0, min(float(timeout), MAX_TIMEOUT))
        if host.address.startswith("-"):
            raise SshError("The address is not usable.")
        nonce = self._nonce(host)
        try:
            argv = [_find(tool), *self._common(host, pin=pin), *argv_tail]
            out = self._spawn(argv, self._env(host, nonce), stdin, timeout, watch, finish)
        finally:
            self._drop_nonce(nonce)
        if out.timed_out:
            return out
        if out.code == 255 and _SSH_ERR.search(out.stderr):
            try:
                self._raise_for(out.stderr, host)
            except SshError as exc:
                exc.out = out  # how far it had come
                raise
        return out

    @staticmethod
    def _check_command(command: str) -> None:
        if len(command) > rules.MAX_COMMAND or any(ord(c) < 32 and c not in "\n\t" for c in command) or "\x7f" in command:
            raise SshError("The command has characters that are not allowed.")

    def run(self, host: Host, command: str, timeout: float = DEFAULT_TIMEOUT) -> Out:
        self._check_command(command)
        return self._run_ssh(host, ["-p", str(host.port), "--", host.address, command], "ssh", None, timeout)

    def run_tracked(self, host: Host, command: str, timeout: float = DEFAULT_TIMEOUT) -> tuple[Out, str]:
        """Run a command so it can be ended ON THE MACHINE, not only cut off here (build 61, item 6b). Returns (output, end):
        end is "" when the command finished by itself, otherwise what happened to the program after a timeout:
        "ended <pid>", "alive <pid>" (could not be ended), "gone" (already finished), "unknown" (could not ask) or
        "untracked" (the system of this machine is not known yet, or the command is too long to wrap)."""
        from . import procs
        self._check_command(command)
        if host.os not in ("windows", "posix"):
            return self.run(host, command, timeout), "untracked"
        rid = procs.new_id()
        wrapped = procs.wrap_run(host.os == "windows", rid, command)
        if wrapped is None:
            return self.run(host, command, timeout), "untracked"
        with self._lock:
            self._tracked[rid] = host
        try:
            out = self._run_ssh(host, ["-p", str(host.port), "--", host.address, wrapped], "ssh", None, timeout)
        finally:
            with self._lock:
                self._tracked.pop(rid, None)
        if host.os == "windows":
            out = take_exit_mark(out, rid)
        return out, (self.end_remote(host, rid) if out.timed_out else "")

    def run_script(self, host: Host, line: str, timeout: float = 60.0) -> Out:
        """Run one of the prepared lines from trigami.remote.procs (never a model-written command line)."""
        return self._run_ssh(host, ["-p", str(host.port), "--", host.address, line], "ssh", None, timeout)

    def run_script_stdin(self, host: Host, line: str, stdin: bytes | None, timeout: float = 60.0) -> Out:
        """Like run_script, with bytes on the program's standard input (a prepared script too long for a command line)."""
        return self._run_ssh(host, ["-p", str(host.port), "--", host.address, line], "ssh", stdin, timeout)

    def end_remote(self, host: Host, rid: str) -> str:
        """Ask the machine to end the program tracked under `rid` (and everything it started)."""
        from . import procs
        try:
            res = self._run_ssh(host, ["-p", str(host.port), "--", host.address, procs.kill_run(host.os == "windows", rid)],
                                "ssh", None, 25)
        except SshError:
            return "unknown"
        return procs.parse_end(res.stdout) or "unknown"

    def sftp(self, host: Host, lines: list[str], timeout: float = DEFAULT_TIMEOUT,
             watch: tuple[Path, int] | None = None, finish: bool = False) -> Out:
        """Run sftp commands (already quoted by the caller with `q`). One failing command ends the batch. `finish`: see _spawn."""
        batch = ("\n".join(lines) + "\n").encode("utf-8")
        return self._run_ssh(host, ["-P", str(host.port), "-b", "-", "--", host.address], "sftp", batch, timeout, watch=watch, finish=finish)

    def probe(self, host: Host, pin: Pin) -> tuple[str, str]:
        """Sign in with the candidate pin and learn the system. Returns (os kind, working folder).
        Raises SshError with the reason. Used by Test."""
        res =self._run_ssh(host, ["-p", str(host.port), "--", host.address, "echo trigami-ok"], "ssh", None, 30, pin=pin)
        if res.timed_out:
            raise SshError("The machine did not answer in time.")
        if res.code != 0 or "trigami-ok" not in res.stdout:
            self._raise_for(res.stderr or res.stdout, host)
            raise SshError("The machine accepted the login but the test command did not run.")
        kind, cwd = "", ""
        try:
            sf = self._run_ssh(host, ["-P", str(host.port), "-b", "-", "--", host.address], "sftp", b"pwd\n", 30, pin=pin)
            m = re.search(r"Remote working directory:\s*(\S.*)", sf.stdout)
            if m:
                cwd = m.group(1).strip()
                kind = "windows" if re.match(r"^/?[A-Za-z]:", cwd) else "posix"
        except SshError:
            pass  # file tools will say so; the login itself works
        return kind, cwd

    def check_admin(self, host: Host, pin: Pin, kind: str) -> None:
        """Check the pinned SSH login without requesting elevation or a password."""
        if kind == "windows":
            script = ("$p = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent(); "
                      "if ($p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) "
                      "{ Write-Output 'trigami-admin' } else { exit 1 }")
            command = "powershell.exe -NoProfile -NonInteractive -EncodedCommand " + base64.b64encode(
                script.encode("utf-16-le")).decode("ascii")
        elif kind == "posix":
            # The setup command grants group membership, not passwordless sudo.
            command = "id -Gn"
        else:
            raise SshError("Cannot verify administrator access until the operating system is known.")
        result = self._run_ssh(host, ["-p", str(host.port), "--", host.address, command], "ssh", None, 20, pin=pin)
        ok = (result.stdout.strip() == "trigami-admin" if kind == "windows"
              else bool({"admin", "wheel", "sudo"} & set(result.stdout.split())))
        if result.timed_out or result.code != 0 or result.truncated or not ok:
            raise SshError("Administrator access could not be verified. Check the account on that computer "
                           "or choose Read only or Read and write.")

    def keyscan(self, host: Host) -> Pin:
        """Fetch the machine's public host key (one TCP connection, key exchange only) for the user to accept."""
        if host.address.startswith("-"):
            raise SshError("The address is not usable.")
        argv = [_find("ssh-keyscan"), "-T", "8", "-p", str(host.port), "-t", _KEYSCAN_TYPES, host.address]
        out = self._spawn(argv, self.base_env(), None, 20)
        keys: dict[str, str] = {}
        for line in out.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 3 and not line.startswith("#") and parts[1] in KEY_PREFERENCE + ("ssh-rsa",):
                try:
                    fingerprint(parts[2])
                except Exception:
                    continue
                keys.setdefault(parts[1], parts[2])
        for t in KEY_PREFERENCE:
            if t in keys:
                return Pin(t, keys[t], fingerprint(keys[t]))
        if out.timed_out:
            raise SshError(f"{host.address}:{host.port} did not answer in time.")
        raise SshError(f"Could not reach an SSH server at {host.address}:{host.port}. Check the address and the port.")

    def _raise_for(self, stderr: str, host: Host) -> None:
        text = rules.scrub(stderr or "", [])
        low = text.lower()
        if "remote host identification has changed" in low or "host key verification failed" in low \
                or "offending" in low or "host key for" in low and "changed" in low:
            raise SshError(
                f"{host.name}: the machine's SSH fingerprint is different from the one you accepted. "
                "It may have been reinstalled, or something may be pretending to be it. Nothing was sent. "
                "If you know why it changed, remove the saved fingerprint on the Machines screen and test again.")
        if "unprotected private key" in low or "bad permissions" in low:
            raise SshError(f"{host.name}: the key file is readable by other users, so ssh refuses it. Fix the file's permissions.")
        if "permission denied" in low or "authentication failed" in low or "too many authentication failures" in low:
            raise SshError(f"{host.name}: the machine refused the sign-in for {host.account}. Check the account and the "
                           + ("password." if host.auth == "password" else "key."))
        if "connection timed out" in low or "timed out" in low:
            raise SshError(f"{host.name}: no answer from {host.address}:{host.port}.")
        if "connection refused" in low:
            raise SshError(f"{host.name}: {host.address}:{host.port} refused the connection (is SSH turned on there?).")
        if "could not resolve" in low or "name or service not known" in low or "no such host" in low:
            raise SshError(f"{host.name}: the address {host.address} could not be found.")
        if "no matching host key type" in low or "no matching" in low:
            raise SshError(f"{host.name}: the machine and this computer could not agree on encryption settings.")
        if "no such file" in low or "not found" in low and "identity" in low:
            raise SshError(f"{host.name}: the key file was not found or cannot be read.")
        if "passphrase" in low or "incorrect passphrase" in low:
            raise SshError(f"{host.name}: this key file has a passphrase. Load it into the SSH agent and choose 'SSH agent'.")
        raise SshError(f"{host.name}: the connection failed.")


def q(arg: str) -> str:
    """Quote one sftp batch argument. The caller has already refused control characters, quotes and
    wildcards (rules.normalize_path); backslashes and a trailing slash never reach here."""
    if '"' in arg or "\n" in arg or "\r" in arg or "\\" in arg or "\x00" in arg:
        raise SshError("The path has characters that are not allowed.")
    return f'"{arg}"'
