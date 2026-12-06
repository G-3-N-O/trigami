"""Word, Excel and PowerPoint files to PDF, for `view_document` (build 72).

Order: installed Microsoft Office through COM (a short PowerShell script, no window, macros forced off, a copy of the file),
then LibreOffice (`soffice --headless`, its own throwaway profile), then a plain message that says what to install, with the
document's text pulled out of the file as a fallback. Everything that touches the computer goes through `Env`, so tests run
with fakes and never start Office or LibreOffice.

Safety rules kept here:
* The caller hands in a COPY of the source, in a throwaway folder under `.trigami`. The source is never opened by Office.
* If Word, Excel or PowerPoint is already running, COM is not used for that program (it would share the person's own
  instance, and PowerPoint is single-instance). Trigami never quits or kills a program it did not start.
* The Office process this call starts is recorded by process id (the processes before and after creating the program, and the
  id the script writes down). On a time-out only that id is ended, and only when exactly one new process appeared. Never by name.
* PowerShell and LibreOffice run in a job object (jobtree) so a time-out ends their whole tree by handle.
* (Build 72 review) A file from someone else is looked at before any converter starts: its first bytes must match its ending, and a
  file that points outside itself (an outside address, a template, a linked or embedded object, a field that includes or links
  another file) is not opened in Office or LibreOffice at all, because opening it could fetch from the network. Its text is read in plain
  code instead. Windows programs are started by full path from the Windows folder, never found on PATH, and the Office program is used only
  when its machine-wide registration points into Program Files.
* The two converters share one time budget (TOTAL_TIMEOUT), so one view_document call stays bounded.
"""

from __future__ import annotations

import base64
import csv
import html
import io
import os
import re
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import jobtree, ooxmlscan
from .tools import system_exe

KIND_OF_EXT = {".docx": "word", ".doc": "word", ".xlsx": "excel", ".xls": "excel", ".pptx": "powerpoint", ".ppt": "powerpoint"}
APP_NAME = {"word": "Microsoft Word", "excel": "Microsoft Excel", "powerpoint": "Microsoft PowerPoint"}
IMAGE_NAME = {"word": "WINWORD.EXE", "excel": "EXCEL.EXE", "powerpoint": "POWERPNT.EXE"}
PROG_ID = {"word": "Word.Application", "excel": "Excel.Application", "powerpoint": "PowerPoint.Application"}
CONVERT_TIMEOUT = 120.0  # seconds, for one conversion
TOTAL_TIMEOUT = 180.0  # seconds, for Office and LibreOffice together (the second gets what is left)
MAX_SOURCE_BYTES = 100 * 1024 * 1024
TEXT_LIMIT = 20000  # characters of text-only fallback returned
_XML_READ_LIMIT = 30 * 1024 * 1024  # a part of an Office file larger than this once unpacked is skipped (zip-bomb guard)
INSTALL_HINT = ("To let Trigami look at Word, Excel and PowerPoint files, install Microsoft Office or LibreOffice (free, "
                "libreoffice.org). Trigami starts neither one unless a document is looked at.")

PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$kind = $env:TRIGAMI_DOC_KIND; $src = $env:TRIGAMI_DOC_SRC; $out = $env:TRIGAMI_DOC_OUT; $pidFile = $env:TRIGAMI_DOC_PID
$procName = @{ word = 'WINWORD'; excel = 'EXCEL'; powerpoint = 'POWERPNT' }[$kind]
$progId = @{ word = 'Word.Application'; excel = 'Excel.Application'; powerpoint = 'PowerPoint.Application' }[$kind]
$before = @(Get-Process -Name $procName -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
if ($before.Count -gt 0) { Write-Output 'BUSY'; exit 3 }
$app = $null; $doc = $null; $started = $false
try {
  $app = New-Object -ComObject $progId
  $started = $true  # none of this program ran a moment ago (BUSY above), so this instance is ours
  $new = @(Get-Process -Name $procName -ErrorAction SilentlyContinue | ForEach-Object { $_.Id } | Where-Object { $before -notcontains $_ })
  if ($new.Count -eq 1) { Set-Content -LiteralPath $pidFile -Value $new[0] -Encoding ascii }
  if ($kind -eq 'word') {
    $app.Visible = $false; $app.DisplayAlerts = 0; $app.AutomationSecurity = 3
    try { $app.Options.UpdateLinksAtOpen = $false } catch {}
    try { $app.Options.UpdateFieldsAtPrint = $false } catch {}
    try { $app.Options.UpdateLinksAtPrint = $false } catch {}
    $doc = $app.Documents.Open($src, $false, $true, $false, 'x')
    $doc.ExportAsFixedFormat($out, 17)
  } elseif ($kind -eq 'excel') {
    $app.Visible = $false; $app.DisplayAlerts = $false; $app.AutomationSecurity = 3
    try { $app.EnableEvents = $false } catch {}
    $doc = $app.Workbooks.Open($src, 0, $true, 5, 'x')
    $doc.ExportAsFixedFormat(0, $out)
  } else {
    $app.AutomationSecurity = 3
    # PowerPoint's object model has no switch for updating linked files or pictures at open (there is no UpdateLinks argument on
    # Presentations.Open), so only macros (AutomationSecurity) and alerts are controlled here; Trigami's own scan of the file is the
    # other line, and a file that fails it is opened only when the person chose Braveheart "open all".
    try { $app.DisplayAlerts = 1 } catch {}
    $doc = $app.Presentations.Open($src, -1, 0, 0)
    $doc.SaveAs($out, 32)
  }
} catch {
  Write-Output ('ERROR ' + $_.Exception.Message)
  exit 2
} finally {
  try { if ($doc -ne $null) { if ($kind -eq 'powerpoint') { $doc.Close() } else { $doc.Close($false) } } } catch {}
  # Quit only an instance this script started (no Office process existed before it) and only when it has no document open at all.
  try {
    if ($app -ne $null -and $started) {
      $left = if ($kind -eq 'word') { $app.Documents.Count } elseif ($kind -eq 'excel') { $app.Workbooks.Count } else { $app.Presentations.Count }
      if ($left -eq 0) { $app.Quit() }
    }
  } catch {}
}
"""


@dataclass
class RunOutcome:
    returncode: int | None
    stdout: str = ""
    timed_out: bool = False


def _tasklist_pids(image: str) -> set[int]:
    """Process ids of every running program with this image name (a read-only listing)."""
    try:
        done = subprocess.run([system_exe("System32", "tasklist.exe"), "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                              timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return set()
    out: set[int] = set()
    for row in csv.reader(io.StringIO(done.stdout or "")):
        if len(row) >= 2 and row[0].lower() == image.lower() and row[1].isdigit():
            out.add(int(row[1]))
    return out


def _kill_pid(pid: int, image: str) -> bool:
    """End one process (and what it started) by id, after checking that this id still belongs to `image`."""
    if pid not in _tasklist_pids(image):
        return False
    try:
        subprocess.run([system_exe("System32", "taskkill.exe"), "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _program_files() -> list[str]:
    out: list[str] = []
    for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        v = os.environ.get(name)
        if v:
            norm = os.path.normcase(os.path.normpath(v))
            if norm not in out:
                out.append(norm)
    return out


def _server_exe(command: str) -> str:
    """The program path inside a LocalServer32 command line (quoted, or up to the .exe), environment names expanded."""
    text = os.path.expandvars(str(command or "").strip())
    if text.startswith('"'):
        end = text.find('"', 1)
        return text[1:end] if end > 0 else text[1:]
    m = re.match(r"(?is)(.*?\.exe)(?:\s|$)", text)
    return m.group(1) if m else text


def under_program_files(command: str, folders: list[str] | None = None) -> bool:
    """True when the program a registration names lies inside Program Files (or Program Files (x86)), with no `..` in the way."""
    exe = _server_exe(command)
    if not exe or ".." in exe.replace("\\", "/").split("/"):
        return False
    norm = os.path.normcase(os.path.normpath(exe))
    return any(norm.startswith(f.rstrip("\\") + "\\") for f in (folders if folders is not None else _program_files()))


def _reg_read(hive: int, subkey: str, view: int = 0) -> str | None:
    """The default value of a registry key, or None when the key (or the value) is not there."""
    try:
        import winreg
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | view) as key:
            return str(winreg.QueryValueEx(key, "")[0])
    except (OSError, ImportError):
        return None


def _reg_exists(hive: int, subkey: str, view: int = 0) -> bool:
    try:
        import winreg
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | view):
            return True
    except (OSError, ImportError):
        return False


def _office_registered(kind: str) -> bool:
    """True when this program's COM registration is the machine-wide one and its server program is inside Program Files. A per-user
    registration (HKCU) that overrides the class, or a server anywhere else, is a planted program: COM is not used then."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
    except ImportError:
        return False
    prog = PROG_ID[kind]
    # the current user's own registration overrides the machine's, in either registry view: a key in either one refuses
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        if _reg_exists(winreg.HKEY_CURRENT_USER, "SOFTWARE\\Classes\\" + prog, view):
            return False
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        clsid = _reg_read(winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\Classes\\" + prog + "\\CLSID", view)
        if not clsid or not re.fullmatch(r"\{[0-9A-Fa-f-]{36}\}", clsid.strip()):
            continue
        clsid = clsid.strip()
        for both in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            if _reg_exists(winreg.HKEY_CURRENT_USER, "SOFTWARE\\Classes\\CLSID\\" + clsid, both):
                return False
        server = _reg_read(winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\Classes\\CLSID\\" + clsid + "\\LocalServer32", view)
        if server and under_program_files(server):
            return True
    return False


def _find_soffice() -> str | None:
    """LibreOffice's soffice.exe, found without starting it: the machine-wide registry (HKLM only), then the Program Files folders. Never
    the current user's registry, which a program running as the user could point anywhere."""
    if sys.platform != "win32":
        return None
    found: list[str] = []
    try:
        import winreg
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            v = _reg_read(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\LibreOffice\UNO\InstallPath", view)
            if v:
                found.append(v)
    except ImportError:
        pass
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            found.append(str(Path(base) / "LibreOffice" / "program"))
    for folder in found:
        exe = Path(folder) / "soffice.exe"
        if exe.is_file():
            return str(exe)
    return None


def _inside(path: Path | str, folder: Path | str) -> bool:
    try:
        p = os.path.normcase(os.path.realpath(path))
        f = os.path.normcase(os.path.realpath(folder))
    except (OSError, ValueError):
        return True  # cannot tell: treated as inside, so the program is refused
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def user_writable_folders() -> list[Path]:
    """The current user's own folders (profile, app data, temp): a program that lives there was not put there by an installer."""
    out: list[Path] = []
    for name in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        v = os.environ.get(name)
        if v:
            out.append(Path(v))
    return out


def _run(argv: list[str], env_vars: dict[str, str], timeout: float) -> RunOutcome:
    """Start a program in a job object, wait up to `timeout`, and end its whole tree when it takes longer."""
    env = {**os.environ, **env_vars}
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "env": env, "text": True,
          "encoding": "utf-8", "errors": "replace"}
    if sys.platform == "win32":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc, job, _note = jobtree.spawn(argv, **kw)
    except OSError as exc:
        return RunOutcome(None, f"could not start: {type(exc).__name__}")
    try:
        out, _ = proc.communicate(timeout=timeout)
        return RunOutcome(proc.returncode, out or "")
    except subprocess.TimeoutExpired:
        if job is not None:
            job.terminate()
        else:
            proc.kill()
        try:
            out, _ = proc.communicate(timeout=10)
        except Exception:  # noqa: BLE001
            out = ""
        return RunOutcome(None, out or "", timed_out=True)
    finally:
        if job is not None:
            job.close()


@dataclass
class Env:
    """Everything that touches the computer. Tests replace these; the defaults are the real ones."""
    list_pids: Callable[[str], set[int]] = _tasklist_pids
    kill_pid: Callable[[int, str], bool] = _kill_pid
    office_registered: Callable[[str], bool] = _office_registered
    find_soffice: Callable[[], str | None] = _find_soffice
    run: Callable[[list[str], dict[str, str], float], RunOutcome] = _run
    sleep: Callable[[float], None] = time.sleep
    powershell: str = ""  # empty: the real one, by full path under the Windows folder
    clock: Callable[[], float] = time.monotonic

    def powershell_path(self) -> str:
        return self.powershell or system_exe("System32", "WindowsPowerShell", "v1.0", "powershell.exe")


@dataclass
class Conversion:
    pdf: Path | None
    message: str = ""  # why there is no PDF, or a note about how it was made
    via: str = ""      # "microsoft-office" or "libreoffice"
    notes: list[str] = field(default_factory=list)
    hint: bool = False     # True when there is no PDF because no converter was usable: then (and only then) say what to install
    refused: bool = False  # True when the file was not handed to any converter (wrong first bytes, or it points outside itself)


def _tail(text: str, limit: int = 200) -> str:
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    return (lines[-1] if lines else "")[:limit]


def _via_office(kind: str, copy: Path, workdir: Path, env: Env, timeout: float, before: set[int]) -> Conversion:
    image, app = IMAGE_NAME[kind], APP_NAME[kind]
    pdf = workdir / "office-out.pdf"
    pid_file = workdir / "office.pid"
    encoded = base64.b64encode(PS_SCRIPT.encode("utf-16-le")).decode("ascii")
    argv = [env.powershell_path(), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", encoded]
    # PSMODULEPATH (upper case: that is how Windows names it in os.environ, so there is one key, not two) is pinned to the modules that
    # ship with Windows PowerShell, so a module folder put in the person's own environment is never loaded by the script.
    modules = system_exe("System32", "WindowsPowerShell", "v1.0", "Modules")
    outcome = env.run(argv, {"TRIGAMI_DOC_KIND": kind, "TRIGAMI_DOC_SRC": str(copy), "TRIGAMI_DOC_OUT": str(pdf),
                             "TRIGAMI_DOC_PID": str(pid_file), "PSMODULEPATH": modules}, timeout)
    reported: int | None = None
    try:
        text = pid_file.read_text(encoding="ascii").strip()
        reported = int(text) if text.isdigit() else None
    except (OSError, ValueError):
        reported = None
    # The program must be gone (Quit ran). Give it a moment, then end what is left, but only the one process this call started.
    new = set(env.list_pids(image)) - set(before)
    waited = 0.0
    while new and not outcome.timed_out and waited < 5.0:
        env.sleep(0.5)
        waited += 0.5
        new = set(env.list_pids(image)) - set(before)
    ours = reported is not None and new == {reported}
    left_note = ""
    if new:
        if ours:
            env.kill_pid(reported, image)  # type: ignore[arg-type]
        else:
            left_note = f" Trigami could not tell which {app} process it started, so it left {app} running."
    if outcome.timed_out:
        return Conversion(None, f"{app} took longer than {int(timeout)} seconds to make the PDF, so Trigami stopped it." + left_note)
    if outcome.returncode == 3 or "BUSY" in outcome.stdout:
        return Conversion(None, f"{app} is already open on this computer, so Trigami did not use it.")
    if outcome.returncode == 0 and pdf.is_file() and pdf.stat().st_size > 0:
        return Conversion(pdf, via="microsoft-office")
    detail = _tail(outcome.stdout.replace("ERROR ", "", 1)) if outcome.stdout else ""
    return Conversion(None, f"{app} could not make a PDF of this file" + (f" ({detail})" if detail else "") + "." + left_note)


def _file_url(path: Path) -> str:
    return Path(path).resolve().as_uri()


LO_MACRO_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>1</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableActiveContent" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
"""


def write_lo_macro_lock(profile: Path) -> None:
    """Macros off in LibreOffice's private profile (the equivalent of Office's AutomationSecurity = 3): the very high security level and
    macro execution disabled, written before soffice starts so it reads them on its first launch. Raises when it cannot be written."""
    user = Path(profile) / "user"
    user.mkdir(parents=True, exist_ok=True)
    (user / "registrymodifications.xcu").write_text(LO_MACRO_SETTINGS, encoding="utf-8")


def _via_soffice(soffice: str, copy: Path, workdir: Path, env: Env, timeout: float) -> Conversion:
    outdir = workdir / "lo-out"
    profile = workdir / "lo-profile"
    outdir.mkdir(parents=True, exist_ok=True)
    profile.mkdir(parents=True, exist_ok=True)
    try:
        write_lo_macro_lock(profile)
    except OSError:
        return Conversion(None, "Trigami could not turn macros off in LibreOffice's private profile, so it did not start LibreOffice.")
    argv = [soffice, "--headless", "--norestore", "--nolockcheck", "--nodefault", "--nologo", f"-env:UserInstallation={_file_url(profile)}",
            "--convert-to", "pdf", "--outdir", str(outdir), str(copy)]
    outcome = env.run(argv, {}, timeout)  # the run kills only its own job (soffice.exe and the soffice.bin it started) on a time-out
    pdf = outdir / (copy.stem + ".pdf")
    if outcome.timed_out:
        return Conversion(None, f"LibreOffice took longer than {int(timeout)} seconds to make the PDF, so Trigami stopped it.")
    if outcome.returncode == 0 and pdf.is_file() and pdf.stat().st_size > 0:
        return Conversion(pdf, via="libreoffice")
    return Conversion(None, "LibreOffice could not make a PDF of this file.")


def convert(ext: str, copy: Path, workdir: Path, env: Env | None = None, timeout: float = CONVERT_TIMEOUT,
            blocked_roots=(), total: float = TOTAL_TIMEOUT, own: bool = False, scanned: bool = False) -> Conversion:
    """A PDF of `copy` (a throwaway copy inside `workdir`), or the plain reason there is none. Office and LibreOffice share the `total`
    budget (the second one gets what the first left). `own` is True only for an old-format file write_file made in this run. `blocked_roots` are folders (the project's roots) a LibreOffice found inside is not used from."""
    env = env or Env()
    kind = KIND_OF_EXT.get(ext.lower())
    if kind is None:
        return Conversion(None, "That kind of file is not one Trigami can turn into pages.")
    reason = "" if scanned else inspect_source(ext, copy, own=own)  # `scanned`: the caller already ran the scanner and decided (docview, Braveheart "open all")
    if reason:
        return Conversion(None, refusal_message(reason), refused=True)
    started = env.clock()

    def left() -> float:
        return max(1.0, min(timeout, total - (env.clock() - started)))

    notes: list[str] = []
    tried_and_failed = False  # a converter ran and could not do it (so installing another program is not the answer)
    if env.office_registered(kind):
        before = set(env.list_pids(IMAGE_NAME[kind]))
        if before:
            notes.append(f"{APP_NAME[kind]} is already open on this computer, so Trigami did not use it (it never closes your own windows).")
        else:
            res = _via_office(kind, copy, workdir, env, left(), before)
            if res.pdf is not None:
                return res
            notes.append(res.message)
            tried_and_failed = True
    soffice = env.find_soffice()
    # A program inside Program Files is the installer's, whatever roots the person allowed (a root like C:\ contains it, but only an
    # administrator can put a file there); anywhere else it must not lie in the project, an allowed root or the user's own folders.
    if soffice and not under_program_files(soffice) and any(_inside(soffice, f) for f in [*blocked_roots, *user_writable_folders()]):
        notes.append("LibreOffice was found inside your project or user folders, not in Program Files, so Trigami did not use it.")
        soffice = None
    if soffice:
        if env.clock() - started >= total:
            notes.append("There was no time left to try LibreOffice.")
            return Conversion(None, " ".join(n for n in notes if n), notes=notes)
        res = _via_soffice(soffice, copy, workdir, env, left())
        if res.pdf is not None:
            res.notes = notes
            return res
        notes.append(res.message)
        tried_and_failed = True
    else:
        notes.append("LibreOffice was not found.")
    return Conversion(None, " ".join(n for n in notes if n), notes=notes, hint=not tried_and_failed)


# ---- looking at a file before a converter touches it ---------------------------------------------------------------------------
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
LEGACY_EXT = (".doc", ".xls", ".ppt")
OOXML_EXT = (".docx", ".xlsx", ".pptx")
_LEGACY_NEEDLES = (b"includepicture", b"includetext", b"ddeauto", b"http://", b"https://", b"file:", b"\\\\")


def _scan_legacy(path: Path) -> str:
    needles = []
    for n in _LEGACY_NEEDLES:
        needles.append(n)
        needles.append(n.decode("ascii").encode("utf-16-le"))
    keep = max(len(n) for n in needles) + 4
    tail = b""
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(4 * 1024 * 1024)
                if not chunk:
                    break
                blob = (tail + chunk).lower()
                if any(n in blob for n in needles):
                    return "contains an address, a file name or a field that includes or links another file"
                tail = blob[-keep:]
    except OSError:
        return "could not be checked"
    return ""


LEGACY_NOT_OWN = "is an old-format file (.doc, .xls or .ppt) that was not made in this task"


def inspect_source(ext: str, path: Path, own: bool = False) -> str:
    """'' when the file may be handed to Office or LibreOffice, else the plain reason it may not. The first bytes must match the ending
    (an RTF or HTML page saved as .doc is refused). A .docx, .xlsx or .pptx goes through the allowlist reader (ooxmlscan.py): anything it
    does not know is refused. An old binary file (.doc, .xls, .ppt) is never handed on unless `own` (write_file made it in this run) and
    its bytes pass the byte scan: its fields cannot be read by plain code, so a file from elsewhere only gets its text message."""
    ext = ext.lower()
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except OSError:
        return "could not be read"
    if ext in LEGACY_EXT:
        if head[:8] != OLE2_MAGIC:
            return f"does not start like a real {ext} file (it may be another kind of file saved with that ending)"
        if not own:
            return LEGACY_NOT_OWN
        return _scan_legacy(path)
    if ext in OOXML_EXT:
        if head[:4] != ZIP_MAGIC:
            return f"does not start like a real {ext} file (it may be another kind of file saved with that ending)"
        return ooxmlscan.scan(ext, path)
    return ""


def refusal_message(reason: str) -> str:
    if reason == LEGACY_NOT_OWN:
        return ("Trigami did not open this old-format file (.doc, .xls or .ppt) in Word, Excel, PowerPoint or LibreOffice, because a file from "
                "somewhere else in that format cannot be checked for links to other files. Pictures of old-format files from elsewhere are not "
                "drawn. Save it as .docx, .xlsx or .pptx (File, Save As) and look at that one.")
    return (f"Trigami did not open this file in Word, Excel, PowerPoint or LibreOffice because it {reason}. A file like that could make the "
            "program fetch things from the network or read other files. Pictures of its pages are not available for this file.")


# ---- text only (no Office, no LibreOffice, or a model that cannot see) ---------------------------------------------------------
def _part(zf: zipfile.ZipFile, name: str) -> str:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return ""
    if info.file_size > _XML_READ_LIMIT:
        return ""
    with zf.open(info) as fh:
        return fh.read(_XML_READ_LIMIT + 1).decode("utf-8", "replace")


def _unescape(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _docx_text(zf: zipfile.ZipFile) -> str:
    xml = _part(zf, "word/document.xml")
    paras = []
    for para in re.split(r"</w:p>", xml):
        para = re.sub(r"<w:tab\s*/>", "<w:t>\t</w:t>", para)
        para = re.sub(r"<w:(?:br|cr)\b[^>]*/>", "<w:t>\n</w:t>", para)
        bits = re.findall(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", para, re.S)
        line = "".join(html.unescape(b) for b in bits).strip()
        if line:
            paras.append(line)
    return "\n".join(paras)


def _xlsx_text(zf: zipfile.ZipFile) -> str:
    shared = []
    for si in re.findall(r"<si\b[^>]*>(.*?)</si>", _part(zf, "xl/sharedStrings.xml"), re.S):
        shared.append("".join(html.unescape(t) for t in re.findall(r"<t(?:\s[^>]*)?>(.*?)</t>", si, re.S)))
    names = re.findall(r"<sheet\b[^>]*\bname=\"([^\"]*)\"", _part(zf, "xl/workbook.xml"))
    sheets = sorted((n for n in zf.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                    key=lambda n: int(re.findall(r"\d+", n)[-1]))
    out = []
    for i, sheet in enumerate(sheets):
        title = html.unescape(names[i]) if i < len(names) else f"Sheet {i + 1}"
        out.append(f"== {title} ==")
        rows = 0
        for row in re.findall(r"<row\b[^>]*>(.*?)</row>", _part(zf, sheet), re.S):
            cells = []
            for attrs, body in re.findall(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                kind = re.search(r"\bt=\"(\w+)\"", attrs)
                kind = kind.group(1) if kind else "n"
                if kind == "inlineStr":
                    val = "".join(html.unescape(t) for t in re.findall(r"<t(?:\s[^>]*)?>(.*?)</t>", body, re.S))
                else:
                    m = re.search(r"<v>(.*?)</v>", body or "", re.S)
                    val = html.unescape(m.group(1)) if m else ""
                    if kind == "s" and val.isdigit() and int(val) < len(shared):
                        val = shared[int(val)]
                cells.append(val)
            if any(c.strip() for c in cells):
                out.append("\t".join(cells).rstrip())
                rows += 1
            if rows >= 200:
                out.append("[more rows left out]")
                break
    return "\n".join(out)


def _pptx_text(zf: zipfile.ZipFile) -> str:
    slides = sorted((n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda n: int(re.findall(r"\d+", n)[-1]))
    out = []
    for i, name in enumerate(slides, 1):
        lines = []
        for para in re.split(r"</a:p>", _part(zf, name)):
            bits = re.findall(r"<a:t(?:\s[^>]*)?>(.*?)</a:t>", para, re.S)
            line = "".join(html.unescape(b) for b in bits).strip()
            if line:
                lines.append(line)
        out.append(f"== Slide {i} ==\n" + "\n".join(lines))
    return "\n".join(out)


def text_only(path: Path, ext: str) -> str:
    """The text of a .docx, .xlsx or .pptx file ('' for anything else, and for an old binary .doc, .xls or .ppt)."""
    ext = ext.lower()
    reader = {".docx": _docx_text, ".xlsx": _xlsx_text, ".pptx": _pptx_text}.get(ext)
    if reader is None:
        return ""
    try:
        with zipfile.ZipFile(path) as zf:
            text = reader(zf)
    except (OSError, zipfile.BadZipFile, RuntimeError):
        return ""
    text = text.strip()
    if len(text) > TEXT_LIMIT:
        text = text[:TEXT_LIMIT] + "\n[text cut here]"
    return text
