"""End what a run started when Stop does not work (build 69, item 85).

A shell command, a sandbox helper or a model program (Claude Code, Codex) is a child process of this app. When the run
ignores Cancel because one of them is still going, `kill_new` ends the programs the run itself registered
(`proctrack.track`) and what they started that was not there when the run began (`baseline` is the set seen at the start),
and returns what it ended. Build 71: it used to end every new child of the whole app, which could take down work the run did
not start. Browsers are never touched: they belong to the person as much as to the run.

Not swept on Cancel, by design: MCP servers and browser-extension helper processes. They belong to the app, not to one run (they
are started by app-level code outside a run's scope, and one chat's Cancel must not take another chat's tools down).

Windows keeps a process's parent pid after the parent ended, and may give that pid to a newer process, so the parent pid alone can
link a stranger to a run's program. A process counts as below its parent only when it was created at or after the parent (read
with GetProcessTimes); one whose creation time cannot be read is left alone. The baseline is every pid on the system at the start
of the run. The registered programs themselves (the run holds their Popen handle, so their pids cannot be reused) are always
eligible.

The process list, the creation times and the kill are injectable so tests use fake processes and never signal a real one."""

from __future__ import annotations

import os
import signal
import subprocess
import sys

# Never ended by a sweep, by program name (lower case, no extension).
SPARE = frozenset({"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "msedgewebview2", "chromedriver",
                   "msedgedriver", "geckodriver", "explorer", "conhost", "system", "idle"})


def _image(name: str) -> str:
    n = os.path.basename(str(name)).lower()
    return n[:-4] if n.endswith(".exe") else n


def list_processes() -> dict[int, tuple[int, str]]:
    """{pid: (parent pid, program name)} for every process, or {} when the list cannot be read."""
    try:
        if sys.platform == "win32":
            return _list_windows()
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True, timeout=10).stdout
        procs: dict[int, tuple[int, str]] = {}
        for line in out.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                procs[int(parts[0])] = (int(parts[1]), parts[2].strip())
        return procs
    except Exception:
        return {}


def _list_windows() -> dict[int, tuple[int, str]]:
    import ctypes
    from ctypes import wintypes

    class ENTRY(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ENTRY)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return {}
    procs: dict[int, tuple[int, str]] = {}
    try:
        entry = ENTRY()
        entry.dwSize = ctypes.sizeof(ENTRY)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            procs[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return procs


def creation_times(pids) -> dict[int, int]:
    """{pid: creation time (a FILETIME as an int)} for the pids whose time can be read; others are left out. Windows only
    (elsewhere an orphan is handed to init at once, so a stale parent pid does not occur): returns {}."""
    out: dict[int, int] = {}
    if sys.platform != "win32":
        return out
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        for pid in pids:
            h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                continue
            try:
                c, e, k, u = (wintypes.FILETIME() for _ in range(4))
                if k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                    out[int(pid)] = (int(c.dwHighDateTime) << 32) | int(c.dwLowDateTime)
            finally:
                k32.CloseHandle(h)
    except Exception:
        return out
    return out


def descendants(root: int, procs: dict[int, tuple[int, str]], stop_at=frozenset(), times: dict[int, int] | None = None) -> dict[int, str]:
    """{pid: name} of every process below `root` (children, their children, ...). A program named in `stop_at` is listed
    but nothing below it is. With `times` ({pid: creation time}), a process counts as a child only when its time is known and is
    not earlier than its parent's (a stale parent pid, reused later, links a stranger to a parent that is not its own); nothing
    below a process whose time is unknown is walked."""
    kids: dict[int, list[int]] = {}
    for pid, (ppid, _name) in procs.items():
        kids.setdefault(ppid, []).append(pid)
    found: dict[int, str] = {}
    todo = [(c, root) for c in kids.get(root, ())]
    while todo:
        pid, parent = todo.pop()
        if pid in found or pid == root:
            continue
        if times is not None:
            born, parent_born = times.get(pid), times.get(parent)
            if born is None or parent_born is None or born < parent_born:
                continue
        found[pid] = procs[pid][1]
        if _image(procs[pid][1]) not in stop_at:
            todo.extend((c, pid) for c in kids.get(pid, ()))
    return found


def baseline(lister=list_processes, me: int | None = None) -> set[int]:
    """Every pid on the system right now (taken when a run starts), not only the app's children: a second safety, so nothing
    that was already running is ever taken for the run's. `me` is kept for older callers and is not needed."""
    return set(lister())


def _kill(pid: int) -> bool:
    try:
        os.kill(pid, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)  # on Windows: TerminateProcess
        return True
    except OSError:
        return False


_AUTO = object()


def kill_new(seen_at_start: set[int], roots, lister=list_processes, kill=_kill, times=_AUTO) -> list[str]:
    """End what the run started: the programs in `roots` (the pids the run registered, see proctrack) and every process below
    them that was not there when the run began, except the spared programs. Processes the run did not start (another chat's
    command, a tool server, a setup job) are never touched, however new. Returns the names ended.

    `times(pids)` gives {pid: creation time}. The default reads the real ones on Windows when the real process list is used; an
    injected list (a test's fake processes) gets no time check unless the test passes its own. With a time check, a process
    without a time (or whose parent has none) is not taken for a descendant. The registered roots are always eligible: the run
    holds their handles, so their pids cannot belong to a stranger."""
    roots = set(roots)
    if not roots:
        return []
    procs = lister()
    if times is _AUTO:
        times = creation_times if (lister is list_processes and sys.platform == "win32") else None
    ctimes = None
    if times is not None:
        try:
            ctimes = dict(times(list(procs)))
        except Exception:
            ctimes = {}
    todo: dict[int, str] = {}
    for root in roots:
        if root in procs:
            if _image(procs[root][1]) in SPARE:
                continue  # a browser (or the like) is never ended, and nothing below it either
            todo[root] = procs[root][1]
        todo.update(descendants(root, procs, SPARE, ctimes))
    ended: list[str] = []
    for pid, name in todo.items():
        if (pid in seen_at_start and pid not in roots) or _image(name) in SPARE:
            continue
        if kill(pid):
            ended.append(_image(name) or str(pid))
    return ended
