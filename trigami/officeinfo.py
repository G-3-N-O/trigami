"""Build 72 (1.14.0), feature C: is Microsoft Office or LibreOffice installed? Read only, never launches anything.

Detection reads the registry (the Word, Excel and PowerPoint ProgIDs under HKEY_CLASSES_ROOT, the App Paths keys, LibreOffice's UNO
install path) and checks that a program file exists. It never starts Word, Excel, PowerPoint or LibreOffice, never imports a COM
library and runs no subprocess. The answer is cached for the life of the process; `get(refresh=True)` looks again.

The model sees ONE short line about this, and only when the task is about documents and the built-in "office-documents" skill is
available (`capability_line`). Nothing else in the system changes because Office is installed.
"""

from __future__ import annotations

import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

SKILL_NAME = "office-documents"
LINE_PREFIX = "Office on this computer:"  # the capability line starts with this (fallback._scrub_skill_text strips it from a hand-off)
_APPS = (  # key, ProgID, App Paths exe name, label
    ("word", "Word.Application", "WINWORD.EXE", "Word"),
    ("excel", "Excel.Application", "EXCEL.EXE", "Excel"),
    ("powerpoint", "PowerPoint.Application", "POWERPNT.EXE", "PowerPoint"),
)
_APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
_LO_KEYS = (r"SOFTWARE\LibreOffice\UNO\InstallPath", r"SOFTWARE\WOW6432Node\LibreOffice\UNO\InstallPath")
_LO_USUAL = (r"%ProgramFiles%\LibreOffice\program\soffice.exe", r"%ProgramFiles(x86)%\LibreOffice\program\soffice.exe")

# Words that make a task "about documents". Deliberately plain: a task that never names an Office program, a PDF, a spreadsheet, a file
# ending of one of them or a document file ("document the API" is about code) gets no line.
_DOC_WORDS = re.compile(
    r"\b(?:(?:ms|microsoft)\s+(?:word|office|excel|powerpoint)|word\s+(?:doc\w*|file|template)|excel|powerpoint|power\s*point|libreoffice|"
    r"office\s+(?:file|documents?|doc\w*|suite|365)|docx|xlsx?|pptx?|csv|pdfs?|spreadsheets?|worksheets?|workbooks?|slide\s*deck|presentations?|"
    r"(?:file|report|letter|word|contract|memo|resume)\s+documents?|documents?\s+(?:file|report|letter|template|to\s+pdf|in\s+word))\b|"
    r"\.doc\b", re.IGNORECASE)


@dataclass(frozen=True)
class OfficeInfo:
    word: bool = False
    excel: bool = False
    powerpoint: bool = False
    libreoffice: bool = False
    versions: dict = field(default_factory=dict)  # key -> version text when cheaply known ("16", "7.6")

    def installed(self) -> list[str]:
        out = [label for key, _p, _e, label in _APPS if getattr(self, key)]
        if self.libreoffice:
            out.append("LibreOffice")
        return out

    def missing(self) -> list[str]:
        out = [label for key, _p, _e, label in _APPS if not getattr(self, key)]
        if not self.libreoffice:
            out.append("LibreOffice")
        return out

    def any(self) -> bool:
        return bool(self.installed())


NOTHING = OfficeInfo()


def _query(winreg, root, sub: str, name: str = ""):
    try:
        with winreg.OpenKey(root, sub, 0, getattr(winreg, "KEY_READ", 0x20019)) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _key_exists(winreg, root, sub: str) -> bool:
    try:
        with winreg.OpenKey(root, sub, 0, getattr(winreg, "KEY_READ", 0x20019)):
            return True
    except OSError:
        return False


def _exe_of(raw) -> str:
    """The program path inside an App Paths default value (it may be quoted)."""
    return str(raw or "").strip().strip('"')


def detect(winreg_module=None, exists=None, platform: str | None = None, environ=None) -> OfficeInfo:
    """Look now (no cache). `winreg_module`, `exists` (a path test) and `platform` are for tests; nothing here starts a program."""
    if (platform or sys.platform) != "win32":
        return NOTHING
    try:
        wr = winreg_module
        if wr is None:
            import winreg as wr  # type: ignore[no-redef]
        exists = exists or (lambda p: os.path.isfile(p))
        env = environ if environ is not None else os.environ
        found: dict[str, bool] = {}
        versions: dict[str, str] = {}
        for key, progid, exe, _label in _APPS:
            ok = False
            for hive in (wr.HKEY_LOCAL_MACHINE, wr.HKEY_CURRENT_USER):  # App Paths, machine wide and per user
                for sub in (rf"{_APP_PATHS}\{exe}", rf"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\{exe}"):
                    raw = _query(wr, hive, sub)
                    if raw is not None and exists(_exe_of(raw)):
                        ok = True
            if not ok:  # the ProgID alone (a stale one is possible, so it needs a server path that exists)
                if _key_exists(wr, wr.HKEY_CLASSES_ROOT, rf"{progid}\CLSID"):
                    ok = _com_server_exists(wr, progid, exists)
            found[key] = ok
            if ok:
                cur = _query(wr, wr.HKEY_CLASSES_ROOT, rf"{progid}\CurVer")  # "Word.Application.16"
                m = re.search(r"\.(\d+)$", str(cur or ""))
                if m:
                    versions[key] = m.group(1)
        lo = False
        for sub in _LO_KEYS:
            raw = _query(wr, wr.HKEY_LOCAL_MACHINE, sub)
            if raw and exists(os.path.join(str(raw), "soffice.exe")):
                lo = True
        if not lo:
            for tpl in _LO_USUAL:
                p = re.sub(r"%([^%]+)%", lambda m: env.get(m.group(1), ""), tpl)
                if not p.startswith("\\") and exists(p):
                    lo = True
        return OfficeInfo(found["word"], found["excel"], found["powerpoint"], lo, versions)
    except Exception:
        return NOTHING


def _com_server_exists(wr, progid: str, exists) -> bool:
    clsid = _query(wr, wr.HKEY_CLASSES_ROOT, rf"{progid}\CLSID")
    if not clsid:
        return False
    for sub in (rf"CLSID\{clsid}\LocalServer32", rf"CLSID\{clsid}\InprocServer32"):
        raw = str(_query(wr, wr.HKEY_CLASSES_ROOT, sub) or "").strip()
        if raw:
            exe = raw.split('"')[1] if raw.startswith('"') and raw.count('"') >= 2 else raw.split(" /")[0]
            if exists(exe):
                return True
    return False


_lock = threading.Lock()
_cache: OfficeInfo | None = None


def get(refresh: bool = False) -> OfficeInfo:
    """The cached answer for this process; `refresh=True` looks again."""
    global _cache
    with _lock:
        if _cache is None or refresh:
            _cache = detect()
        return _cache


def reset_cache(value: OfficeInfo | None = None) -> None:
    """Forget the cached answer (tests pin one with `value`)."""
    global _cache
    with _lock:
        _cache = value


def active(info: OfficeInfo | None = None) -> bool:
    """True when the built-in office skill is in use: at least one of Word, Excel, PowerPoint or LibreOffice is installed."""
    return (info or get()).any()


def mentions_documents(text: object) -> bool:
    return bool(_DOC_WORDS.search(str(text or "")[:4000]))


def capability_line(task: object, info: OfficeInfo | None = None) -> str:
    """The one line for the model, or "" when nothing is installed or the task is not about documents. Words only."""
    info = info or get()
    if not info.any() or not mentions_documents(task):
        return ""
    have = ", ".join(info.installed())
    return (f"{LINE_PREFIX} {have} installed. A new Office file: make_spreadsheet (.xlsx), make_document (.docx) or make_slides (.pptx). "
            f"To edit or check one: skill_view {SKILL_NAME}.")


def summary(info: OfficeInfo | None = None) -> dict:
    info = info or get()
    return {"installed": info.installed(), "missing": info.missing(), "versions": dict(info.versions)}


def _selftest() -> None:  # pragma: no cover - a convenience for a person at a terminal
    print(summary(detect()), Path(__file__).name)


if __name__ == "__main__":  # pragma: no cover
    _selftest()
