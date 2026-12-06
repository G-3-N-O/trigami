"""Build 67 (item H): "Launch when I sign in". Off by default; only the person turning the switch on creates anything.

Per user, never elevated. Windows: one HKCU `Software\\Microsoft\\Windows\\CurrentVersion\\Run` value named `Trigami`
(why not a per-user logon task: the Run key needs no Task Scheduler service and no task XML, starts inside the
signed-in desktop session a window needs, shows up in Windows' own Settings > Apps > Startup where the person can
see and remove it, and is one value to delete). Mac: a LaunchAgent plist in ~/Library/LaunchAgents. Linux:
~/.config/autostart/trigami.desktop.

The command it writes starts Trigami the way it was last started: the app window, or the web UI server with the same
bind settings. The last launch is recorded in the config home (`launch-mode.json`: a mode and whitelisted flags, never
a token); the entry the switch made is recorded in `autostart.json` and nothing else is ever removed.

A start entry this module did not make (any other Run value, a Startup-folder shortcut or a scheduled task that runs
trigami.exe, such as a hand-made "Trigami web UI" logon task) is reported as `existing`, and turning the switch on is
refused so there is never a second one. The single-instance lock (ui/lock.py) makes a double start harmless anyway.

Nothing here runs at import time or at startup except `record_launch`, which writes the small record and, only when
the switch is already on, keeps the command current. Install and update never call `set`."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .fsutil import read_json, write_atomic

VALUE_NAME = "Trigami"
LAUNCH_FILE = "launch-mode.json"
RECORD_FILE = "autostart.json"
_NEEDLES = ("trigami.exe", "-m trigami", "trigami gui")


class AutostartError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# ---- the launch record -------------------------------------------------------------------------
_SAFE_VALUE = re.compile(r"^[^\x00-\x1f\"]{1,1024}$")
_SAFE_HOST = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,255}$")


def args_from_namespace(ns) -> list[str]:
    """The `trigami gui` flags worth repeating, rebuilt from the parsed arguments: only known flags, no token,
    never --print-url (which prints the sign-in code)."""
    out: list[str] = []
    host = str(getattr(ns, "host", "127.0.0.1") or "127.0.0.1")
    if host != "127.0.0.1" and _SAFE_HOST.match(host):
        out += ["--host", host]
    port = int(getattr(ns, "port", 0) or 0)
    if 1 <= port <= 65535:
        out += ["--port", str(port)]
    if getattr(ns, "no_window", False):
        out.append("--no-window")
    if getattr(ns, "http", False):
        out.append("--http")
    for flag, attr in (("--model", "model"), ("--models", "models"), ("--workspace", "workspace")):
        val = getattr(ns, attr, None)
        if isinstance(val, str) and val and _SAFE_VALUE.match(val):
            out += [flag, val]
    return out


def clean_args(raw) -> list[str]:
    """Re-validate a stored list by parsing it with the real parser and rebuilding it (a hand-edited record cannot add flags)."""
    if not isinstance(raw, list) or not all(isinstance(a, str) for a in raw) or len(raw) > 20:
        return []
    from .ui.launch import build_parser
    try:
        ns = build_parser().parse_args(list(raw))
    except SystemExit:
        return []
    except Exception:
        return []
    return args_from_namespace(ns)


def mode_of(args: list[str]) -> str:
    return "web" if "--no-window" in args else "window"


def read_launch(home: Path) -> dict:
    try:
        data = json.loads((Path(home) / LAUNCH_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    args = clean_args(data.get("args") if isinstance(data, dict) else None)
    return {"mode": mode_of(args), "args": args}


def record_launch(home: Path, ns, *, backend: "Backend | None" = None) -> None:
    """Called when Trigami really starts (not for a second launch that only asks the first to focus). Records how it was
    started and, only when this switch is already on, keeps its command current. Never creates a start entry."""
    try:
        args = args_from_namespace(ns)
        rec = {"mode": mode_of(args), "args": args}
        path = Path(home) / LAUNCH_FILE
        try:
            same = json.loads(path.read_text(encoding="utf-8")) == rec
        except (OSError, ValueError):
            same = False
        if not same:
            _write_json(path, rec)
        mine = _read_record(home)
        if mine:
            be = backend or default_backend()
            command = build_command(args)
            if be.supported() and be.ours_command() is not None and be.ours_command() != command:
                be.write(command)
                _write_json(Path(home) / RECORD_FILE, {**mine, "command": command})
    except Exception:
        pass  # a start must never fail because of this


def _write_json(path: Path, data: dict) -> None:
    write_atomic(path, json.dumps(data, indent=2))


def _read_record(home: Path) -> dict | None:
    data = read_json(Path(home) / RECORD_FILE)
    return data if isinstance(data, dict) and data.get("ours") is True else None


# ---- the command --------------------------------------------------------------------------------
def build_command(args: list[str], *, frozen: bool | None = None, exe: str | None = None, platform: str | None = None) -> str:
    """The command line the start entry runs. Packaged: the installed trigami.exe (not the unpacked inner program of a
    onefile build). From source: this Python with -m trigami. On Windows it goes through `conhost --headless`, as the
    Start menu shortcut does, so no console window stays open."""
    from . import frozen as fz
    platform = platform or sys.platform
    is_frozen = fz.is_frozen() if frozen is None else frozen
    program = exe or fz.executable_path()
    parts = [program] if is_frozen else [program, "-m", "trigami"]
    parts += ["gui", *args]
    if platform == "win32":
        conhost = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "conhost.exe")
        parts = [conhost, "--headless", *parts]
        return subprocess.list2cmdline(parts)
    import shlex
    return " ".join(shlex.quote(p) for p in parts)


# Build 69 (items 64, 65): what counts as "starts the Trigami app". A start entry names the program (`trigami.exe`, `-m trigami`,
# `trigami gui`) and starts the app with the standalone word `gui`. The word may sit on a different line than the program name: a script
# often keeps the path in a variable (`$exe = Join-Path $env:LOCALAPPDATA "Programs\Trigami\trigami.exe"`) and starts it with
# `cmd.exe /c "`"$exe`" gui ..."`. `gui` must stand alone: `gui.log`, `run-gui.ps1` and `\gui\` do not count. A command that
# names the program with another subcommand (`share`, `worker`, ...) and no `gui` does not count; a bare `trigami.exe` in a command
# line (a Run value or shortcut with no arguments) still does.
_GUI_WORD = re.compile(r"(?<![\w.\\/:$%-])gui(?![\w.\\/-])", re.IGNORECASE)
_OTHER_SUB = re.compile(r"(?:trigami(?:\.exe)?['\",\s]+(?:-m['\",\s]+trigami['\",\s]+)?|-m['\",\s]+trigami['\",\s]+)"
                        r"(?:share|worker|job|license|pair|serve-mcp|basalt-setup|sandbox-network|tui)\b", re.IGNORECASE)


def _names_program(low: str) -> bool:
    return any(n in low for n in _NEEDLES)


def runs_trigami(command: str) -> bool:
    low = (command or "").lower().replace("\\", "/")
    if not _names_program(low):
        return False
    return bool(_GUI_WORD.search(low)) or not _OTHER_SUB.search(low)


# Build 68: a start entry that runs a script (.ps1, .cmd, .bat, .vbs) whose text launches the Trigami app counts too (a hand-made
# "Trigami web UI" logon task runs `powershell -File run-gui.ps1`, and that script starts trigami.exe). Read-only: the script
# is only read (at most 64 KB), never run, and any error means "no match".
_SCRIPT_EXTS = (".ps1", ".cmd", ".bat", ".vbs")
_SCRIPT_START = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|%[A-Za-z_][A-Za-z0-9_]*%)")
_SCRIPT_PATH = re.compile(r"^[^\"<>|?*\r\n]*?\.(?:ps1|cmd|bat|vbs)(?![\w.])", re.IGNORECASE)
_SCRIPT_MAX = 64 * 1024


def script_paths(command: str) -> list[str]:
    """Script files named in a command line (`powershell -File X.ps1`, `cmd /c X.cmd`, or X.bat run directly). Only absolute
    or %VAR% paths; stray quotes (schtasks leaves some behind) and spaces in the path are tolerated."""
    text = (command or "").replace('"', " ").replace("'", " ")
    out: list[str] = []
    for m in _SCRIPT_START.finditer(text):
        hit = _SCRIPT_PATH.match(text[m.start():])
        if hit:
            path = os.path.expandvars(hit.group(0).strip())
            if "%" not in path and path not in out:
                out.append(path)
    return out


def text_launches_trigami_app(raw: bytes) -> bool:
    """Script text that starts the Trigami app: it names trigami.exe (or `-m trigami`) and starts it with the standalone word
    `gui`, on the same line or later (the path may be in a variable, see above). A bare mention, or `share` / `worker`, does
    not count. Quotes and commas are allowed between the tokens, as in a PowerShell ArgumentList."""
    low = raw.lower()
    texts = [low.decode("latin-1")]
    if b"\x00" in low:
        texts.append(low.decode("utf-16-le", "replace"))
    for t in texts:
        if _names_program(t.replace("\\", "/")) or re.search(r"-m['\",\s]+trigami\b", t):
            if _GUI_WORD.search(t):
                return True
    return False


def script_mentions_trigami(path: str) -> bool:
    try:
        p = Path(path)
        if p.suffix.lower() not in _SCRIPT_EXTS:
            return False
        with open(p, "rb") as fh:
            raw = fh.read(_SCRIPT_MAX).lower()
    except (OSError, ValueError):
        return False
    return text_launches_trigami_app(raw)


def runs_trigami_script(command: str) -> bool:
    """The command runs a script file whose text launches the Trigami app."""
    return any(script_mentions_trigami(p) for p in script_paths(command))


# ---- backends -----------------------------------------------------------------------------------
class Backend:
    """What the OS must do. `ours_command()` is the command of the entry named VALUE_NAME (None when there is none)."""

    name = "none"

    def supported(self) -> bool:
        return False

    def ours_command(self) -> str | None:
        return None

    def ours_enabled(self) -> bool:
        """False when the system's own startup list (Windows: Settings > Apps > Startup) has switched our entry off."""
        return True

    def write(self, command: str) -> None:
        raise AutostartError("Launching at sign-in is not available on this system yet.")

    def remove(self) -> None:
        pass

    def others(self) -> list[str]:
        """Short descriptions of start entries that are not ours and run Trigami."""
        return []


class FakeBackend(Backend):
    """In memory, for tests: no registry, no task, no file."""

    name = "fake"

    def __init__(self, *, supported: bool = True, ours: str | None = None, others: list[str] | None = None) -> None:
        self._supported = supported
        self.value = ours
        self.approved = True  # the system's own on/off for the entry
        self._others = list(others or [])
        self.calls: list[tuple] = []

    def supported(self) -> bool:
        return self._supported

    def ours_command(self) -> str | None:
        return self.value

    def ours_enabled(self) -> bool:
        return self.approved

    def write(self, command: str) -> None:
        self.calls.append(("write", command))
        self.value = command
        self.approved = True

    def remove(self) -> None:
        self.calls.append(("remove",))
        self.value = None

    def others(self) -> list[str]:
        return list(self._others)


def parse_schtasks_csv(text: str) -> list[str]:
    """Names of enabled scheduled tasks that start Trigami, from `schtasks /query /fo csv /v` output: a task whose command
    runs trigami, or (build 68) a logon-triggered task that runs a script that launches the Trigami app.
    /v prints one row per trigger, so the rows of a task are merged first. Read-only. "At logon time" and "Disabled" are the
    English words schtasks prints; on a localized Windows WindowsRunKey._tasks also reads `schtasks /query /xml ONE` (parse_schtasks_xml)."""
    rows = [r for r in csv.reader(io.StringIO(text or "")) if r]
    tasks: dict[str, dict] = {}
    name_i, run_i, state_i, type_i = 1, None, None, None
    for row in rows:
        if "TaskName" in row:  # the header (repeated before each folder; localized headers fall back to a scan below)
            name_i = row.index("TaskName")
            run_i = row.index("Task To Run") if "Task To Run" in row else None
            state_i = row.index("Scheduled Task State") if "Scheduled Task State" in row else None
            type_i = row.index("Schedule Type") if "Schedule Type" in row else None
            continue
        if len(row) <= name_i:
            continue
        name = row[name_i].strip().lstrip("\\")
        if not name:
            continue
        cmd = row[run_i] if run_i is not None and run_i < len(row) else " ".join(row)
        disabled = state_i is not None and state_i < len(row) and row[state_i].strip().lower() == "disabled"
        logon = type_i is not None and type_i < len(row) and "logon" in row[type_i].lower()
        t = tasks.setdefault(name, {"cmd": cmd, "disabled": disabled, "logon": False})
        t["logon"] = t["logon"] or logon
        t["disabled"] = t["disabled"] and disabled
    return _task_hits(tasks)


def _task_hits(tasks: dict) -> list[str]:
    """Names of the enabled tasks that start the app: directly, or (logon-triggered) through a script that does."""
    out: list[str] = []
    for name, t in tasks.items():
        if t["disabled"]:
            continue
        hit = runs_trigami(t["cmd"])
        if not hit and t["logon"]:
            hit = runs_trigami_script(t["cmd"])
        if hit:
            out.append(name)
    return out


def csv_is_english(text: str) -> bool:
    """True when the /v output has the English column titles the logon rules read ("Schedule Type", "Task To Run")."""
    return "Schedule Type" in (text or "") and "Task To Run" in (text or "")


def parse_schtasks_xml(text: str) -> list[str]:
    """Same answer as parse_schtasks_csv, from `schtasks /query /xml ONE` output, which does not depend on the Windows
    language: the tag names are fixed. The output is one <Tasks> element; each <Task> follows a comment holding its name
    (a comment: backslash, then the name). A task counts when it is enabled and any of its commands starts the app, or it has a LogonTrigger
    and runs a script that starts the app. Read-only; any parse error means no match."""
    import xml.etree.ElementTree as ET
    body = re.sub(r"^\s*<\?xml[^>]*\?>", "", text or "").strip()
    if "<Task" not in body:
        return []
    try:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        parser.feed(body)
        root = parser.close()
    except ET.ParseError:
        return []

    def tag(e) -> str:
        return e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""

    def off(e) -> bool:
        return any(tag(c) == "Enabled" and (c.text or "").strip().lower() == "false" for c in e)

    tasks: dict[str, dict] = {}
    last = ""
    for node in (list(root) if tag(root) == "Tasks" else [root]):
        if node.tag is ET.Comment:
            last = (node.text or "").strip().lstrip("\\").strip()
            continue
        if tag(node) != "Task":
            continue
        enabled, logon, cmds = True, False, []
        for e in node.iter():
            t = tag(e)
            if t == "LogonTrigger" and not off(e):
                logon = True
            elif t == "Settings" and off(e):
                enabled = False
            elif t == "Exec":
                parts = {tag(c): (c.text or "").strip() for c in e}
                cmds.append((parts.get("Command", "") + " " + parts.get("Arguments", "")).strip())
        tasks[last or f"task {len(tasks) + 1}"] = {"cmd": " ".join(cmds), "disabled": not enabled, "logon": logon}
        last = ""
    return _task_hits(tasks)


def scan_run_values(values: dict, where: str, *, skip_ours: bool) -> list[str]:
    out = []
    for name, data in values.items():
        if skip_ours and name == VALUE_NAME:
            continue
        if isinstance(data, str) and (runs_trigami(data) or runs_trigami_script(data)):
            out.append(f"{where} start entry \"{name}\"")
    return out


def file_runs_trigami(path: Path) -> bool:
    """A Startup-folder item: matched by its name or by the text inside it (a .lnk keeps its target and arguments as
    plain or UTF-16 text). Nothing is launched."""
    if "trigami" in path.name.lower():
        return True
    try:
        if path.stat().st_size > 64 * 1024:
            return False
        raw = path.read_bytes().lower()
    except OSError:
        return False
    if path.suffix.lower() in _SCRIPT_EXTS:  # a script in the Startup folder itself: it must launch the app
        return text_launches_trigami_app(raw)
    if b"trigami.exe" in raw or "trigami.exe".encode("utf-16-le") in raw or b"-m trigami" in raw:
        return True
    if path.suffix.lower() == ".lnk":  # a shortcut to a script that launches Trigami
        return any(runs_trigami_script(t) for t in (raw.decode("latin-1"), raw.decode("utf-16-le", "replace")))
    return False


def _decode_output(raw: bytes) -> str:
    if b"\x00" in raw[:200]:
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("oem")  # the console code page on Windows
        except LookupError:
            return raw.decode("latin-1")


def _run_schtasks(args: list[str]) -> str:
    """The text `schtasks` prints. A query that cannot read one task may exit nonzero and still print every task it could read
    (build 69), so the output is used whenever there is any; a failure to run at all, or a timeout, gives "". Never elevated."""
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "schtasks.exe")
    try:
        done = subprocess.run([exe, *args], capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return ""
    return _decode_output(done.stdout or b"")


class WindowsRunKey(Backend):
    name = "windows-run-key"
    KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    # Windows' own Startup page switches an entry off by writing a flag here (the Run value itself stays).
    APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"

    def __init__(self, *, winreg_module=None, schtasks=None, startup_dirs=None, schtasks_xml=None) -> None:
        self._winreg = winreg_module
        self._schtasks = schtasks  # a function returning csv text; default runs schtasks
        self._schtasks_xml = schtasks_xml  # a function returning /xml text; default runs schtasks, but only when no csv fake is set
        self._startup_dirs = startup_dirs

    @property
    def wr(self):
        if self._winreg is None:
            import winreg
            self._winreg = winreg
        return self._winreg

    def supported(self) -> bool:
        return sys.platform == "win32" or self._winreg is not None

    def _values(self, hive, view: int = 0, sub: str | None = None) -> dict:
        wr = self.wr
        out: dict = {}
        try:
            with wr.OpenKey(hive, sub or self.KEY, 0, wr.KEY_READ | view) as key:
                i = 0
                while True:
                    try:
                        name, data, _t = wr.EnumValue(key, i)
                    except OSError:
                        break
                    out[name] = data
                    i += 1
        except OSError:
            pass
        return out

    def ours_command(self) -> str | None:
        val = self._values(self.wr.HKEY_CURRENT_USER).get(VALUE_NAME)
        return val if isinstance(val, str) else None

    def ours_enabled(self) -> bool:
        flag = self._values(self.wr.HKEY_CURRENT_USER, sub=self.APPROVED).get(VALUE_NAME)
        # 12 bytes; the first is 02 or 06 when on and 03 (low bit set) when the person switched it off in Windows
        return not (isinstance(flag, (bytes, bytearray)) and len(flag) >= 1 and flag[0] & 1)

    def _delete(self, sub: str) -> None:
        wr = self.wr
        try:
            with wr.OpenKey(wr.HKEY_CURRENT_USER, sub, 0, wr.KEY_SET_VALUE) as key:
                wr.DeleteValue(key, VALUE_NAME)
        except FileNotFoundError:
            pass

    def write(self, command: str) -> None:
        wr = self.wr
        with wr.CreateKeyEx(wr.HKEY_CURRENT_USER, self.KEY, 0, wr.KEY_SET_VALUE) as key:
            wr.SetValueEx(key, VALUE_NAME, 0, wr.REG_SZ, command)
        self._delete(self.APPROVED)  # the person asked for it just now: drop an old "off" flag Windows kept for this name

    def remove(self) -> None:
        self._delete(self.KEY)
        self._delete(self.APPROVED)

    def _tasks(self) -> list[str]:
        """Enabled scheduled tasks that start Trigami. Read-only, never elevated, nothing is run. The csv answer reads English
        words; when the csv does not have them (a localized Windows) or is empty, the XML answer is read too (item 64)."""
        text = self._schtasks() if self._schtasks is not None else _run_schtasks(["/query", "/fo", "csv", "/v"])
        found = parse_schtasks_csv(text)
        if csv_is_english(text):
            return found
        if self._schtasks_xml is not None:
            xml = self._schtasks_xml()
        elif self._schtasks is None:
            xml = _run_schtasks(["/query", "/xml", "ONE"])
        else:
            return found
        return list(dict.fromkeys(found + parse_schtasks_xml(xml)))

    def _startup_folders(self) -> list[Path]:
        if self._startup_dirs is not None:
            return [Path(p) for p in self._startup_dirs]
        out = []
        for env, sub in (("APPDATA", r"Microsoft\Windows\Start Menu\Programs\Startup"),
                         ("ProgramData", r"Microsoft\Windows\Start Menu\Programs\StartUp")):
            base = os.environ.get(env)
            if base:
                out.append(Path(base) / sub)
        return out

    def others(self) -> list[str]:
        wr = self.wr
        found: list[str] = []
        found += scan_run_values(self._values(wr.HKEY_CURRENT_USER), "a", skip_ours=True)
        for view in (getattr(wr, "KEY_WOW64_64KEY", 0), getattr(wr, "KEY_WOW64_32KEY", 0)):
            found += scan_run_values(self._values(wr.HKEY_LOCAL_MACHINE, view), "a computer-wide", skip_ours=False)
        for folder in self._startup_folders():
            try:
                items = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (".lnk", ".cmd", ".bat", ".url", ".vbs", ".ps1"))
            except OSError:
                continue
            found += [f"a Startup folder item \"{p.stem}\"" for p in items if file_runs_trigami(p)]
        found += [f"the scheduled task \"{t}\"" for t in self._tasks()]
        return list(dict.fromkeys(found))


class MacLaunchAgent(Backend):
    """~/Library/LaunchAgents/dev.trigami.login.plist. Written and removed as a plain file: no launchctl call, so it
    takes effect at the next sign-in and never starts anything now. Not tested on a Mac in build 67."""

    name = "mac-launch-agent"
    LABEL = "dev.trigami.login"

    def __init__(self, directory: Path | None = None) -> None:
        self.dir = Path(directory) if directory else Path.home() / "Library" / "LaunchAgents"

    @property
    def path(self) -> Path:
        return self.dir / f"{self.LABEL}.plist"

    def supported(self) -> bool:
        return sys.platform == "darwin"

    def ours_command(self) -> str | None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return None
        import plistlib
        try:
            args = plistlib.loads(text.encode("utf-8")).get("ProgramArguments")
        except Exception:
            return None
        import shlex
        return " ".join(shlex.quote(a) for a in args) if isinstance(args, list) else None

    def write(self, command: str) -> None:
        import plistlib
        import shlex
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(plistlib.dumps({
            "Label": self.LABEL, "ProgramArguments": shlex.split(command), "RunAtLoad": True, "KeepAlive": False,
            "ProcessType": "Interactive"}))

    def remove(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def others(self) -> list[str]:
        out = []
        try:
            files = sorted(self.dir.glob("*.plist"))
        except OSError:
            return out
        for p in files:
            if p.name == self.path.name:
                continue
            try:
                if runs_trigami(p.read_text(encoding="utf-8", errors="replace")):
                    out.append(f"a login item \"{p.stem}\"")
            except OSError:
                continue
        return out


class LinuxAutostart(Backend):
    """~/.config/autostart/trigami.desktop (the freedesktop autostart folder). Not tested on Linux in build 67."""

    name = "linux-autostart"

    def __init__(self, directory: Path | None = None) -> None:
        base = os.environ.get("XDG_CONFIG_HOME")
        self.dir = Path(directory) if directory else (Path(base) if base else Path.home() / ".config") / "autostart"

    @property
    def path(self) -> Path:
        return self.dir / "trigami.desktop"

    def supported(self) -> bool:
        return sys.platform.startswith("linux")

    def ours_command(self) -> str | None:
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.startswith("Exec="):
                    return line[5:]
        except OSError:
            pass
        return None

    def write(self, command: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text("[Desktop Entry]\nType=Application\nName=Trigami\nComment=Starts Trigami when you sign in\n"
                             f"Exec={command}\nTerminal=false\nX-GNOME-Autostart-enabled=true\n", encoding="utf-8")

    def remove(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def others(self) -> list[str]:
        out = []
        try:
            files = sorted(self.dir.glob("*.desktop"))
        except OSError:
            return out
        for p in files:
            if p.name == self.path.name:
                continue
            try:
                if runs_trigami(p.read_text(encoding="utf-8", errors="replace")):
                    out.append(f"an autostart item \"{p.stem}\"")
            except OSError:
                continue
        return out


def default_backend() -> Backend:
    if sys.platform == "win32":
        return WindowsRunKey()
    if sys.platform == "darwin":
        return MacLaunchAgent()
    if sys.platform.startswith("linux"):
        return LinuxAutostart()
    return Backend()


# ---- the two calls the route makes ----------------------------------------------------------------
def status(home: Path, backend: Backend | None = None) -> dict:
    be = backend or default_backend()
    launch = read_launch(home)
    out = {"supported": False, "enabled": False, "ours": False, "existing": "", "mode": launch["mode"]}
    if not be.supported():
        return out
    out["supported"] = True
    mine = _read_record(home)
    current = be.ours_command()
    out["ours"] = bool(mine) and current is not None  # the value is ours only while our record says so
    others = be.others()
    if current is not None and not out["ours"]:
        others.insert(0, f"a start entry named \"{VALUE_NAME}\" that Trigami did not make")
    if others:
        out["existing"] = others[0] + (f" (and {len(others) - 1} more)" if len(others) > 1 else "")
    # enabled: it will start at sign-in (ours and not switched off in Windows' own startup list, or someone else's entry).
    out["enabled"] = (out["ours"] and be.ours_enabled()) or bool(out["existing"])
    return out


def set(home: Path, on: bool, backend: Backend | None = None) -> dict:  # noqa: A001  (the name the route and the spec use)
    be = backend or default_backend()
    if not be.supported():
        raise AutostartError("Launching at sign-in is not available on this system yet.")
    st = status(home, be)
    if on:
        if st["existing"] and not st["ours"]:
            raise AutostartError(f"Trigami already starts at sign-in ({st['existing']}). Remove that first, or leave it as it is.")
        args = read_launch(home)["args"]
        command = build_command(args)
        be.write(command)
        _write_json(Path(home) / RECORD_FILE, {"ours": True, "backend": be.name, "value": VALUE_NAME, "command": command})
    else:
        if st["ours"]:
            be.remove()
        try:
            (Path(home) / RECORD_FILE).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return status(home, be)
