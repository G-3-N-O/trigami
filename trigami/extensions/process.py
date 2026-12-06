"""Run an extension's code in a process of its own (extension API 2; ARCHITECTURE 1.33).

Every call (describe, tool, hook, panel) starts a fresh Python process, hands it ONE request in a file and reads
ONE answer from the last line it prints. What that gives, and what it does not:

* The extension shares no memory with Trigami. It can never reach the license state, settings, policy, audit log
  or any secret object, because none of them exist in its process; its environment carries none of Trigami's
  variables, and its own folders are the only ones named to it.
* Where the OS sandbox works (Windows restricted token, Linux), the process runs inside it: it can read its own
  folder and write only its own data folder, the rest of the user's files and the Trigami data folder (where the
  license and the secrets live) are closed to it, and its network is blocked unless it declared `network`.
  Everything it asks for is shown on the confirm card.
* Where the sandbox is not available the process still runs with a scrubbed environment, and the extensions page
  is not confined by the operating system, and the declared `files` and `network` permissions are descriptions, not
  locks, exactly as before. (`ExtensionProcess.confined` records which case ran; showing it on the Extensions page
  is planned for build 40.)
* A call that hangs, crashes or answers with garbage is an error for that call only. A `before_tool_call` hook
  that errors makes Trigami ask the person (fail closed).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from importlib import resources
from pathlib import Path

from .. import frozen
from .discover import Found, is_link

# Where the OS cannot confine an extension (no sandbox) or cannot keep its network closed, a code extension is refused
# unless the person confirmed a second warning for it (ExtensionStore.acknowledge). Unit tests that run extensions
# unconfined on purpose switch this off; nothing in the program does.
REQUIRE_CONFINEMENT = True

MARK = "@@TRIGAMI-EXT@@"
SDK_NAME = "trigami_sdk.py"
MAX_OUTPUT = 2_000_000
TIMEOUTS = {"describe": 25.0, "tool": 40.0, "hook": 12.0, "panel": 20.0}


class ProcessError(Exception):
    """A plain sentence: the call did not complete."""


def sdk_text() -> str:
    return resources.files("trigami.extensions").joinpath("sdk", "trigami_sdk.py.txt").read_text(encoding="utf-8")


def ext_root() -> Path:
    """Where extension code is staged and extension data lives. NOT inside the Trigami data folder: the OS sandbox
    never opens that folder (or anything in it) to a confined process, because the license, the keys and the
    settings are there. Override with TRIGAMI_EXT_ROOT (tests)."""
    env = os.environ.get("TRIGAMI_EXT_ROOT")
    if env:
        return Path(env)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Trigami" / "ext"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "trigami" / "ext"


def ensure_sdk() -> Path:
    """Write the SDK runner to <ext root>/sdk/trigami_sdk.py (rewritten when it differs) and return its folder."""
    d = ext_root() / "sdk"
    d.mkdir(parents=True, exist_ok=True)
    target = d / SDK_NAME
    text = sdk_text()
    try:
        same = target.read_text(encoding="utf-8") == text
    except OSError:
        same = False
    if not same:
        tmp = target.with_name(f"{SDK_NAME}.{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    return d


_python_cache: list[str | None] = []


def _which_on_path(name: str) -> str | None:
    """Like shutil.which, but only ABSOLUTE PATH entries are looked at. shutil.which (before Python 3.12, and for
    some inputs after) also tries the current folder, so a python.exe planted in whatever folder Trigami was started
    from would be run as the extension interpreter."""
    exts = [""] if os.path.splitext(name)[1] else [""] + [e.lower() for e in os.environ.get("PATHEXT", ".EXE;.BAT;.CMD").split(";") if e]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry):
            continue  # an empty or relative entry means "the current folder": never used
        for e in exts if os.name == "nt" else [""]:
            cand = Path(entry) / (name + e)
            try:
                if cand.is_file() and (os.name == "nt" or os.access(cand, os.X_OK)):
                    return str(cand)
            except OSError:
                continue
    return None


def find_python() -> str | None:
    """A real Python to run extensions with. From source that is this interpreter; in the packaged program there
    is none built in, so one on the PATH is used (never the Microsoft Store stub, never the current folder)."""
    if _python_cache:
        return _python_cache[0]
    found = None
    if not frozen.is_frozen():
        found = sys.executable
    else:
        for name in ("python", "python3"):
            p = _which_on_path(name)
            if p and "windowsapps" not in p.lower():
                found = p
                break
        py = _which_on_path("py") if found is None else None
        if py:
            try:
                r = subprocess.run([py, "-3", "-c", "import sys;print(sys.executable)"], capture_output=True,
                                   text=True, timeout=10, cwd=str(Path(py).parent), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                p = r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""
                found = p if p and Path(p).is_file() else None
            except (OSError, subprocess.TimeoutExpired):
                found = None
    _python_cache.append(found)
    return found


def _scrubbed_env(found: Found, data_dir: Path, python: str) -> dict:
    keep = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG")}
    tmp = data_dir / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    keep.update({
        "PATH": str(Path(python).parent) + os.pathsep + os.environ.get("SystemRoot", "") + r"\System32" if os.name == "nt"
        else str(Path(python).parent) + os.pathsep + "/usr/bin:/bin",
        "TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp), "HOME": str(data_dir), "USERPROFILE": str(data_dir),
        "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
        "TRIGAMI_EXT_NAME": found.manifest.name, "TRIGAMI_EXT_VERSION": found.manifest.version,
        "TRIGAMI_EXT_DATA": str(data_dir),
    })
    return keep


def confinement_problem(found: Found, store) -> tuple[str, bool]:
    """('' , allow_unconfined) when this code extension may run here; otherwise (the reason, False).

    * No OS sandbox on this PC: the extension would run with all of the person's rights, so it is refused unless
      the person confirmed that second warning for this exact version ("unconfined").
    * An extension that did not ask for `network` is only network-less if the OS really blocks it (sandbox_net.probe()
      is True on Windows, a network namespace on Linux); otherwise it could reach the internet anyway, so it is
      refused unless the person confirmed ("network_open")."""
    if not REQUIRE_CONFINEMENT:
        return "", True
    from .. import sandbox
    name, digest = found.manifest.name, found.digest
    try:
        sandboxed = sandbox.availability().ok
    except Exception:
        sandboxed = False
    if not sandboxed:
        if store.acknowledged(name, "unconfined", digest):
            return "", True
        return ("this PC has no operating-system sandbox, so the extension's code would run with all of your rights "
                "(files, network, everything). It stays off until you confirm that warning for this extension"), False
    if "network" not in found.manifest.permissions:
        try:
            blocked = bool(sandbox.network_status("block", fresh=True).get("blocked"))
        except Exception:
            blocked = False
        if not blocked and not store.acknowledged(name, "network_open", digest):
            return ("it did not ask for the network, but this PC cannot keep it off the network (network blocking is not "
                    "set up), so it could reach the internet anyway. It stays off until you confirm that warning "
                    "for this extension"), False
    return "", False


class ExtensionProcess:
    """One installed folder extension, run call by call in confinement."""

    def __init__(self, home: Path, found: Found, *, runner=None, allow_unconfined: bool = False):
        self.home, self.found = Path(home), found
        self.allow_unconfined = allow_unconfined  # the person confirmed the "no OS sandbox" warning for this version
        self.name = found.manifest.name
        self.data_dir = ext_root() / "data" / self.name
        self.stage = ext_root() / "run" / f"{self.name}-{found.digest[:16]}"
        self.confined = False       # set after the first call: did the OS sandbox run it?
        self._runner = runner       # tests inject a function(argv, env, cwd, timeout, ...) -> (rc, stdout, stderr, timed_out)

    # ---- one call -------------------------------------------------------------------------------------
    def call(self, op: str, **kw) -> dict:
        python = find_python()
        if python is None:
            raise ProcessError("This extension needs Python on this PC (python.org), and none was found.")
        sdk_dir = ensure_sdk()
        self._ensure_staged()
        entry = self.stage / (self.found.manifest.entry or "main.py")
        io = self.data_dir / "io"
        # The extension owns its data folder, so it could have swapped `data` or `io` for a junction that points
        # elsewhere. Nothing is written through a link.
        for d in (self.data_dir.parent, self.data_dir, io):
            if d.exists() and is_link(d):
                raise ProcessError("the extension's data folder is a link, so it was not run")
        io.mkdir(parents=True, exist_ok=True)
        if is_link(io):
            raise ProcessError("the extension's data folder is a link, so it was not run")
        req = io / f"{uuid.uuid4().hex}.json"
        try:
            with open(req, "x", encoding="utf-8") as fh:  # exclusive: never writes through an existing file or link
                fh.write(json.dumps({"op": op, **kw}))
        except OSError:
            raise ProcessError("the request file could not be created") from None
        argv = [python, "-I", str(sdk_dir / SDK_NAME), str(entry), str(req)]
        env = _scrubbed_env(self.found, self.data_dir, python)
        timeout = TIMEOUTS.get(op, 20.0)
        try:
            rc, out, err, timed_out = self._run(argv, env, timeout, sdk_dir, Path(python).parent)
        finally:
            try:
                req.unlink()
            except OSError:
                pass
        if timed_out:
            raise ProcessError(f"the extension did not answer within {timeout:g} seconds")
        text = out.decode("utf-8", "replace")
        line = next((ln for ln in reversed(text.splitlines()) if ln.startswith(MARK)), None)
        if line is None:
            tail = (err.decode("utf-8", "replace") or text).strip().splitlines()[-1:] or ["no answer"]
            raise ProcessError(f"the extension gave no answer (exit {rc}): {tail[0][:200]}")
        try:
            data = json.loads(line[len(MARK):])
        except ValueError:
            raise ProcessError("the extension's answer could not be read") from None
        if not isinstance(data, dict):
            raise ProcessError("the extension's answer was not an object")
        if "error" in data:
            raise ProcessError(str(data["error"])[:300])
        return data

    def _ensure_staged(self) -> None:
        """Copy the extension's files to <ext root>/run/NAME-DIGEST, check the copy has the digest the person
        enabled, and use only the copy (read-only to the process). Done once per digest; an older copy is removed."""
        from .discover import _folder_parts, digest_of
        if (self.stage / ".staged").is_file():
            # The staged copy is what runs, so it is checked every time: a copy changed since it was staged (by
            # anything that could write there) is thrown away and staged afresh from the folder the person approved.
            parts = _folder_parts(self.stage, skip_root=(".staged",))
            if digest_of(parts) == self.found.digest and not any(r.endswith("@link") for r, _ in parts):
                return
            shutil.rmtree(self.stage, ignore_errors=True)
            if self.stage.exists():
                raise ProcessError("the staged copy of the extension no longer matches and could not be replaced")
        src = self.found.path
        if src is None or not src.is_dir():
            raise ProcessError("the extension's folder is gone")
        if is_link(src) or any(r.endswith("@link") for r, _ in _folder_parts(src)):
            raise ProcessError("the extension contains a link or junction, so it was not run")
        run = self.stage.parent
        run.mkdir(parents=True, exist_ok=True)
        for old in run.glob(f"{self.name}-*"):
            shutil.rmtree(old, ignore_errors=True)
        tmp = run / f".{self.stage.name}.{os.getpid()}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(src, tmp, ignore=shutil.ignore_patterns("__pycache__", ".git", ".venv", "node_modules", "trigami-extension.sig"))
        if digest_of(_folder_parts(tmp)) != self.found.digest:
            shutil.rmtree(tmp, ignore_errors=True)
            raise ProcessError("the extension changed while it was being started, so it was not run")
        (tmp / ".staged").write_text("1", encoding="ascii")
        os.replace(tmp, self.stage)

    def _run(self, argv, env, timeout, sdk_dir: Path, python_dir: Path):
        if self._runner is not None:
            return self._runner(argv, env, timeout)
        from .. import sandbox
        perms = self.found.manifest.permissions
        try:
            if sandbox.availability().ok:
                res = sandbox.run(argv, cwd=str(self.stage), env=env, timeout=timeout, rw=[self.data_dir],
                                  ro=[self.stage, sdk_dir], network="network" in perms, home=self.home,
                                  key=f"ext-{self.name}", tools=[python_dir])
                self.confined = True
                return res.returncode, res.stdout[:MAX_OUTPUT], res.stderr[:20000], res.timed_out
        except sandbox.SandboxError as exc:
            raise ProcessError(f"the sandbox could not start the extension ({exc})") from None
        self.confined = False
        if REQUIRE_CONFINEMENT and not self.allow_unconfined:
            raise ProcessError("this PC has no operating-system sandbox for extensions and the person has not confirmed "
                               "running this one without it")
        try:
            p = subprocess.run(argv, cwd=str(self.stage), env=env, capture_output=True, timeout=timeout,
                               stdin=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)
            return p.returncode, p.stdout[:MAX_OUTPUT], p.stderr[:20000], False
        except subprocess.TimeoutExpired:
            return -1, b"", b"", True
        except OSError as exc:
            raise ProcessError(f"could not start the extension ({type(exc).__name__})") from None

    # ---- typed helpers ----------------------------------------------------------------------------------
    def describe(self) -> dict:
        return self.call("describe")

    def run_tool(self, name: str, args: dict):
        return self.call("tool", name=name, args=args).get("result")

    def run_hook(self, event: str, payload: dict):
        return self.call("hook", event=event, payload=payload).get("result")

    def run_panel(self, panel_id: str):
        return self.call("panel", id=panel_id).get("result")
