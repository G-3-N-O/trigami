"""Desktop control: the Windows back end (design note section 6). Reads windows, processes, tokens, the input desktop and UI Automation.
It sends nothing: input is `inputs.py`. Tests never reach this file: they pass a fake with the same methods (`Backend`).

UI Automation is read through the pythonnet that already ships (`clr`, imported lazily and only here). If it cannot be loaded every
element method answers "not available" and the session refuses the actions that need it.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes as w

from .guard import Elem, Me, Win


class Backend:
    """What the session needs from the computer. The real one is `Win32Backend`; tests write their own."""

    available = False
    uia_available = False

    def list_windows(self) -> list[Win]: raise NotImplementedError
    def window(self, hwnd: int) -> Win | None: raise NotImplementedError
    def foreground(self) -> Win | None: raise NotImplementedError
    def at_point(self, x: int, y: int) -> Win | None: raise NotImplementedError
    def desktop_state(self) -> str: raise NotImplementedError            # "" when the normal desktop is in front and active
    def cursor(self) -> tuple[int, int]: raise NotImplementedError
    def last_input(self) -> int: raise NotImplementedError               # milliseconds, as GetLastInputInfo
    def me(self) -> Me: raise NotImplementedError
    def tree(self, hwnd: int, max_n: int = 300, depth: int = 8) -> list[Elem]: raise NotImplementedError
    def element(self, hwnd: int, eid: str) -> Elem | None: raise NotImplementedError
    def focused(self) -> Elem | None: raise NotImplementedError
    def focus(self, hwnd: int, eid: str) -> bool: raise NotImplementedError
    def invoke(self, hwnd: int, eid: str) -> bool: raise NotImplementedError   # Invoke, Toggle, SelectionItem or ExpandCollapse; False if none
    def password_rects(self, hwnd: int) -> list[tuple]: raise NotImplementedError
    def screenshot(self, win: Win, extra_rects: list[tuple]) -> bytes | None: raise NotImplementedError


def _stem(name: str) -> str:
    n = os.path.basename(name).lower()
    return n[:-4] if n.endswith(".exe") else n


class Win32Backend(Backend):
    available = sys.platform == "win32"

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("not available on this system")
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.a = ctypes.WinDLL("advapi32", use_last_error=True)
        self._types()
        self._uia = None
        self._cache: dict[str, object] = {}
        self._me: Me | None = None
        self._late_pid_cache: dict[int, tuple] = {}
        try:
            import clr  # noqa: F401  (pythonnet ships with the program; loaded only when desktop control is used)
            clr.AddReference("UIAutomationClient")
            clr.AddReference("UIAutomationTypes")
            from System.Windows import Automation as A  # type: ignore
            self._uia = A
            self.uia_available = True
        except Exception:  # noqa: BLE001
            self._uia = None

    # ---- ctypes signatures --------------------------------------------------------------------------------------------------------------
    def _types(self) -> None:
        u, k, a = self.u, self.k, self.a
        u.GetForegroundWindow.restype = w.HWND
        u.WindowFromPoint.argtypes = [w.POINT]
        u.WindowFromPoint.restype = w.HWND
        u.GetAncestor.argtypes = [w.HWND, w.UINT]
        u.GetAncestor.restype = w.HWND
        u.GetWindow.argtypes = [w.HWND, w.UINT]
        u.GetWindow.restype = w.HWND
        u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
        u.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
        u.IsWindowVisible.argtypes = [w.HWND]
        u.IsIconic.argtypes = [w.HWND]
        k.OpenProcess.restype = w.HANDLE
        k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        k.GetProcessTimes.argtypes = [w.HANDLE, ctypes.POINTER(w.FILETIME), ctypes.POINTER(w.FILETIME), ctypes.POINTER(w.FILETIME), ctypes.POINTER(w.FILETIME)]
        k.CloseHandle.argtypes = [w.HANDLE]
        a.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
        a.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
        a.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.LPWSTR)]
        a.GetSidSubAuthority.argtypes = [ctypes.c_void_p, w.DWORD]
        a.GetSidSubAuthority.restype = ctypes.POINTER(w.DWORD)
        a.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        a.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        k.LocalFree.argtypes = [ctypes.c_void_p]
        k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
        k.CreateToolhelp32Snapshot.restype = w.HANDLE
        k.Process32FirstW.argtypes = [w.HANDLE, ctypes.c_void_p]
        k.Process32NextW.argtypes = [w.HANDLE, ctypes.c_void_p]

    # ---- processes and tokens -----------------------------------------------------------------------------------------------------------
    def _proc(self, pid: int) -> dict:
        hit = self._late_pid_cache.get(pid)
        if hit and time.monotonic() - hit[0] < 2.0:
            return hit[1]
        info = {"image_path": "", "image": "", "created": 0.0, "integrity": None, "sid": None, "elevated": None}
        h = self.k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                n = w.DWORD(1024)
                if self.k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                    info["image_path"] = buf.value
                    info["image"] = _stem(buf.value)
                c, e, kt, ut = w.FILETIME(), w.FILETIME(), w.FILETIME(), w.FILETIME()
                if self.k.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
                    ticks = (c.dwHighDateTime << 32) | c.dwLowDateTime
                    info["created"] = ticks / 1e7 - 11644473600.0
                tok = w.HANDLE()
                if self.a.OpenProcessToken(h, 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
                    try:
                        info.update(self._token(tok))
                    finally:
                        self.k.CloseHandle(tok)
            finally:
                self.k.CloseHandle(h)
        self._late_pid_cache[pid] = (time.monotonic(), info)
        return info

    def _token(self, tok) -> dict:
        out: dict = {}
        elev, got = w.DWORD(0), w.DWORD(0)
        if self.a.GetTokenInformation(tok, 20, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(got)):  # TokenElevation
            out["elevated"] = bool(elev.value)
        for cls, key in ((1, "sid"), (25, "integrity")):  # TokenUser, TokenIntegrityLevel
            size = w.DWORD(0)
            self.a.GetTokenInformation(tok, cls, None, 0, ctypes.byref(size))
            if not size.value:
                continue
            raw = ctypes.create_string_buffer(size.value)
            if not self.a.GetTokenInformation(tok, cls, raw, size, ctypes.byref(got)):
                continue
            psid = ctypes.cast(raw, ctypes.POINTER(ctypes.c_void_p))[0]
            if key == "sid":
                s = w.LPWSTR()
                if self.a.ConvertSidToStringSidW(psid, ctypes.byref(s)):
                    out["sid"] = s.value
                    self.k.LocalFree(s)
            else:
                cnt = self.a.GetSidSubAuthorityCount(psid)[0]
                out["integrity"] = int(self.a.GetSidSubAuthority(psid, cnt - 1)[0])
        return out

    def me(self) -> Me:
        if self._me is None:
            p = self._proc(os.getpid())
            self._me = Me(pid=os.getpid(), image=p["image"], integrity=p["integrity"], sid=p["sid"], started=p["created"])
        return self._me

    def _descendants(self) -> set[int]:
        """The ids of Trigami's own process and every process it started (a snapshot of parent ids)."""
        class PE(ctypes.Structure):
            _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", w.DWORD), ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD), ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", w.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
        snap = self.k.CreateToolhelp32Snapshot(2, 0)
        pairs = []
        try:
            e = PE()
            e.dwSize = ctypes.sizeof(PE)
            ok = self.k.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                pairs.append((e.th32ProcessID, e.th32ParentProcessID))
                ok = self.k.Process32NextW(snap, ctypes.byref(e))
        finally:
            self.k.CloseHandle(snap)
        mine = {os.getpid()}
        grew = True
        while grew:
            grew = False
            for pid, parent in pairs:
                if parent in mine and pid not in mine:
                    mine.add(pid)
                    grew = True
        return mine

    # ---- windows ------------------------------------------------------------------------------------------------------------------------
    def _text(self, fn, hwnd) -> str:
        buf = ctypes.create_unicode_buffer(512)
        return buf.value if fn(hwnd, buf, 512) else ""

    def _win(self, hwnd: int, mine: set[int]) -> Win:
        pid = w.DWORD(0)
        self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        p = self._proc(int(pid.value))
        r = w.RECT()
        got = self.u.GetWindowRect(hwnd, ctypes.byref(r))
        cloak = ctypes.c_int(0)
        try:
            ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(w.HWND(hwnd), 14, ctypes.byref(cloak), 4)
        except Exception:  # noqa: BLE001
            cloak = ctypes.c_int(1)
        kids: list[str] = []

        @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        def cb(child, _lp):
            kids.append(self._text(self.u.GetClassNameW, child))
            return True
        try:
            self.u.EnumChildWindows(hwnd, cb, 0)
        except Exception:  # noqa: BLE001
            kids = []
        owner = self.u.GetWindow(hwnd, 4)
        return Win(hwnd=int(hwnd), pid=int(pid.value), image=p["image"], image_path=p["image_path"], cls=self._text(self.u.GetClassNameW, hwnd),
                   title=self._text(self.u.GetWindowTextW, hwnd), rect=(r.left, r.top, r.right, r.bottom) if got else (0, 0, 0, 0),
                   owner=int(owner or 0), visible=bool(self.u.IsWindowVisible(hwnd)), cloaked=bool(cloak.value), created=p["created"],
                   integrity=p["integrity"], sid=p["sid"], elevated=p["elevated"], child_classes=tuple(kids), trigami_child=int(pid.value) in mine)

    def list_windows(self) -> list[Win]:
        mine = self._descendants()
        out: list[Win] = []

        @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        def cb(hwnd, _lp):
            if self.u.IsWindowVisible(hwnd) and not self.u.IsIconic(hwnd):
                out.append(self._win(int(hwnd), mine))
            return True
        self.u.EnumWindows(cb, 0)
        return out

    def window(self, hwnd: int) -> Win | None:
        try:
            return self._win(int(hwnd), self._descendants()) if hwnd else None
        except Exception:  # noqa: BLE001
            return None

    def foreground(self) -> Win | None:
        return self.window(int(self.u.GetForegroundWindow() or 0))

    def at_point(self, x: int, y: int) -> Win | None:
        h = self.u.WindowFromPoint(w.POINT(int(x), int(y)))
        return self.window(int(self.u.GetAncestor(h, 2) or 0)) if h else None

    # ---- the session and the desktop ----------------------------------------------------------------------------------------------------
    def desktop_state(self) -> str:
        try:
            h = self.u.OpenInputDesktop(0, False, 0x0101)
            if not h:
                return "secure"
            try:
                buf = ctypes.create_unicode_buffer(256)
                need = w.DWORD(0)
                if not self.u.GetUserObjectInformationW(h, 2, buf, 512, ctypes.byref(need)) or buf.value.lower() != "default":
                    return "secure"
            finally:
                self.u.CloseDesktop(h)
            wts = ctypes.WinDLL("wtsapi32")
            p, n = ctypes.c_void_p(), w.DWORD(0)
            if not wts.WTSQuerySessionInformationW(0, 0xFFFFFFFF, 8, ctypes.byref(p), ctypes.byref(n)):
                return "inactive"
            try:
                if ctypes.cast(p, ctypes.POINTER(ctypes.c_int))[0] != 0:
                    return "inactive"
            finally:
                wts.WTSFreeMemory(p)
            on = w.BOOL(0)
            if self.u.SystemParametersInfoW(0x0072, 0, ctypes.byref(on), 0) and on.value:
                return "screensaver"
            return ""
        except Exception:  # noqa: BLE001
            return "unreadable"

    def cursor(self) -> tuple[int, int]:
        p = w.POINT()
        self.u.GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    def last_input(self) -> int:
        class LII(ctypes.Structure):
            _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]
        i = LII(ctypes.sizeof(LII), 0)
        self.u.GetLastInputInfo(ctypes.byref(i))
        return int(i.dwTime)

    # ---- UI Automation (pythonnet) -------------------------------------------------------------------------------------------------------
    def _elem(self, el, eid: str, hwnd: int = 0, with_value: bool = True) -> Elem:
        A = self._uia
        cur = el.Current
        role = str(cur.ControlType.ProgrammaticName).replace("ControlType.", "")
        r = cur.BoundingRectangle
        rect = (int(r.Left), int(r.Top), int(r.Right), int(r.Bottom)) if not r.IsEmpty else (0, 0, 0, 0)
        has_value, read_only, value = False, True, None
        try:
            ok, pat = el.TryGetCurrentPattern(A.ValuePattern.Pattern)
            if ok:
                has_value, read_only = True, bool(pat.Current.IsReadOnly)
                if with_value and not cur.IsPassword:
                    value = str(pat.Current.Value)
        except Exception:  # noqa: BLE001
            has_value, read_only = False, True
        try:
            rid = tuple(int(x) for x in el.GetRuntimeId())
        except Exception:  # noqa: BLE001
            rid = ()
        return Elem(id=eid, role=role, name=str(cur.Name or ""), automation_id=str(cur.AutomationId or ""), enabled=bool(cur.IsEnabled), value=value,
                    has_value=has_value, read_only=read_only, is_password=bool(cur.IsPassword), has_focus=bool(cur.HasKeyboardFocus), rect=rect,
                    runtime_id=rid, hwnd=hwnd)

    def tree(self, hwnd: int, max_n: int = 300, depth: int = 8, store: bool = True) -> list[Elem]:
        if not self.uia_available:
            return []
        import System  # type: ignore  (pythonnet)
        A = self._uia
        root = A.AutomationElement.FromHandle(System.IntPtr(int(hwnd)))
        walker = A.TreeWalker.ControlViewWalker
        out: list[Elem] = []
        if store:
            self._cache = {k: v for k, v in self._cache.items() if not k.startswith(f"{hwnd}:")}

        def walk(el, d):
            if len(out) >= max_n or d > depth:
                return
            child = walker.GetFirstChild(el)
            while child is not None and len(out) < max_n:
                eid = f"e{len(out) + 1}"
                try:
                    out.append(self._elem(child, eid, hwnd))
                    if store:
                        self._cache[f"{hwnd}:{eid}"] = child
                    walk(child, d + 1)
                except Exception:  # noqa: BLE001
                    pass
                child = walker.GetNextSibling(child)
        walk(root, 1)
        return out

    def element(self, hwnd: int, eid: str) -> Elem | None:
        el = self._cache.get(f"{hwnd}:{eid}")
        if el is None:
            return None
        try:
            return self._elem(el, eid, hwnd)
        except Exception:  # noqa: BLE001
            return None

    def focused(self) -> Elem | None:
        if not self.uia_available:
            return None
        try:
            return self._elem(self._uia.AutomationElement.FocusedElement, "focus", 0)
        except Exception:  # noqa: BLE001
            return None

    def focus(self, hwnd: int, eid: str) -> bool:
        el = self._cache.get(f"{hwnd}:{eid}")
        try:
            el.SetFocus()
            return True
        except Exception:  # noqa: BLE001
            return False

    def invoke(self, hwnd: int, eid: str) -> bool:
        el = self._cache.get(f"{hwnd}:{eid}")
        A = self._uia
        if el is None or A is None:
            return False
        for pattern, method in ((A.InvokePattern, "Invoke"), (A.TogglePattern, "Toggle"), (A.SelectionItemPattern, "Select"), (A.ExpandCollapsePattern, "Expand")):
            try:
                ok, pat = el.TryGetCurrentPattern(pattern.Pattern)
                if ok:
                    getattr(pat, method)()
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def password_rects(self, hwnd: int) -> list[tuple]:
        return [e.rect for e in self.tree(hwnd, store=False) if e.is_password and e.rect != (0, 0, 0, 0)]

    def screenshot(self, win: Win, extra_rects: list[tuple]) -> bytes | None:
        from ..eyes import capture, frames
        cap = capture.make_capturer()
        if cap is None:
            return None
        target = capture.Target("window", win.hwnd)
        grab = cap.grab(target)
        if grab is None:
            return None
        rects = list(cap.password_rects(grab, target)) + capture.to_frame_rects(list(extra_rects), grab.origin, grab.scale)
        return frames.png_bytes(frames.blank(grab.frame, rects))


def make_backend() -> Backend | None:
    """The one factory for the real back end. Tests patch this; on another system or without Windows it answers None."""
    if sys.platform != "win32":
        return None
    try:
        return Win32Backend()
    except Exception:  # noqa: BLE001
        return None
