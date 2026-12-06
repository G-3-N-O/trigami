"""Build 69 (vault): the headless browser talks over --remote-debugging-pipe, so it listens on no TCP port."""
import json
import os
import socket
import subprocess
import threading
import time

import pytest

from trigami import browser as B
from trigami import cdp as C


def test_the_transport_splits_nul_terminated_messages_and_ends_cleanly():
    chunks = [b'{"id":1}\0{"id"', b':2}\0', b""]
    sent = []
    t = C.PipeTransport(lambda n: chunks.pop(0), lambda d: sent.append(d))
    t.settimeout(2)
    assert t.recv_text() == '{"id":1}' and t.recv_text() == '{"id":2}'
    with pytest.raises(C.CdpError):
        t.recv_text()
    with pytest.raises(C.CdpError):
        t.recv_text()                       # stays at the end
    t.send_text('{"id":3}')
    assert sent == [b'{"id":3}\0']
    t.close()
    with pytest.raises(C.CdpError):
        t.send_text("x")


def test_a_silent_transport_times_out_like_a_socket():
    gate = threading.Event()
    t = C.PipeTransport(lambda n: (gate.wait(5), b"")[1], lambda d: None)
    t.settimeout(0.1)
    with pytest.raises(socket.timeout):
        t.recv_text()
    gate.set()


def test_cdp_works_over_the_transport():
    replies = [b'{"method":"Page.loadEventFired","params":{"t":1}}\0{"id":1,"result":{"ok":true}}\0']
    gate = threading.Event()

    def read(n):
        if replies:
            return replies.pop(0)
        gate.wait(5)
        return b""
    t = C.PipeTransport(read, lambda d: None)
    cdp = C.Cdp(t)
    assert cdp.call("Page.enable") == {"ok": True}
    assert cdp.wait_event("Page.loadEventFired", timeout=1) == {"t": 1}
    gate.set()


def test_the_launch_flag_is_the_pipe_and_no_port_flag_remains():
    src = open(B.__file__, encoding="utf-8").read()
    assert "--remote-debugging-pipe" in src and "--remote-debugging-port" not in src and "DevToolsActivePort" not in src


@pytest.mark.skipif(not B.find_browser(), reason="needs Microsoft Edge or Chrome on this computer (headless, run on DEVBOX only)")
def test_a_real_browser_answers_over_the_pipe_and_listens_on_no_port(tmp_path):
    page = tmp_path / "t.html"
    page.write_text("<html><head><title>pipe ok</title></head><body>hi</body></html>", encoding="utf-8")
    b = B.Browser(B.find_browser(), tmp_path / "par", "local", root=tmp_path)
    b.start()
    try:
        pid = b.proc.pid
        b.cdp.call("Page.navigate", {"url": page.as_uri()}, session=b.sid)
        time.sleep(1)
        title = b.cdp.call("Runtime.evaluate", {"expression": "document.title"}, session=b.sid)["result"]["value"]
        assert title == "pipe ok"
        if os.name == "nt":
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId | ConvertTo-Json -Compress"],
                                 capture_output=True, text=True, timeout=60).stdout
            rows = json.loads(out)
            ids, grew = {pid}, True
            while grew:
                grew = False
                for r in rows:
                    if r["ParentProcessId"] in ids and r["ProcessId"] not in ids:
                        ids.add(r["ProcessId"])
                        grew = True
            for proto in ("tcp", "tcpv6"):
                net = subprocess.run(["netstat", "-ano", "-p", proto], capture_output=True, text=True, timeout=30).stdout
                for line in net.splitlines():
                    parts = line.split()
                    if len(parts) >= 5 and parts[3] == "LISTENING" and parts[4].isdigit():
                        assert int(parts[4]) not in ids, line
    finally:
        b.close()
    assert b.proc is None


def test_a_32_mb_message_is_read_quickly_and_whole():
    big = b'{"d":"' + b"a" * (32 * 1024 * 1024 - 100) + b'"}\0'
    pos = [0]
    gate = threading.Event()

    def read(n):
        if pos[0] >= len(big):
            gate.wait(5)
            return b""
        chunk = big[pos[0]:pos[0] + n]
        pos[0] += len(chunk)
        return chunk
    t = C.PipeTransport(read, lambda d: None)
    t.settimeout(20)
    t0 = time.monotonic()
    msg = t.recv_text()
    assert time.monotonic() - t0 < 10
    assert len(msg) == len(big) - 1
    gate.set()


def test_the_queue_cap_blocks_the_reader_until_messages_are_taken():
    q = C._ByteQueue(100)
    assert q.put("a", 60)
    done = threading.Event()

    def second():
        q.put("b", 60)
        done.set()
    threading.Thread(target=second, daemon=True).start()
    assert not done.wait(0.3)               # 120 bytes would pass the cap: the put waits
    assert q.get(1) == "a"
    assert done.wait(2)
    assert q.get(1) == "b"
    assert q.put("big", 500)                # one message over the cap still gets in when the queue is empty
    th = threading.Thread(target=lambda: q.put("c", 10), daemon=True)
    th.start()
    time.sleep(0.2)
    q.shut()                                # closing lets a waiting put go
    th.join(2)
    assert not th.is_alive()


def test_only_the_reader_thread_closes_the_read_end():
    closed, gate = [], threading.Event()
    t = C.PipeTransport(lambda n: (gate.wait(5), b"")[1], lambda d: None, closer=lambda: closed.append("w"),
                        release=lambda: closed.append("r"))
    t.close()
    assert closed == ["w"]                  # the reader is still inside its read: the read end stays open
    gate.set()
    t._thread.join(2)
    assert closed == ["w", "r"]


def test_close_does_not_wait_for_a_blocked_write():
    block, started, gate = threading.Event(), threading.Event(), threading.Event()

    def write(d):
        started.set()
        block.wait(5)
    t = C.PipeTransport(lambda n: (gate.wait(5), b"")[1], write)
    threading.Thread(target=lambda: t.send_text("x"), daemon=True).start()
    assert started.wait(2)
    t0 = time.monotonic()
    t.close()
    assert time.monotonic() - t0 < 1
    block.set()
    gate.set()


def _fake_posix(monkeypatch):
    monkeypatch.setattr(os, "POSIX_SPAWN_OPEN", 0, raising=False)
    monkeypatch.setattr(os, "POSIX_SPAWN_DUP2", 2, raising=False)


def test_posix_spawn_actions_put_the_pipe_ends_on_descriptors_3_and_4(monkeypatch):
    _fake_posix(monkeypatch)
    acts = C._posix_spawn_actions(7, 8, "NULDEV")
    assert (2, 7, 3) in acts and (2, 8, 4) in acts
    assert acts[:3] == [(0, 0, "NULDEV", os.O_RDONLY, 0), (0, 1, "NULDEV", os.O_WRONLY, 0), (0, 2, "NULDEV", os.O_WRONLY, 0)]
    assert acts.index((2, 7, 3)) < acts.index((2, 8, 4)) and len(acts) == 5


def test_the_posix_launch_uses_posix_spawn_without_pass_fds_or_preexec(monkeypatch):
    import sys
    import types
    _fake_posix(monkeypatch)
    fake_fcntl = types.SimpleNamespace(F_DUPFD_CLOEXEC=1030, fcntl=lambda fd, cmd, arg: 100 + fd)
    monkeypatch.setitem(sys.modules, "fcntl", fake_fcntl)
    closed, spawned = [], {}
    pipes = iter([(10, 11), (12, 13)])
    monkeypatch.setattr(os, "pipe", lambda: next(pipes))
    monkeypatch.setattr(os, "close", lambda fd: closed.append(fd))
    monkeypatch.setattr(os, "posix_spawn", lambda path, argv, env, **kw: spawned.update(path=path, argv=argv, kw=kw) or 4321, raising=False)
    monkeypatch.setattr(C, "PipeTransport", lambda *a, **k: "transport")
    proc, tr = C._launch_posix(["/usr/bin/browser", "--remote-debugging-pipe"])
    assert proc.pid == 4321 and tr == "transport"
    assert spawned["path"] == "/usr/bin/browser" and set(spawned["kw"]) == {"file_actions"}
    assert (2, 110, 3) in spawned["kw"]["file_actions"] and (2, 113, 4) in spawned["kw"]["file_actions"]
    assert sorted(closed) == sorted([10, 13, 110, 113])   # the child's ends and the spare copies are closed in the parent

def test_R6V_a_send_behind_a_blocked_write_gives_up_and_a_closed_channel_is_not_written():
    block, started, gate = threading.Event(), threading.Event(), threading.Event()

    def write(d):
        started.set()
        block.wait(5)
    t = C.PipeTransport(lambda n: (gate.wait(5), b"")[1], write)
    threading.Thread(target=lambda: t.send_text("x"), daemon=True).start()
    assert started.wait(2)
    t0 = time.monotonic()
    with pytest.raises(C.CdpError):
        t.send_text("y")                                  # the lock is held by the stuck write
    assert time.monotonic() - t0 < 4
    t.close()
    with pytest.raises(C.CdpError):
        t.send_text("z")
    block.set()
    gate.set()


def test_R6V_browser_close_skips_the_polite_close_on_a_closed_channel_and_still_kills(monkeypatch, tmp_path):
    called = []
    ws = type("W", (), {"_closed": True})()
    cdp = type("C", (), {"ws": ws, "call": lambda self, *a, **k: called.append(a), "close": lambda self: called.append("close")})()
    killed = []
    proc = type("P", (), {"pid": 1, "poll": lambda self: None, "terminate": lambda self: killed.append("t"),
                          "wait": lambda self, timeout=None: None, "kill": lambda self: killed.append("k")})()
    b = B.Browser("exe", tmp_path / "p", "web")
    b.cdp, b.proc, b.profile = cdp, proc, None
    monkeypatch.setattr(B.subprocess, "run", lambda *a, **k: killed.append("taskkill"))
    b.close()
    assert called == ["close"] and killed and b.proc is None
