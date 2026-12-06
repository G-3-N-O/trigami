"""A small WebSocket client and DevTools-protocol (CDP) connection, standard library only.

Chrome and Edge are started with `--remote-debugging-pipe` (see `launch_pipe`): the DevTools channel is a pair of anonymous pipes
the browser inherits, so it listens on no TCP port and no other program can connect to it. `PipeTransport` carries the JSON
messages (NUL-terminated). `WebSocket` (just enough of RFC 6455, 127.0.0.1 only) is kept for tests and tools. Either way: one
message per command, replies matched by id, events collected on the side.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import json
import os
import queue
import socket
import struct
import threading
import time

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 32 * 1024 * 1024  # a full-page screenshot can be large; anything bigger is refused


class CdpError(Exception):
    """A plain-words problem talking to the browser."""


QUIET_FAILURE = "the sign-in could not be completed"
# Events the browser handler fully handles as they arrive; they are never kept (a paused request carries the request body).
HANDLED_EVENTS = frozenset({"Fetch.requestPaused", "Runtime.consoleAPICalled", "Runtime.exceptionThrown", "Log.entryAdded"})
_BODY_KEYS = frozenset({"postData", "postDataEntries"})
MAX_EVENT_STRING = 20000


def _scrub_text(text: str) -> str:
    try:
        from . import redact
        return redact.scrub(text)
    except Exception:
        return "[redacted]"


def _strip(v, depth=0):
    if depth > 12:
        return "[redacted]"
    if isinstance(v, dict):
        return {k: _strip(x, depth + 1) for k, x in v.items() if k not in _BODY_KEYS}
    if isinstance(v, list):
        return [_strip(x, depth + 1) for x in v]
    if isinstance(v, str) and len(v) > MAX_EVENT_STRING:
        return v[:MAX_EVENT_STRING] + "...[cut]"   # page-controlled text is cut before it is scrubbed, so a hostile page cannot make scrub slow
    return v


def clean_event(data: dict) -> dict:
    """A copy of a CDP event that is safe to keep: request bodies removed, every string scrubbed (registered secrets, key=value pairs,
    cookie and authorization headers)."""
    try:
        from . import redact
        return redact.scrub_obj(_strip(data))
    except Exception:
        return {"method": str(data.get("method", "")) if isinstance(data, dict) else ""}


class WebSocket:
    """A client connection to a ws:// address on 127.0.0.1 (text frames only)."""

    def __init__(self, host: str, port: int, path: str, timeout: float = 10.0):
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise CdpError("the browser connection is local only")
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CdpError("the browser closed the connection")
            head += chunk
            if len(head) > 65536:
                raise CdpError("the browser answered oddly")
        head, _, rest = head.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        if " 101 " not in lines[0] + " ":
            raise CdpError("the browser refused the connection")
        want = base64.b64encode(hashlib.sha1((key + _GUID).encode("ascii")).digest()).decode("ascii")
        accept = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
        if accept.get("sec-websocket-accept") != want:
            raise CdpError("the browser answered the handshake wrongly")
        self._buf = rest

    # ---- framing ---------------------------------------------------------
    def send_text(self, text: str) -> None:
        data = text.encode("utf-8")
        n = len(data)
        head = bytearray([0x81])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        mask = os.urandom(4)
        head += mask
        masked = _xor(data, mask)
        self.sock.sendall(bytes(head) + masked)

    def _frame(self) -> tuple[int, int, bytes]:
        """(fin, opcode, payload) of the next whole frame. Nothing is taken from the buffer until the whole frame is
        there, so a read that times out half way leaves the stream where it was."""
        while True:
            buf = self._buf
            if len(buf) >= 2:
                n, off = buf[1] & 0x7F, 2
                if n == 126:
                    n, off = (struct.unpack(">H", buf[2:4])[0], 4) if len(buf) >= 4 else (-1, 4)
                elif n == 127:
                    n, off = (struct.unpack(">Q", buf[2:10])[0], 10) if len(buf) >= 10 else (-1, 10)
                if n > MAX_MESSAGE:
                    raise CdpError("the browser sent a message that is too large")
                if n >= 0:
                    mask = b""
                    if buf[1] & 0x80:  # servers do not mask; tolerate it anyway
                        mask, off = buf[off:off + 4], off + 4
                    if len(buf) >= off + n and len(mask) == (4 if buf[1] & 0x80 else 0):
                        payload = buf[off:off + n]
                        self._buf = buf[off + n:]
                        return buf[0] & 0x80, buf[0] & 0x0F, _xor(payload, mask) if mask else payload
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CdpError("the browser closed the connection")
            self._buf += chunk

    def recv_text(self) -> str:
        """The next complete text message. Pings are answered, other control frames handled."""
        message = b""
        while True:
            fin, opcode, payload = self._frame()
            if opcode == 0x8:
                raise CdpError("the browser closed the connection")
            if opcode == 0x9:  # ping: pong with the same payload
                self._send_control(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            message += payload
            if len(message) > MAX_MESSAGE:
                raise CdpError("the browser sent a message that is too large")
            if fin:
                return message.decode("utf-8", "replace")

    def _send_control(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        self.sock.sendall(bytes([0x80 | opcode, 0x80 | len(payload)]) + mask + _xor(payload, mask))

    def settimeout(self, t: float) -> None:
        self.sock.settimeout(t)

    def close(self) -> None:
        try:
            self._send_control(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def _xor(data: bytes, mask: bytes) -> bytes:
    if not data:
        return b""
    n = len(data)
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


class Cdp:
    """One DevTools connection to a browser. `call` sends a command and waits for its reply; events seen while waiting
    are kept in `events` (capped) so a caller can look for them."""

    def __init__(self, ws: WebSocket):
        self.ws = ws
        self._id = 0
        self.events: list[dict] = []
        self.handler = None  # called with every event as it arrives (used to allow or refuse page requests at once)

    def send(self, method: str, params: dict | None = None, session: str = "") -> None:
        """Fire a command and do not wait for its reply."""
        self._id += 1
        msg: dict = {"id": self._id, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send_text(json.dumps(msg))

    def _event(self, data: dict) -> None:
        if self.handler is not None:
            try:
                self.handler(data)
            except CdpError:
                raise
            except Exception:
                pass

    def call(self, method: str, params: dict | None = None, session: str = "", timeout: float = 15.0) -> dict:
        self._id += 1
        mid = self._id
        msg: dict = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send_text(json.dumps(msg))
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise CdpError(f"the browser did not answer {method} in time")
            self.ws.settimeout(left)
            try:
                raw = self.ws.recv_text()
            except socket.timeout:
                raise CdpError(f"the browser did not answer {method} in time") from None
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("id") == mid:
                if "error" in data:
                    raise CdpError(f"{method}: {_scrub_text(str(data['error'].get('message', 'failed'))[:200])}")
                return data.get("result") or {}
            if "method" in data:
                self._event(data)
                self._keep(data)

    def _keep(self, data: dict) -> None:
        """Build 69 (B5, High 2): what is stored in `events` is a scrubbed copy. The handler above saw the raw event (it needs the URL and
        request id); events it fully handles are not stored at all, and a request body or cookie header never is."""
        if data.get("method") in HANDLED_EVENTS:
            return
        self.events.append(clean_event(data))
        del self.events[:-200]

    def call_quiet(self, method: str, params: dict | None = None, session: str = "", timeout: float = 15.0) -> dict:
        """`call`, but a failure says only that the action could not be completed: nothing the browser wrote is copied into the error
        (it could echo a typed value). Used for everything that carries a secret."""
        try:
            return self.call(method, params, session, timeout)
        except (CdpError, OSError, ValueError, TypeError):
            raise CdpError(QUIET_FAILURE) from None

    def wait_event(self, name: str, session: str = "", timeout: float = 15.0) -> dict | None:
        """The params of the next `name` event (already seen or newly arriving), or None on timeout."""
        for i, ev in enumerate(self.events):
            if ev.get("method") == name and (not session or ev.get("sessionId") == session):
                del self.events[i]
                return ev.get("params") or {}
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            self.ws.settimeout(left)
            try:
                raw = self.ws.recv_text()
            except socket.timeout:
                return None
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if "method" in data:
                self._event(data)
                if data["method"] == name and (not session or data.get("sessionId") == session):
                    return clean_event(data).get("params") or {}
                self._keep(data)

    def close(self) -> None:
        self.ws.close()


# ---- the pipe transport (build 69, vault): no TCP port at all ------------------------------------------------------------
class _ByteQueue:
    """A queue of messages whose total size is capped: `put` waits (backpressure on the reader, and so on the browser) while the
    queue holds more than `cap` bytes. A single message larger than the cap is let in when the queue is empty."""

    def __init__(self, cap: int):
        self._cap, self._size, self._items = cap, 0, collections.deque()
        self._cv = threading.Condition()
        self._shut = False

    def put(self, item, size: int = 0) -> bool:
        with self._cv:
            while self._items and self._size + size > self._cap and not self._shut:
                self._cv.wait(0.5)
            if self._shut:
                return False
            self._items.append((item, size))
            self._size += size
            self._cv.notify_all()
            return True

    def get(self, timeout: float):
        end = time.monotonic() + timeout
        with self._cv:
            while not self._items:
                left = end - time.monotonic()
                if left <= 0:
                    raise queue.Empty
                self._cv.wait(left)
            item, size = self._items.popleft()
            self._size -= size
            self._cv.notify_all()
            return item

    def end(self) -> None:
        """Put the end-of-stream mark in, whatever the cap says."""
        with self._cv:
            self._items.append((None, 0))
            self._cv.notify_all()

    def shut(self) -> None:
        with self._cv:
            self._shut = True
            self._cv.notify_all()


class PipeTransport:
    """The browser's `--remote-debugging-pipe` channel: JSON messages ending in a NUL byte, one pipe each way. It has the same small
    interface as `WebSocket` (send_text, recv_text, settimeout, close), so `Cdp` does not care which one it has. The browser listens
    on no port, so a program that this app did not start has nothing to connect to."""

    QUEUE_BYTES = 64 * 1024 * 1024   # messages waiting to be read; past this the reader waits, so the browser slows down instead of memory growing

    def __init__(self, reader, writer, closer=None, release=None):
        self._read, self._write, self._closer, self._release = reader, writer, closer, release
        self._q = _ByteQueue(self.QUEUE_BYTES)
        self._timeout = 10.0
        self._closed = False
        self._lock = threading.Lock()      # one writer at a time (may be held by a blocked write)
        self._state = threading.Lock()     # guards _closed only; never held across I/O
        self._thread = threading.Thread(target=self._pump, name="cdp-pipe", daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        buf = bytearray()
        try:
            while True:
                chunk = self._read(65536)
                if not chunk:
                    break
                scan = len(buf)   # what is already in buf holds no NUL: search only the new bytes
                buf += chunk
                pos = 0
                while True:
                    i = buf.find(b"\0", max(scan, pos))
                    if i < 0:
                        break
                    msg, pos = bytes(buf[pos:i]), i + 1
                    if msg and not self._q.put(msg.decode("utf-8", "replace"), len(msg)):
                        return
                del buf[:pos]
                if len(buf) > MAX_MESSAGE:
                    break
        except Exception:
            pass
        finally:
            self._q.end()   # the end of the stream
            if self._release is not None:
                try:
                    self._release()   # only this thread uses the read end, so only this thread closes it
                except Exception:
                    pass

    def send_text(self, text: str) -> None:
        data = text.encode("utf-8")
        if len(data) > MAX_MESSAGE:
            raise CdpError("a message to the browser was too large")
        if self._closed:
            raise CdpError("the browser closed the connection")
        if not self._lock.acquire(timeout=2):   # a stuck write must not stop the close and kill steps that come after it
            raise CdpError("the browser did not take the message in time")
        try:
            if self._closed:
                raise CdpError("the browser closed the connection")
            try:
                self._write(data + b"\0")
            except OSError:
                raise CdpError("the browser closed the connection") from None
        finally:
            self._lock.release()

    def recv_text(self) -> str:
        try:
            msg = self._q.get(max(0.0, self._timeout))
        except queue.Empty:
            raise socket.timeout("timed out") from None
        if msg is None:
            self._q.end()   # stay at the end for any later read
            raise CdpError("the browser closed the connection")
        return msg

    def settimeout(self, t: float) -> None:
        self._timeout = t

    def close(self) -> None:
        with self._state:
            if self._closed:
                return
            self._closed = True
        self._q.shut()   # a reader waiting on a full queue lets go
        if self._closer is not None:
            try:
                self._closer()   # closing our write end tells the browser to quit
            except Exception:
                pass


class _WinProcess:
    """Just enough of subprocess.Popen for the browser code: pid, poll, wait, terminate, kill."""

    def __init__(self, handle, thread_handle, pid: int):
        self._h, self._th, self.pid, self.returncode = handle, thread_handle, pid, None
        self._open = True

    def _close_handles(self) -> None:
        if self._open:
            self._open = False
            import ctypes
            k = ctypes.windll.kernel32
            k.CloseHandle.argtypes = [ctypes.c_void_p]
            for h in (self._th, self._h):
                k.CloseHandle(h)

    def release(self) -> None:
        """Give the process handles back (also after a kill by other means, which never reaches the exit check in `poll`)."""
        if self._open:
            try:
                self.wait(timeout=2)
            except Exception:
                pass
            if self.returncode is None:
                self.returncode = -1
            self._close_handles()

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        import ctypes
        k = ctypes.windll.kernel32
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        if k.WaitForSingleObject(self._h, 0) == 0:
            code = ctypes.c_ulong(0)
            k.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            k.GetExitCodeProcess(self._h, ctypes.byref(code))
            self.returncode = int(code.value)
            self._close_handles()
        return self.returncode

    def wait(self, timeout=None):
        end = None if timeout is None else time.monotonic() + timeout
        while self.poll() is None:
            if end is not None and time.monotonic() >= end:
                import subprocess
                raise subprocess.TimeoutExpired("browser", timeout)
            time.sleep(0.02)
        return self.returncode

    def terminate(self) -> None:
        if self.returncode is None:
            import ctypes
            k = ctypes.windll.kernel32
            k.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            k.TerminateProcess(self._h, 1)

    kill = terminate


def _launch_windows(args: list[str]):
    """CreateProcessW with two anonymous pipes handed to the child as C-runtime file descriptors 3 (the browser reads) and 4 (the
    browser writes), through STARTUPINFO.lpReserved2, the layout Node and Playwright use. Only those two handles are inherited
    (PROC_THREAD_ATTRIBUTE_HANDLE_LIST). No window, no console."""
    import ctypes
    import subprocess
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    H, PTR = ctypes.c_void_p, ctypes.c_void_p
    k.CreatePipe.argtypes = [ctypes.POINTER(H), ctypes.POINTER(H), PTR, w.DWORD]
    k.SetHandleInformation.argtypes = [H, w.DWORD, w.DWORD]
    k.CloseHandle.argtypes = [H]
    k.CreateFileW.restype = H
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, PTR, w.DWORD, w.DWORD, PTR]
    k.ReadFile.argtypes = [H, PTR, w.DWORD, ctypes.POINTER(w.DWORD), PTR]
    k.WriteFile.argtypes = [H, PTR, w.DWORD, ctypes.POINTER(w.DWORD), PTR]
    k.InitializeProcThreadAttributeList.argtypes = [PTR, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    k.UpdateProcThreadAttribute.argtypes = [PTR, w.DWORD, ctypes.c_size_t, PTR, ctypes.c_size_t, PTR, PTR]
    k.DeleteProcThreadAttributeList.argtypes = [PTR]
    k.CreateProcessW.argtypes = [w.LPCWSTR, w.LPWSTR, PTR, PTR, w.BOOL, w.DWORD, PTR, w.LPCWSTR, PTR, PTR]

    class SA(ctypes.Structure):
        _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", PTR), ("bInheritHandle", w.BOOL)]

    class SI(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
                    ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
                    ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
                    ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD), ("lpReserved2", PTR),
                    ("hStdInput", PTR), ("hStdOutput", PTR), ("hStdError", PTR)]

    class SIEX(ctypes.Structure):
        _fields_ = [("StartupInfo", SI), ("lpAttributeList", PTR)]

    class PI(ctypes.Structure):
        _fields_ = [("hProcess", PTR), ("hThread", PTR), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]

    sa = SA(ctypes.sizeof(SA), None, True)
    invalid_handle = (1 << (8 * ctypes.sizeof(PTR))) - 1
    c_read, p_write, p_read, c_write = H(), H(), H(), H()   # c_*: the browser's ends; p_*: ours
    if not k.CreatePipe(ctypes.byref(c_read), ctypes.byref(p_write), ctypes.byref(sa), 0):   # we write, the browser reads (fd 3)
        raise OSError("could not create a pipe")
    if not k.CreatePipe(ctypes.byref(p_read), ctypes.byref(c_write), ctypes.byref(sa), 0):   # the browser writes (fd 4), we read
        k.CloseHandle(c_read), k.CloseHandle(p_write)
        raise OSError("could not create a pipe")
    if not (k.SetHandleInformation(p_write, 1, 0) and k.SetHandleInformation(p_read, 1, 0)):   # HANDLE_FLAG_INHERIT off for our own ends
        for hh in (c_read, p_write, p_read, c_write):
            k.CloseHandle(hh)
        raise OSError("could not keep the pipe ends private")
    nul = k.CreateFileW("NUL", 0xC0000000, 3, ctypes.byref(sa), 3, 0x80, None)   # the browser's stdin, stdout and stderr: the null device
    if nul in (None, invalid_handle):
        for hh in (c_read, p_write, p_read, c_write):
            k.CloseHandle(hh)
        raise OSError("could not open the null device")
    nul_h = H(nul)
    psize = ctypes.sizeof(PTR)
    fmt = "<Q" if psize == 8 else "<I"
    invalid = (1 << (8 * psize)) - 1
    # the C-runtime layout: a 4-byte count, then one flag byte per descriptor (FOPEN | FPIPE = 0x09), then one HANDLE per descriptor
    reserved = struct.pack("<i", 5) + bytes([0, 0, 0, 0x09, 0x09]) + b"".join(
        struct.pack(fmt, v) for v in (invalid, invalid, invalid, c_read.value, c_write.value))
    reserved_buf = ctypes.create_string_buffer(reserved, len(reserved))
    size = ctypes.c_size_t(0)
    k.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    attr = ctypes.create_string_buffer(size.value)
    inherit = (PTR * 3)(c_read.value, c_write.value, nul)
    ready = k.InitializeProcThreadAttributeList(attr, 1, 0, ctypes.byref(size)) and k.UpdateProcThreadAttribute(
        attr, 0, 0x00020002, inherit, ctypes.sizeof(inherit), None, None)   # PROC_THREAD_ATTRIBUTE_HANDLE_LIST
    if not ready:
        for hh in (c_read, p_write, p_read, c_write, nul_h):
            k.CloseHandle(hh)
        raise OSError("could not prepare the browser launch")
    si = SIEX()
    si.StartupInfo.cb = ctypes.sizeof(SIEX)
    si.StartupInfo.cbReserved2 = len(reserved)
    si.StartupInfo.dwFlags = 0x100   # STARTF_USESTDHANDLES: the null device, never this program's own console or files
    si.StartupInfo.hStdInput = si.StartupInfo.hStdOutput = si.StartupInfo.hStdError = nul
    si.StartupInfo.lpReserved2 = ctypes.cast(reserved_buf, PTR)
    si.lpAttributeList = ctypes.cast(attr, PTR)
    pi = PI()
    cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
    create = 0x08000000 | 0x00080000 | 0x00000400   # CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
    try:
        ok = k.CreateProcessW(None, cmd, None, None, True, create, None, None, ctypes.byref(si), ctypes.byref(pi))
        err = ctypes.get_last_error()
    finally:
        k.DeleteProcThreadAttributeList(attr)
        k.CloseHandle(c_read), k.CloseHandle(c_write), k.CloseHandle(nul_h)   # the browser has its own copies now
    if not ok:
        k.CloseHandle(p_write), k.CloseHandle(p_read)
        raise OSError(err, "the browser could not be started")
    try:
        proc = _WinProcess(pi.hProcess, pi.hThread, pi.dwProcessId)
        pr, pw = p_read.value, p_write.value

        def reader(n: int) -> bytes:
            buf = ctypes.create_string_buffer(n)
            got = w.DWORD(0)
            if not k.ReadFile(pr, buf, n, ctypes.byref(got), None) or got.value == 0:
                return b""
            return buf.raw[:got.value]

        def writer(data: bytes) -> None:
            view = data
            while view:
                chunk, got = view[:65536], w.DWORD(0)
                if not k.WriteFile(pw, chunk, len(chunk), ctypes.byref(got), None) or got.value == 0:
                    raise OSError("the pipe is closed")
                view = view[got.value:]

        return proc, PipeTransport(reader, writer, lambda: k.CloseHandle(pw), lambda: k.CloseHandle(pr))
    except BaseException:
        k.TerminateProcess(pi.hProcess, 1)   # nothing may keep a browser running that no object owns
        for hh in (pi.hProcess, pi.hThread, p_write, p_read):
            try:
                k.CloseHandle(hh)
            except Exception:
                pass
        raise


class _PosixProcess:
    """Just enough of subprocess.Popen for a child made by os.posix_spawn: pid, poll, wait, terminate, kill."""

    def __init__(self, pid: int):
        self.pid, self.returncode = pid, None

    def poll(self):
        if self.returncode is None:
            try:
                done, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self.returncode = -1
                return self.returncode
            if done:
                self.returncode = os.waitstatus_to_exitcode(status)
        return self.returncode

    def wait(self, timeout: float | None = None):
        end = None if timeout is None else time.monotonic() + timeout
        while self.poll() is None:
            if end is not None and time.monotonic() >= end:
                import subprocess
                raise subprocess.TimeoutExpired("browser", timeout)
            time.sleep(0.02)
        return self.returncode

    def _signal(self, sig: int) -> None:
        if self.returncode is None:
            try:
                os.kill(self.pid, sig)
            except OSError:
                pass

    def terminate(self) -> None:
        import signal
        self._signal(signal.SIGTERM)

    def kill(self) -> None:
        import signal
        self._signal(signal.SIGKILL)


def _posix_spawn_actions(p2c_r: int, c2p_w: int, devnull: str = os.devnull) -> list:
    """The file actions for the child: stdin, stdout and stderr on the null device, the pipe's read end on descriptor 3 (the browser
    reads) and the write end on descriptor 4 (the browser writes). `p2c_r` and `c2p_w` must be 5 or higher so that the two dup2 calls
    cannot overwrite each other's source."""
    return [(os.POSIX_SPAWN_OPEN, 0, devnull, os.O_RDONLY, 0),
            (os.POSIX_SPAWN_OPEN, 1, devnull, os.O_WRONLY, 0),
            (os.POSIX_SPAWN_OPEN, 2, devnull, os.O_WRONLY, 0),
            (os.POSIX_SPAWN_DUP2, p2c_r, 3),
            (os.POSIX_SPAWN_DUP2, c2p_w, 4)]


def _launch_posix(args: list[str]):
    import fcntl
    p2c_r, p2c_w = os.pipe()    # we write, the browser reads (its descriptor 3)
    c2p_r, c2p_w = os.pipe()    # the browser writes (its descriptor 4), we read
    high: list[int] = []
    try:
        for fd in (p2c_r, c2p_w):   # out of the way of 3 and 4
            high.append(fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 5))
        pid = os.posix_spawn(args[0], args, os.environ, file_actions=_posix_spawn_actions(high[0], high[1]))
    except BaseException:
        for fd in (p2c_r, p2c_w, c2p_r, c2p_w, *high):
            os.close(fd)
        raise
    for fd in (p2c_r, c2p_w, *high):
        os.close(fd)
    proc = _PosixProcess(pid)

    def reader(n: int) -> bytes:
        try:
            return os.read(c2p_r, n)
        except OSError:
            return b""

    def writer(data: bytes) -> None:
        view = memoryview(data)
        while len(view):
            view = view[os.write(p2c_w, view):]

    return proc, PipeTransport(reader, writer, lambda: os.close(p2c_w), lambda: os.close(c2p_r))


def launch_pipe(args: list[str]):
    """Start a browser (`args` begins with its path, and should include --remote-debugging-pipe); returns (process, transport)."""
    if os.name == "nt":
        return _launch_windows(args)
    return _launch_posix(args)
