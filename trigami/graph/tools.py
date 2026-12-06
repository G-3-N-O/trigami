"""The model's Microsoft 365 tools and the rules Trigami (not the model) enforces on them.

Read tools:  graph_whoami, graph_files_list, graph_files_search, graph_file_info, graph_file_download, graph_excel_read.
Write tools: graph_file_upload, graph_excel_write.
There is NO delete, move, rename, copy, share or permission tool, and none can be reached through these.

Write confinement is checked here, at the moment of the write, whatever the safety profile (Braveheart included): the target's drive
must be the write folder's drive and, walking parentReference IDs up from the target (or from the folder a new file goes into), the
write folder's item ID must be reached. IDs are compared exactly (case counts); names and paths the model types are never trusted for
that decision. The "full write" switch lifts only the folder limit. Whether a write ASKS depends on the safety profile (the normal
profile asks every time; the trusted-machine profile and Braveheart do not, except after the assistant read a page in the person's own
browser): the policy decides that, never this file.

Content read from Microsoft is handled exactly like content read with read_file: it is in the chat, it goes to the model in use, and the
fallback hand-off, private mode and the advisor treat it by the rules they apply to every file the assistant reads (a test holds this)."""

from __future__ import annotations

import json
import os
import re
import secrets
from pathlib import Path
from urllib.parse import quote

from . import GraphError
from . import config as C
from .client import REDIRECTS, redirect_location
from .preview import clean as _show
from .untrusted import wrap as _wrap_data

# Files that run or carry macros, or open something else, are never downloaded this way (checked on the last suffix, case-folded).
PROGRAM_SUFFIXES = frozenset((
    ".exe", ".dll", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".scr", ".lnk", ".py", ".pyw", ".sh", ".jar", ".hta", ".com", ".reg",
    ".docm", ".dotm", ".xlsm", ".xltm", ".xlam", ".pptm", ".potm", ".ppam", ".wsf", ".wsh", ".psm1", ".psd1", ".cpl", ".msc", ".url",
    ".appref-ms", ".scf", ".vbe", ".jse",
    ".xlsb", ".xla", ".ppsm", ".sldm", ".xls", ".doc", ".ppt", ".dot", ".xlt", ".pps", ".pot", ".iso", ".vhd", ".vhdx", ".chm", ".msix",
    ".appx", ".pif", ".xll", ".wsc", ".sct", ".inf", ".library-ms", ".settingcontent-ms"))   # 1.22.0 security review: old Office formats and more program types

READ_TOOLS = ("graph_whoami", "graph_files_list", "graph_files_search", "graph_file_info", "graph_file_download", "graph_excel_read")
WRITE_TOOLS = ("graph_file_upload", "graph_excel_write", "graph_share_link")
OUTWARD_FILE_TOOLS = ("graph_share_link",)       # asks first whatever the profile (see outward.py)
M365_TOOLS = ("mail_folders", "mail_search", "mail_read", "mail_draft", "mail_send", "calendar_list", "calendar_free", "calendar_create",
              "calendar_update", "calendar_cancel", "teams_list", "teams_read", "teams_post")
ALL_TOOLS = READ_TOOLS + WRITE_TOOLS

UPLOAD_CAP = 4 * 1024 * 1024          # up to this size one request; bigger files use an upload session (a second host, no bearer token)
LARGE_UPLOAD_CAP = 250 * 1024 * 1024
CHUNK = 32 * 327_680                  # 10 MiB, a multiple of 320 KiB as Microsoft requires
DOWNLOAD_CAP = 50 * 1024 * 1024
LIST_CAP = 200
WALK_DEPTH = 64
EXCEL_CELLS = 5000
EXCEL_READ_ROWS = 500

_RESERVED = re.compile(r"(?i)^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$")
_BAD_CHARS = re.compile(r"[<>:\"|?*\x00-\x1f\\/]")
_ADDR = re.compile(r"(?i)^([A-Z]{1,3})([0-9]{1,7})(?::([A-Z]{1,3})([0-9]{1,7}))?$")
_SHEET_BAD = re.compile(r"[\[\]*?/\\:\x00-\x1f']")
_TABLE = re.compile(r"^[A-Za-z0-9_. ]{1,255}$")
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_FUNC_CALL = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*)\s*\(")
_ADDRESS_IN_TEXT = re.compile(r"//|\\\\")
FORMULA_MAX = 8192

# The worksheet functions a formula written through set_formulas may call: arithmetic, statistics, text, dates, lookups and logic. Anything
# else (IMAGE, WEBSERVICE, HYPERLINK, FILTERXML, RTD, CALL, REGISTER, LAMBDA and LET, INDIRECT, ...) is refused: a formula can reach the network
# or another workbook only through a function that is not on this list or through a [workbook] reference, a // address or a UNC path.
SAFE_FUNCTIONS = frozenset("""
SUM AVERAGE MIN MAX COUNT COUNTA COUNTBLANK COUNTIF COUNTIFS SUMIF SUMIFS AVERAGEIF AVERAGEIFS SUMPRODUCT PRODUCT MEDIAN MODE.SNGL MODE
STDEV.S STDEV.P STDEV VAR.S VAR.P VAR RANK.EQ RANK LARGE SMALL PERCENTILE QUARTILE MAXIFS MINIFS
ROUND ROUNDUP ROUNDDOWN ABS INT MOD POWER SQRT SIGN CEILING FLOOR TRUNC EXP LN LOG LOG10 PI
IF IFS IFERROR IFNA SWITCH AND OR NOT XOR TRUE FALSE
XLOOKUP VLOOKUP HLOOKUP LOOKUP INDEX MATCH XMATCH CHOOSE ROW COLUMN ROWS COLUMNS TRANSPOSE
LEFT RIGHT MID LEN TRIM UPPER LOWER PROPER CONCAT CONCATENATE TEXTJOIN TEXT VALUE SUBSTITUTE REPLACE FIND SEARCH REPT EXACT CLEAN
DATE TODAY NOW YEAR MONTH DAY HOUR MINUTE SECOND WEEKDAY WEEKNUM EDATE EOMONTH NETWORKDAYS WORKDAY DATEDIF DAYS
UNIQUE SORT SORTBY FILTER SEQUENCE
ISBLANK ISNUMBER ISTEXT ISERROR ISNA ISLOGICAL
""".split())


def formula_problem(text: str) -> str:
    """'' when `text` (a formula, or a value that starts like one: = + - @) is safe to write, else a short reason. The text is split into
    code and quoted pieces first: a "string" may not hold an address (// or two backslashes), a 'sheet name' may not be an external path, and
    only functions on SAFE_FUNCTIONS may be called. [ ] | and backslashes outside quotes (workbook references, DDE) are refused."""
    if len(text) > FORMULA_MAX:
        return f"it is longer than {FORMULA_MAX} characters"
    if any(ord(c) < 32 for c in text):
        return "it has a control character"
    body = text[1:] if text[:1] in ("=", "+", "-", "@") else text
    code: list[str] = []
    i, n = 0, len(body)
    while i < n:
        ch = body[i]
        if ch in ('"', "'"):
            j, buf = i + 1, []
            while True:
                if j >= n:
                    return "a quote is not closed"
                if body[j] == ch:
                    if j + 1 < n and body[j + 1] == ch:
                        buf.append(ch)
                        j += 2
                        continue
                    break
                buf.append(body[j])
                j += 1
            inner = "".join(buf)
            if ch == '"':
                if _ADDRESS_IN_TEXT.search(inner):
                    return "a text in quotes holds an address (// or two backslashes)"
                code.append('""')
            else:
                if not inner or len(inner) > 31 or _SHEET_BAD.search(inner.replace("'", "")):
                    return "a sheet name in single quotes is not a plain sheet name (it may point at another workbook)"
                code.append("Q")
            i = j + 1
            continue
        if ch in "[]":
            return "it refers to another workbook or a table column with [ ]"
        if ch == "|":
            return "it has a | (a way to run a program from a cell)"
        if ch == "\\":
            return "it has a backslash outside quotes"
        if ord(ch) > 127:
            return "it has a character outside the plain keyboard set outside quotes"
        code.append(ch)
        i += 1
    flat = "".join(code)
    if "//" in flat:
        return "it has // outside quotes (an address)"
    if re.search(r"[A-Za-z0-9_.]*\.[A-Za-z0-9_.]*!", flat):
        return "it refers to a name in another workbook (Book.xlsx!Name)"
    for m in _FUNC_CALL.finditer(flat):
        name = m.group(1).upper()
        if name.startswith("_XLL."):
            return "it calls an add-in function"
        while name.startswith(("_XLFN.", "_XLWS.")):
            name = name.split(".", 1)[1]
        if name not in SAFE_FUNCTIONS:
            return f"the function {name[:40]} is not on the list of safe functions"
    if re.search(r"\)\s*\(", flat):
        return "it calls the result of an expression"
    return ""


def _bad_segment(s: str) -> str:
    if not s or s in (".", "..") or len(s) > 255:
        return "a name is empty, '.' or '..', or too long"
    if _BAD_CHARS.search(s) or s != s.rstrip(" ."):
        return "a name has a character Microsoft does not allow, or ends with a dot or space"
    return ""


def clean_segments(raw: object) -> list[str]:
    """A folder path typed as text -> its names. No '..', no '\\', no drive letters, no control characters."""
    if raw is None or raw == "":
        return []
    if not isinstance(raw, str) or len(raw) > 1000 or "\\" in raw:
        raise GraphError("The path must be text with / between the names (for example /Documents/Reports).", "bad_path")
    txt = raw.strip()
    txt = txt[1:] if txt.startswith("/") else txt
    txt = txt[:-1] if txt.endswith("/") else txt
    if not txt and raw.strip() not in ("", "/"):
        raise GraphError("The path was refused: a name is empty.", "bad_path")
    segs = txt.split("/") if txt else []
    if len(segs) > 32:
        raise GraphError("The path is too deep.", "bad_path")
    for s in segs:
        why = _bad_segment(s)
        if why:
            raise GraphError(f"The path was refused: {why}.", "bad_path")
    return segs


def valid_new_name(name: object) -> str:
    """A file name for a new file: one name, never a path. Raises GraphError."""
    if not isinstance(name, str) or not name.strip():
        raise GraphError("The file needs a name.", "bad_name")
    why = _bad_segment(name) or ("" if len(name) <= 200 else "the name is too long")
    if not why and (_RESERVED.match(name) or "_vti_" in name.lower() or name.startswith("~$")):
        why = "that name is reserved"
    if why:
        raise GraphError(f"The file name was refused: {why}.", "bad_name")
    return name


def _id(v: object, what: str) -> str:
    if not C.valid_id(v):
        raise GraphError(f"{what} is not a valid ID (copy it from a listing).", "bad_id")
    return v


def _same(a: str, b: str) -> bool:
    """IDs are compared exactly: a drive or item ID that differs only in case is a different one."""
    return bool(a) and a == b


def _q(text: str) -> str:
    return quote(text, safe="")


def mark_downloaded(path) -> None:
    """Mark a downloaded file as coming from the internet (Windows, NTFS: a Zone.Identifier stream with ZoneId=3, no referrer address), so
    Windows and Office treat it with suspicion. Best effort: a file system without streams, or any error, is ignored."""
    if os.name != "nt":
        return
    try:
        with open(str(path) + ":Zone.Identifier", "w", encoding="ascii", newline="") as fh:
            fh.write("[ZoneTransfer]\r\nZoneId=3\r\n")
    except (OSError, ValueError):
        pass


def move_without_replacing(src, dest) -> None:
    """Put the finished temp file at `dest`, and refuse (GraphError "exists") when something is already there, also when it appeared while
    the download ran. A hard link fails on an existing destination; where links are not available the rename is used (Windows refuses an
    existing destination there too)."""
    gone = GraphError("A file with that name already exists (it may have appeared while downloading). Choose a new name.", "exists")
    try:
        os.link(src, dest)
        return
    except FileExistsError:
        raise gone from None
    except OSError:
        pass
    if os.name != "nt" and os.path.lexists(dest):
        raise gone
    try:
        os.rename(src, dest)
    except FileExistsError:
        raise gone from None


class GraphTools:
    """The tools for one session. `service` is the shared GraphService; `toolbox` and `policy` are the session's."""

    def __init__(self, service, toolbox, policy, cfg: C.GraphConfig):
        self.svc, self.tb, self.policy, self.cfg = service, toolbox, policy, cfg
        self._site_drives: dict[str, str] = {}

    # ---- addressing ---------------------------------------------------------------------------------------------
    def _drive(self, args: dict) -> str:
        site = args.get("site")
        if site not in (None, ""):
            if not self.cfg.sharepoint:
                raise GraphError("SharePoint is off. Turn it on in Settings, then sign in again.", "sharepoint_off")
            if not isinstance(site, str) or not C.SITE.fullmatch(site):
                raise GraphError("The site looks like contoso.sharepoint.com:/sites/Team.", "bad_site")
            if site not in self._site_drives:
                r = self.svc.call("GET", f"/sites/{quote(site, safe=':/,.')}/drive?$select=id")
                d = r.json() if r.status == 200 else {}
                self._site_drives[site] = _id(d.get("id"), "The site's drive")
            return self._site_drives[site]
        if args.get("drive_id") not in (None, ""):
            return _id(args["drive_id"], "drive_id")
        return self.svc.my_drive_id()

    def _item_path(self, drive: str, args: dict, *, key: str = "item_id") -> str:
        """/drives/{d}/items/{id}, or /drives/{d}/root:/a/b: for a typed path. The model's path is only ever used as a lookup."""
        if args.get(key) not in (None, ""):
            return f"/drives/{drive}/items/{_id(args[key], key)}"
        segs = clean_segments(args.get("path"))
        if not segs:
            return f"/drives/{drive}/root"
        return f"/drives/{drive}/root:/" + "/".join(_q(s) for s in segs) + ":"

    @staticmethod
    def _fmt(it: dict) -> str:
        kind = "folder" if isinstance(it.get("folder"), dict) else "file"
        pr = it.get("parentReference") if isinstance(it.get("parentReference"), dict) else {}
        size = it.get("size")
        return (f"{str(it.get('name', ''))[:200]} | {kind} | {size if isinstance(size, int) else '?'} bytes | "
                f"{str(it.get('lastModifiedDateTime', ''))[:25]} | drive_id={str(pr.get('driveId', ''))[:120]} item_id={str(it.get('id', ''))[:120]}")

    def _ok(self, r, what: str) -> dict:
        if r.status in (200, 201):
            d = r.json()
            return d if isinstance(d, dict) else {}
        if r.status in (401, 403):
            raise GraphError(f"Microsoft refused {what} (the sign-in may lack a permission, or you cannot open that item).", "forbidden")
        if r.status == 404:
            raise GraphError(f"Microsoft could not find that item ({what}).", "not_found")
        if r.status == 409:
            raise GraphError(f"Microsoft reported a conflict ({what}): the name may already exist.", "conflict")
        if r.status == 413:
            raise GraphError(f"Microsoft says the data is too large ({what}).", "too_large")
        raise GraphError(f"Microsoft could not complete {what} (status {r.status}).", "failed")

    # ---- write confinement --------------------------------------------------------------------------------------
    def confine(self, drive: str, item: str, *, folder_only: bool = False) -> dict:
        """Prove that `item` (an existing item: the file to replace, or the folder a new file goes into) is inside the write folder, or
        that full write is on. Returns the item's metadata. Raises GraphError when not. Every ID is compared exactly."""
        cfg = self.cfg
        if not cfg.can_write:
            raise GraphError("Writing to Microsoft 365 is not set up. Choose a write folder in Settings.", "write_off")
        if folder_only and not (cfg.write_drive and cfg.write_item):
            raise GraphError("Sharing needs a write folder: choose one in Settings (full write alone does not allow sharing).", "write_off")
        r = self.svc.call("GET", f"/drives/{drive}/items/{item}?$select=id,name,file,folder,parentReference")
        meta = self._ok(r, "looking up the target")
        if cfg.full_write and not folder_only:
            return meta
        pr0 = meta.get("parentReference")
        own_drive = pr0.get("driveId") if isinstance(pr0, dict) else None
        if not _same(drive, cfg.write_drive) or (own_drive and not _same(str(own_drive), drive)):
            raise GraphError("That is outside the write folder (a different drive). Nothing was written.", "outside_folder")
        cur = meta
        for _ in range(WALK_DEPTH):
            if _same(str(cur.get("id", "")), cfg.write_item):
                return meta
            pr = cur.get("parentReference")
            pid = pr.get("id") if isinstance(pr, dict) else None
            pdrive = pr.get("driveId") if isinstance(pr, dict) else None
            if not isinstance(pid, str) or not pid or (pdrive and not _same(str(pdrive), drive)):
                break
            r = self.svc.call("GET", f"/drives/{drive}/items/{_id(pid, 'a parent ID')}?$select=id,parentReference")
            cur = self._ok(r, "checking the folder")
        raise GraphError("That is outside the write folder. Nothing was written.", "outside_folder")

    # ---- local file rules ---------------------------------------------------------------------------------------
    def _guard_write_target(self, raw: object) -> Path:
        """The download destination: resolved by the same path guard as write_file, then held to the workspace folder itself."""
        g = self.tb.guard
        target, why, _root, _hard = g.resolve(raw, write=True)
        if target is None:
            raise GraphError(f"The save location was refused: {why}", "path_refused")
        ws = Path(os.path.normcase(str(self.tb.root)))
        t = Path(os.path.normcase(str(target)))
        if str(target).startswith("\\\\") or not (t == ws or ws in t.parents):
            raise GraphError("Downloads are saved inside the workspace folder only.", "path_refused")
        hard = g.hard
        if hard.check(target, write=True) or hard.is_spend_path(target) or hard.is_config_path(target) or hard.is_key_path(target):
            raise GraphError("That location belongs to Trigami's own files. Choose another.", "path_refused")
        try:
            from ..projmem import FOLDER, OWNED_FILES
            if target.name.lower() in OWNED_FILES and target.parent.name.lower() == FOLDER:
                raise GraphError("That file is kept by Trigami. Choose another.", "path_refused")
        except ImportError:
            pass
        if target.exists():
            raise GraphError("A file with that name already exists. Choose a new name.", "exists")
        if os.path.splitext(target.name.rstrip(" ."))[1].lower() in PROGRAM_SUFFIXES:
            raise GraphError("Program, script, macro-enabled document and shortcut files are not downloaded this way.", "path_refused")
        return target

    def _guard_read_source(self, raw: object) -> Path:
        g = self.tb.guard
        target, why, _root, _hard = g.resolve(raw)
        if target is None:
            raise GraphError(f"The file was refused: {why}", "path_refused")
        hard = g.hard
        if str(target).startswith("\\\\") or hard.check(target, write=False) or hard.is_key_path(target) or (
                hard.is_config_path(target) and target.name.lower().startswith("gui")):
            raise GraphError("That file belongs to Trigami's own settings and cannot be uploaded.", "path_refused")
        if not target.is_file():
            raise GraphError("That is not a file.", "not_file")
        return target

    # ---- the tools ----------------------------------------------------------------------------------------------
    def whoami(self, args: dict) -> str:
        st = self.svc.status()
        s = st["settings"]
        wf = s["write_folder"]
        return "\n".join([
            f"Signed in as: {st['account'] or '(name unknown)'}",
            f"Permissions granted: {', '.join(st['granted'])}",
            f"SharePoint: {'on' if s['sharepoint'] else 'off'}",
            "Writing: " + (f"anywhere you can open ({self._asks()})" if s["full_write"] else
                           (f"only inside the folder {wf['path'] or '(chosen folder)'} ({self._asks()})" if wf else "off")),
        ])

    def _asks(self) -> str:
        """What the safety profile in force does with a write (the policy decides; this only says so)."""
        st = getattr(self.policy, "settings", None)
        if getattr(st, "braveheart", False):
            return "Braveheart is on: a write does not ask first"
        if getattr(st, "profile", "") == "trusted-machine":
            return "the trusted-machine profile is on: a write does not ask first"
        return "each write asks first"

    def describe_target(self, tool: str, args: dict) -> str:
        """Where a write would land, as the person can read it: the drive's name, the folder path and the file name as Microsoft says them
        now, plus the IDs. Display only (decisions are made on IDs); never raises; reads the item only (a GET), for the write tools only."""
        a = args if isinstance(args, dict) else {}
        if tool in M365_TOOLS:
            for area in self._areas():
                extra = area.describe(tool, a)
                if extra:
                    return _show(extra, 2000)
            return ""
        for area in self._areas():
            extra = area.describe(tool, a)
            if extra:
                return _show(extra, 2000)
        ids = ", ".join(f"{k}={_show(a.get(k), 80)}" for k in ("drive_id", "item_id", "folder_id", "site") if a.get(k) not in (None, ""))
        try:
            drive = self._drive(a)
            which = a.get("item_id") or a.get("folder_id")
            item = _id(which, "the target")
            d = self._ok(self.svc.call("GET", f"/drives/{drive}/items/{item}?$select=id,name,parentReference"), "looking up the target")
            try:
                dn = str(self._ok(self.svc.call("GET", f"/drives/{drive}?$select=name"), "looking up the drive").get("name") or "")
            except GraphError:
                dn = ""
            pr = d.get("parentReference") if isinstance(d.get("parentReference"), dict) else {}
            ppath = str(pr.get("path") or "")
            base = ppath.split("root:", 1)[1] if "root:" in ppath else ""
            full = f"{base}/{d.get('name', '')}"
            if tool == "graph_file_upload" and a.get("folder_id") and not a.get("item_id"):
                full += f"/{a.get('name', '')}"
            return _show(f"target: {dn + ': ' if dn else ''}{full} (drive_id={drive}, item_id={item})", 400)
        except Exception:  # noqa: BLE001
            return f"target: {ids or 'not named'} (could not be looked up)"

    def files_list(self, args: dict) -> str:
        drive = self._drive(args)
        base = self._item_path(drive, args)
        url = f"{base}/children?$top=100&$select=id,name,size,folder,file,lastModifiedDateTime,parentReference"
        out, pages = [], 0
        while url and len(out) < LIST_CAP and pages < 3:
            d = self._ok(self.svc.call("GET", url), "listing the folder")
            out += [self._fmt(i) for i in d.get("value", []) if isinstance(i, dict)]
            nxt = d.get("@odata.nextLink")
            url = nxt if isinstance(nxt, str) else ""
            pages += 1
        more = "\n[more items exist; narrow it with a path or a search]" if url else ""
        return _wrap_data("FILES", ("\n".join(out[:LIST_CAP]) or "(empty)") + more)

    def files_search(self, args: dict) -> str:
        q = args.get("query")
        if not isinstance(q, str) or not q.strip() or len(q) > 200 or any(ord(c) < 32 for c in q):
            raise GraphError("The search text must be 1 to 200 characters.", "bad_query")
        drive = self._drive(args)
        lit = _q(q.replace("'", "''"))
        d = self._ok(self.svc.call("GET", f"/drives/{drive}/root/search(q='{lit}')?$top=50&$select=id,name,size,folder,file,lastModifiedDateTime,parentReference"), "searching")
        items = [self._fmt(i) for i in d.get("value", []) if isinstance(i, dict)][:50]
        return _wrap_data("FILES", "\n".join(items) or "(no matches)")

    def file_info(self, args: dict) -> str:
        drive = self._drive(args)
        base = self._item_path(drive, args)
        d = self._ok(self.svc.call("GET", base + "?$select=id,name,size,folder,file,lastModifiedDateTime,createdDateTime,webUrl,parentReference"), "reading the item")
        return _wrap_data("FILES", self._fmt(d) + f"\nweb address: {str(d.get('webUrl', ''))[:300]}")

    def file_download(self, args: dict) -> str:
        drive = self._drive(args)
        item = _id(args.get("item_id"), "item_id")
        dest = self._guard_write_target(args.get("dest_path"))
        info = self._ok(self.svc.call("GET", f"/drives/{drive}/items/{item}?$select=id,name,size,file"), "reading the item")
        if not isinstance(info.get("file"), dict):
            raise GraphError("That item is not a file.", "not_file")
        size = info.get("size")
        if isinstance(size, int) and size > DOWNLOAD_CAP:
            raise GraphError(f"The file is {size} bytes; the download limit is {DOWNLOAD_CAP} bytes.", "too_large")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.stem[:40]}.{secrets.token_hex(8)}.part")      # a name nobody can guess; created exclusively below
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with os.fdopen(fd, "wb") as fp:
                r = self.svc.call("GET", f"/drives/{drive}/items/{item}/content", max_bytes=DOWNLOAD_CAP)
                if r.status == 200:
                    fp.write(r.body)
                    n = len(r.body)
                elif r.status in REDIRECTS:
                    n = self.svc.http.download(redirect_location(r), fp, DOWNLOAD_CAP)   # no token goes to this host
                else:
                    self._ok(r, "downloading")
                    n = 0
            mark_downloaded(tmp)
            move_without_replacing(tmp, dest)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        try:
            shown = dest.relative_to(self.tb.root).as_posix()
        except ValueError:
            shown = dest.name
        return f"Saved {n} bytes to {shown}"

    def file_upload(self, args: dict) -> str:
        src = self._guard_read_source(args.get("source_path"))
        size = src.stat().st_size
        if size > LARGE_UPLOAD_CAP:
            raise GraphError(f"The file is {size} bytes; uploads are limited to {LARGE_UPLOAD_CAP} bytes.", "too_large")
        replace_id, folder_id = args.get("item_id"), args.get("folder_id")
        if bool(replace_id) == bool(folder_id):
            raise GraphError("Give item_id to replace a file, or folder_id and name for a new file (one of the two).", "bad_args")
        item = _id(replace_id, "item_id") if replace_id else ""
        folder = _id(folder_id, "folder_id") if folder_id else ""
        name = valid_new_name(args.get("name")) if folder_id else ""
        drive = self._drive(args)
        if size > UPLOAD_CAP:
            return self._upload_session(src, size, drive, item, folder, name)
        data = src.read_bytes()
        if replace_id:
            meta = self.confine(drive, item)
            if not isinstance(meta.get("file"), dict):
                raise GraphError("The target is not a file.", "not_file")
            r = self.svc.call("PUT", f"/drives/{drive}/items/{item}/content", content=data, headers={"Content-Type": "application/octet-stream"},
                              idempotent=True)     # replacing content with the same bytes twice is the same as once: this PUT may be repeated
        else:
            meta = self.confine(drive, folder)
            if not isinstance(meta.get("folder"), dict):
                raise GraphError("folder_id is not a folder.", "not_folder")
            r = self.svc.call("PUT", f"/drives/{drive}/items/{folder}:/{_q(name)}:/content?@microsoft.graph.conflictBehavior=fail",
                              content=data, headers={"Content-Type": "application/octet-stream"})
        it = self._ok(r, "uploading")
        return f"Uploaded {size} bytes: {self._fmt(it)}"

    def _upload_session(self, src: Path, size: int, drive: str, item: str, folder: str, name: str) -> str:
        """A file over 4 MB: an upload session (Microsoft Learn: driveItem createUploadSession). The session is asked for with the
        person's sign-in; the fragments go to the upload URL it returns, which is a pre-authorized grant on a OneDrive or SharePoint file
        host: no bearer token there, the URL registered as a secret, and never shown or logged."""
        if item:
            meta = self.confine(drive, item)
            if not isinstance(meta.get("file"), dict):
                raise GraphError("The target is not a file.", "not_file")
            r = self.svc.call("POST", f"/drives/{drive}/items/{item}/createUploadSession", json={"item": {"@microsoft.graph.conflictBehavior": "replace"}})
        else:
            meta = self.confine(drive, folder)
            if not isinstance(meta.get("folder"), dict):
                raise GraphError("folder_id is not a folder.", "not_folder")
            r = self.svc.call("POST", f"/drives/{drive}/items/{folder}:/{_q(name)}:/createUploadSession",
                              json={"item": {"@microsoft.graph.conflictBehavior": "fail", "name": name}})
        with open(src, "rb") as fh:
            done = self._send_fragments(r, fh, size)
        return f"Uploaded {size} bytes: {self._fmt(done)}"

    def _send_fragments(self, session_reply, fh, size: int) -> dict:
        """Send `size` bytes read from the open binary file `fh` to the upload URL of an upload session (the reply that created it).
        Returns the finished item. The session is deleted on any failure; the URL is a secret and never leaves this function."""
        url = self._ok(session_reply, "starting the upload").get("uploadUrl")
        if not isinstance(url, str) or not url:
            raise GraphError("Microsoft did not open an upload session.", "no_session")
        from .service import _redact_forget, _redact_register
        _redact_register(url)
        done = None
        try:
            sent = 0
            while sent < size:
                chunk = fh.read(min(CHUNK, size - sent))
                if not chunk:
                    raise GraphError("The file changed while it was being uploaded. Nothing was kept.", "changed")
                rep = self.svc.http.put_range(url, chunk, sent, size)
                sent += len(chunk)
                if rep.status in (200, 201):
                    done = rep.json()
                elif rep.status != 202:
                    raise GraphError(f"The upload failed (status {rep.status}).", "failed")
        except Exception:
            self.svc.http.abort_upload(url)
            raise
        finally:
            _redact_forget(url)
        if not isinstance(done, dict):
            raise GraphError("Microsoft did not confirm the upload.", "failed")
        return done

    def share_link(self, args: dict) -> str:
        """A link anyone IN THE ORGANIZATION who has it can open (view or edit). Never an anonymous link, never a named person: those
        need the person to share in OneDrive themself. Inside the write folder only, like every write."""
        typ = args.get("type", "view")
        if typ not in ("view", "edit"):
            raise GraphError("type is view or edit.", "bad_args")
        drive = self._drive(args)
        item = _id(args.get("item_id"), "item_id")
        self.confine(drive, item, folder_only=True)      # inside the write folder even when full write is on
        d = self._ok(self.svc.call("POST", f"/drives/{drive}/items/{item}/createLink", json={"type": typ, "scope": "organization"}), "creating the link")
        link = d.get("link") if isinstance(d.get("link"), dict) else {}
        url = link.get("webUrl")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise GraphError("Microsoft did not return a link.", "failed")
        return _wrap_data("FILES", f"Share link ({typ}, anyone in your organization who has it): {url[:500]}")

    # ---- Excel --------------------------------------------------------------------------------------------------
    def _xl_target(self, args: dict, *, write: bool) -> tuple[str, str, str]:
        drive = self._drive(args)
        item = _id(args.get("item_id"), "item_id")
        meta = self.confine(drive, item) if write else self._ok(self.svc.call("GET", f"/drives/{drive}/items/{item}?$select=id,name,file"), "reading the workbook")
        if not isinstance(meta.get("file"), dict) or not str(meta.get("name", "")).lower().endswith(".xlsx"):
            raise GraphError("That item is not an .xlsx workbook.", "not_workbook")
        return drive, item, f"/drives/{drive}/items/{item}/workbook"

    @staticmethod
    def _sheet(v: object) -> str:
        if not isinstance(v, str) or not v.strip() or len(v) > 31 or _SHEET_BAD.search(v):
            raise GraphError("The worksheet name must be 1 to 31 characters without [ ] * ? / \\ : or '.", "bad_sheet")
        return v

    @staticmethod
    def _address(v: object) -> tuple[str, int, int]:
        m = _ADDR.match(v.strip()) if isinstance(v, str) else None
        if not m:
            raise GraphError("The range looks like A1 or A1:C5.", "bad_range")

        def col(s: str) -> int:
            n = 0
            for ch in s.upper():
                n = n * 26 + ord(ch) - 64
            return n
        c1, r1 = col(m.group(1)), int(m.group(2))
        c2, r2 = (col(m.group(3)), int(m.group(4))) if m.group(3) else (c1, r1)
        if c2 < c1 or r2 < r1 or c2 > 16384 or r2 > 1048576:
            raise GraphError("The range is not valid.", "bad_range")
        return v.strip().upper(), r2 - r1 + 1, c2 - c1 + 1

    def _session(self, wb: str, persist: bool) -> str:
        d = self._ok(self.svc.call("POST", wb + "/createSession", json={"persistChanges": persist}), "opening the workbook")
        sid = d.get("id")
        if not isinstance(sid, str) or not sid or len(sid) > 4000:
            raise GraphError("Microsoft did not open a workbook session.", "no_session")
        return sid

    def _close(self, wb: str, sid: str) -> None:
        try:
            self.svc.call("POST", wb + "/closeSession", headers={"workbook-session-id": sid})
        except GraphError:
            pass

    def excel_read(self, args: dict) -> str:
        _d, _i, wb = self._xl_target(args, write=False)
        if args.get("table"):
            t = args["table"]
            if not isinstance(t, str) or not _TABLE.match(t):
                raise GraphError("The table name is not valid.", "bad_table")
            path = f"{wb}/tables/{_q(t)}/range?$select=address,values"
        else:
            sheet = self._sheet(args.get("sheet"))
            addr, _r, _c = self._address(args.get("range"))
            path = f"{wb}/worksheets/{_q(sheet)}/range(address='{_q(addr)}')?$select=address,values"
        sid = self._session(wb, False)
        try:
            d = self._ok(self.svc.call("GET", path, headers={"workbook-session-id": sid}), "reading the cells")
        finally:
            self._close(wb, sid)
        vals = d.get("values") if isinstance(d.get("values"), list) else []
        note = f"\n[showing the first {EXCEL_READ_ROWS} of {len(vals)} rows]" if len(vals) > EXCEL_READ_ROWS else ""
        return _wrap_data("FILES", f"{d.get('address', '')}\n" + json.dumps(vals[:EXCEL_READ_ROWS], ensure_ascii=False) + note)

    @staticmethod
    def _grid(raw: object, *, formulas: bool) -> list[list]:
        if not isinstance(raw, str) or len(raw) > 2_000_000:
            raise GraphError("data must be JSON text: a list of rows, each a list of cells.", "bad_data")
        try:
            g = json.loads(raw)
        except ValueError:
            raise GraphError("data is not valid JSON.", "bad_data") from None
        if not isinstance(g, list) or not g or not all(isinstance(r, list) and r for r in g) or len({len(r) for r in g}) != 1:
            raise GraphError("data must be a rectangular list of rows (every row the same length).", "bad_data")
        if sum(len(r) for r in g) > EXCEL_CELLS:
            raise GraphError(f"At most {EXCEL_CELLS} cells in one write.", "too_large")
        for row in g:
            for c in row:
                if c is None or isinstance(c, (bool, int, float)):
                    continue
                if not isinstance(c, str) or len(c) > 32767:
                    raise GraphError("Each cell is text, a number, true/false or empty.", "bad_data")
                t = c.lstrip()
                is_f = t.startswith("=")
                if is_f and not formulas:
                    raise GraphError("A cell starting with = is a formula; use action set_formulas for formulas.", "bad_data")
                if is_f:
                    why = formula_problem(t)
                    if why:
                        raise GraphError(f"That formula was refused: {why}.", "bad_data")
                elif t[:1] in ("+", "-", "@") and not _NUMBER.fullmatch(t):
                    why = formula_problem(t)      # Excel reads text starting with + - @ as a formula: it must pass the same list
                    if why:
                        raise GraphError(f"That text starts like a formula and was refused: {why}. Start it with a letter, or write a plain number.", "bad_data")
        return g

    def excel_write(self, args: dict) -> str:
        action = args.get("action")
        if action not in ("set_range", "set_formulas", "add_rows"):
            raise GraphError("action is set_range, set_formulas or add_rows.", "bad_args")
        grid = self._grid(args.get("data"), formulas=(action == "set_formulas"))
        if action == "add_rows":
            t = args.get("table")
            if not isinstance(t, str) or not _TABLE.match(t):
                raise GraphError("The table name is not valid.", "bad_table")
            path, method, body = None, "POST", {"values": grid}
        else:
            sheet = self._sheet(args.get("sheet"))
            addr, rows, cols = self._address(args.get("range"))
            if rows != len(grid) or cols != len(grid[0]):
                raise GraphError(f"The range {addr} is {rows} by {cols} but data is {len(grid)} by {len(grid[0])}.", "bad_range")
            path, method, body = f"worksheets/{_q(sheet)}/range(address='{_q(addr)}')", "PATCH", {("formulas" if action == "set_formulas" else "values"): grid}
        _d, _i, wb = self._xl_target(args, write=True)     # the folder check, after the arguments passed
        sid = self._session(wb, True)
        try:
            if action == "add_rows":
                url = f"{wb}/tables/{_q(args['table'])}/rows/add"
            else:
                url = f"{wb}/{path}"
            self._ok(self.svc.call(method, url, json=body, headers={"workbook-session-id": sid}), "writing the cells")
        finally:
            self._close(wb, sid)
        return f"Wrote {sum(len(r) for r in grid)} cells ({action})."

    # ---- registration -------------------------------------------------------------------------------------------
    def _areas(self):
        from .m365 import CalendarTools, MailTools, TeamsTools
        if getattr(self, "_area_cache", None) is None:
            rs = self._guard_read_source
            self._area_cache = [MailTools(self.svc, self.tb, self.cfg, rs), CalendarTools(self.svc, self.tb, self.cfg, rs), TeamsTools(self.svc, self.tb, self.cfg, rs)]
        return [a for a, on in zip(self._area_cache, (self.cfg.mail, self.cfg.calendar, self.cfg.teams)) if on]

    def specs(self):
        from ..tools import ToolSpec, _obj
        s, i, b = "string", "integer", "boolean"

        def p(**kw):
            return {k: {"type": t, "description": d} for k, (t, d) in kw.items()}
        where = {"site": (s, "optional: a SharePoint site, like contoso.sharepoint.com:/sites/Team (only when SharePoint is on)"),
                 "drive_id": (s, "optional: a drive ID from an earlier listing (default: the person's OneDrive)")}
        note = (" What it returns goes to the model in use, like the content of a file the assistant reads (a cloud model gets it too); "
                "private mode and the helper-model rules treat it the same way.")
        t = {
            "graph_whoami": ("Say which Microsoft 365 account is signed in, what it may do and where writing is allowed.", _obj({}, []), self.whoami),
            "graph_files_list": ("List a folder in OneDrive (or a SharePoint site's library). Use item_id from an earlier listing, or a path like /Documents; with neither it lists the top." + note,
                                 _obj(p(**where, item_id=(s, "optional folder ID"), path=(s, "optional folder path")), []), self.files_list),
            "graph_files_search": ("Search file names and text in a drive." + note, _obj(p(**where, query=(s, "what to look for")), ["query"]), self.files_search),
            "graph_file_info": ("Details of one file or folder (size, dates, address)." + note,
                                _obj(p(**where, item_id=(s, "item ID"), path=(s, "or a path")), []), self.file_info),
            "graph_file_download": ("Save a file from OneDrive or SharePoint into the workspace folder. It never overwrites a file." + note,
                                    _obj(p(**where, item_id=(s, "the file's item ID"), dest_path=(s, "where to save it, relative to the workspace")), ["item_id", "dest_path"]), self.file_download),
            "graph_excel_read": ("Read cells from an .xlsx workbook in OneDrive or SharePoint: give sheet and range (A1:C5), or a table name." + note,
                                 _obj(p(**where, item_id=(s, "the workbook's item ID"), sheet=(s, "worksheet name"), range=(s, "A1 or A1:C5"), table=(s, "or a table name")), ["item_id"]), self.excel_read),
            "graph_file_upload": ("Upload a workspace file to OneDrive or SharePoint, only inside the folder the person chose in Settings (whether the person is asked first depends on the safety profile). "
                                  "To replace a file give item_id; for a new file give folder_id and name. Files up to 4 MB.",
                                  _obj(p(**where, source_path=(s, "workspace file to upload"), item_id=(s, "replace this file"), folder_id=(s, "new file goes into this folder"),
                                         name=(s, "name of the new file")), ["source_path"]), self.file_upload),
            "graph_excel_write": ("Write cells in an .xlsx workbook, only inside the folder the person chose in Settings (whether the person is asked first depends on the safety profile). "
                                  "action set_range writes values, set_formulas writes formulas, add_rows adds rows to a table. data is JSON: a list of rows.",
                                  _obj(p(**where, item_id=(s, "the workbook's item ID"), action=(s, "set_range, set_formulas or add_rows"), sheet=(s, "worksheet (not for add_rows)"),
                                         range=(s, "A1 or A1:C5, the same size as data (not for add_rows)"), table=(s, "table name (add_rows only)"), data=(s, "JSON list of rows")),
                                       ["item_id", "action", "data"]), self.excel_write),
        }
        t["graph_share_link"] = ("Create a link to a file or folder that anyone in the organization who has it can open (view or edit). The person must approve first, every time.",
                                 _obj(p(**where, item_id=(s, "the item's ID"), type=(s, "view (default) or edit")), ["item_id"]), self.share_link)
        kinds = {n: ("outward" if n in OUTWARD_FILE_TOOLS else "write" if n in WRITE_TOOLS else "read") for n in t}
        if not self.cfg.can_write:
            for n in WRITE_TOOLS:
                t.pop(n)
                kinds.pop(n)
        if not self.cfg.sharepoint:
            for n, spec in list(t.items()):
                props = spec[1]["properties"]
                props.pop("site", None)
        out = {}
        for name, (desc, params, fn) in t.items():
            out[name] = ToolSpec(name, desc, params, self._wrap(fn))
        for area in self._areas():
            for name, desc, props, req, fn, kind in area.entries():
                pr = {k: {"type": ty, "description": d} for k, (ty, d) in props.items()}
                out[name] = ToolSpec(name, desc, _obj(pr, req), self._wrap(fn))
                kinds[name] = kind
        return out, kinds

    @staticmethod
    def _wrap(fn):
        def run(args: dict) -> str:
            try:
                return fn(args)
            except GraphError as exc:
                return f"error: {exc}"
            except Exception:  # noqa: BLE001  fixed text: never an exception message (it could hold a URL or a header)
                return "error: the Microsoft 365 call failed"
        return run
