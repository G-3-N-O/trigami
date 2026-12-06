"""One job per command: Cancel, a time limit and Force stop end the WHOLE process tree (build 69, item 85).

`ui/procsweep.kill_new` finds a run's children by their parent id, so a program whose parent already ended (a script that started
a worker and exited) escapes it: after a Cancel in the build 68 baseline a script kept calling a service for 16 minutes. Every
command the run starts therefore runs inside a Windows job object that Trigami creates (ctypes, built in; KILL_ON_JOB_CLOSE, no
breakaway), or in its own process group on POSIX. Ending the job ends every process in it, whoever the parents are.

Not covered, because Windows lets them out of any job: a program started elevated (UAC) and a process created through WMI.
The sandboxed path (sandbox.py) keeps its own inner job for the confined command; the helper that starts it is put in this job,
so ending this job ends both (jobs nest on Windows 8 and later).
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time

from . import proctrack

_CREATE_SUSPENDED = 0x4
_KILL_ON_JOB_CLOSE = 0x2000
_cache: dict = {}
MAX_PARKED_SECONDS = 4 * 3600  # a command that ended by itself may leave background work running, but not forever


def _win():
    """(ctypes, kernel32, ntdll, limit struct, accounting struct) with 64-bit-safe signatures, or None off Windows."""
    if sys.platform != "win32":
        return None
    if _cache:
        return _cache["api"]
    import ctypes
    from ctypes import wintypes as w

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

    class IOC(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("a", "b", "c", "d", "e", "f")]

    class EXT(ctypes.Structure):
        _fields_ = [("Basic", BASIC), ("Io", IOC), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class ACCT(ctypes.Structure):
        _fields_ = [("t1", ctypes.c_int64), ("t2", ctypes.c_int64), ("t3", ctypes.c_int64), ("t4", ctypes.c_int64),
                    ("faults", w.DWORD), ("TotalProcesses", w.DWORD), ("ActiveProcesses", w.DWORD), ("Terminated", w.DWORD)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    nt = ctypes.WinDLL("ntdll")
    k.CreateJobObjectW.restype = w.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.SetInformationJobObject.restype = w.BOOL
    k.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
    k.QueryInformationJobObject.restype = w.BOOL
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k.AssignProcessToJobObject.restype = w.BOOL
    k.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
    k.TerminateJobObject.restype = w.BOOL
    k.CloseHandle.argtypes = [w.HANDLE]
    nt.NtResumeProcess.argtypes = [w.HANDLE]
    _cache["api"] = (ctypes, k, nt, EXT, ACCT)
    return _cache["api"]


class Job:
    """One command's process tree: a job object (Windows) or a process group (POSIX)."""

    def __init__(self) -> None:
        self.handle = None
        self.pgid: int | None = None
        self.proc = None
        self.started = time.monotonic()
        self.ended = False

    @classmethod
    def create(cls) -> "Job | None":
        api = _win()
        if api is None:
            return cls()
        ct, k, _nt, EXT, _a = api
        h = k.CreateJobObjectW(None, None)  # no name, not inheritable: the OS closes it (and ends the tree) when the app dies
        if not h:
            return None
        info = EXT()
        info.Basic.LimitFlags = _KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(h, 9, ct.byref(info), ct.sizeof(info)):
            k.CloseHandle(h)
            return None
        job = cls()
        job.handle = h
        return job

    def assign(self, proc) -> bool:
        self.proc = proc
        if sys.platform != "win32":
            self.pgid = proc.pid  # the command was started in its own session (start_new_session)
            return True
        if not self.handle:
            return False
        _ct, k, _nt, _e, _a = _win()
        return bool(k.AssignProcessToJobObject(self.handle, int(proc._handle)))

    def terminate(self) -> None:
        """End every process in the tree. Safe to call twice."""
        self.ended = True
        if sys.platform == "win32":
            if self.handle:
                _ct, k, _nt, _e, _a = _win()
                k.TerminateJobObject(self.handle, 1)
                self.close()  # the tree is ended: the handle is not needed any more (a caller that only ends one command leaks nothing)
        elif self.pgid:
            try:
                os.killpg(self.pgid, signal.SIGKILL)
            except OSError:
                pass

    def active(self) -> int:
        """How many processes of the tree are still alive (1 or 0 on POSIX; 0 when unknown)."""
        if sys.platform == "win32":
            if not self.handle:
                return 0
            ct, k, _nt, _e, ACCT = _win()
            a = ACCT()
            return int(a.ActiveProcesses) if k.QueryInformationJobObject(self.handle, 1, ct.byref(a), ct.sizeof(a), None) else 0
        if not self.pgid:
            return 0
        if self.proc is not None and self.proc.poll() is None:
            return 1  # the leader is still running
        try:  # the leader has ended (poll() is set): the job is only alive while something is still in its process group
            os.killpg(self.pgid, 0)
            return 1
        except OSError:
            return 0

    def close(self) -> None:
        if sys.platform == "win32" and self.handle:
            _ct, k, _nt, _e, _a = _win()
            k.CloseHandle(self.handle)  # KILL_ON_JOB_CLOSE: anything still in the job ends here
        self.handle = None


class JobSet:
    """The commands one toolbox (one chat's session) has started. A command that ends by itself leaves its job here, parked and not
    closed, because work it started on purpose in the background (the model is told it may) must keep running. Cancel and Force
    stop end every tree here; the OS ends the rest when the app exits."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: list[Job] = []

    def add(self, job: Job) -> None:
        self.end_parked(MAX_PARKED_SECONDS)
        with self._lock:
            keep = []
            for j in self._jobs:
                if j.active():
                    keep.append(j)
                else:
                    j.close()  # nothing left in it
            self._jobs = keep + [job]

    def end_parked(self, max_age: float = 0.0) -> int:
        """End the trees of commands that finished by themselves and left work running (at the end of a run, or once they are older than
        `max_age` seconds when that is above 0). Returns how many were ended."""
        now = time.monotonic()
        with self._lock:
            keep, old = [], []
            for j in self._jobs:
                done = j.proc is not None and j.proc.poll() is not None
                (old if done and (max_age <= 0 or now - j.started >= max_age) else keep).append(j)
            self._jobs = keep
        n = 0
        for j in old:
            if j.active():
                n += 1
            j.terminate()
            j.close()
        return n

    def kill_all(self) -> int:
        """End every tree. Returns how many still had a process in them."""
        with self._lock:
            jobs, self._jobs = self._jobs, []
        n = 0
        for j in jobs:
            if j.active():
                n += 1
            j.terminate()
            j.close()
        return n


def spawn(argv, jobs: JobSet | None = None, **kw):
    """Popen(argv, **kw) with the new command's whole tree in a job. Returns (process, job, note). `note` says why no job could be
    used ("" when it worked); the command then runs as before and the tree kill and the sweep are the fallback. On Windows the
    process starts suspended and is resumed once it is in the job, so it cannot start a child that escapes first."""
    api = _win()
    job = Job.create()
    if api is None:
        proc = proctrack.track(subprocess.Popen(argv, **kw))
        if job is not None and job.assign(proc) and jobs is not None:
            jobs.add(job)
        return proc, job, ""
    if job is not None:
        kw["creationflags"] = kw.get("creationflags", 0) | _CREATE_SUSPENDED
    try:
        proc = proctrack.track(subprocess.Popen(argv, **kw))
    except OSError:
        if job is not None:
            job.close()
        raise
    note = ""
    if job is None:
        return proc, None, "could not create a job"
    if job.assign(proc):
        if jobs is not None:
            jobs.add(job)
    else:
        note = "could not put the command in a job"
        job.close()
        job = None
    api[2].NtResumeProcess(int(proc._handle))  # resume in every case: never leave it suspended
    return proc, job, note


def attach(proc, jobs: JobSet | None = None) -> Job | None:
    """Put a process that is already running (the sandbox helper) in a new job. Its children, made after this, belong to the job
    too. None when it could not be done."""
    proctrack.track(proc)
    job = Job.create()
    if job is None:
        return None
    if not job.assign(proc):
        job.close()
        return None
    if jobs is not None:
        jobs.add(job)
    return job
