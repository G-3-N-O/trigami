"""Opt-in whole-computer file access. Uses synthetic hosts or a loopback SSH fixture."""
from dataclasses import replace
from unittest.mock import patch

import pytest

from trigami.remote import gate, search, setup
from trigami.remote.ssh import Transport, Out, SshError
from trigami.remote.store import Host, Pin, HostStore, RemoteConfigError
from trigami.ui.remote_api import _tightening
from .test_remote_ui import RemoteGuiCase
from .test_remote_setup import KEY

PIN = Pin("ssh-ed25519", "AAAA", "SHA256:" + "x" * 43)
HOST = Host("lab", "192.168.1.2", "test", auth="agent", os="windows", enabled=True, pin=PIN, whole_machine=True)


@pytest.mark.parametrize("target", ["C:/", "Z:/", "E:/work/a.txt", "C:/Users/name/Desktop/note.txt",
                                    "C:/Program Files/VideoLAN/VLC/README.txt"])
def test_windows_whole_read(target):
    args = dict(host="lab", path=target)
    assert gate.check(HOST, gate.TOOL_LIST, args).verdict == "confirm"
    assert gate.check(HOST, gate.TOOL_READ, args, braveheart=True).verdict == "allow"
    assert gate.check(HOST, gate.TOOL_WRITE, dict(args, content="x"), braveheart=True).verdict == "deny"
    rw = replace(HOST, access="rw")
    expected = "deny" if target.endswith("/") else "allow"
    assert gate.check(rw, gate.TOOL_WRITE, dict(args, content="x"), braveheart=True).verdict == expected


@pytest.mark.parametrize("path", ["C:/Users/test/.ssh/key", "C:/ProgramData/ssh/sshd_config",
                                  "//host/share/test", "C:/a:secret", "C:/../test", "C:/nul", "C:/a./b"])
def test_sensitive_and_invalid_paths_blocked_even_with_admin_and_braveheart(path):
    admin = replace(HOST, require_admin=True, access="rw")
    for tool in [gate.TOOL_READ, gate.TOOL_LIST, gate.TOOL_WRITE, gate.TOOL_SEARCH]:
        assert gate.check_paths(admin, tool, {"path": path})[1].verdict == "deny"


def test_scoped_folder_and_whole_are_distinct():
    folders = replace(HOST, whole_machine=False, roots=("/E:/demo",))
    assert gate.check_paths(folders, gate.TOOL_READ, {"path": "C:/notes"})[1].rule == "remote.outside_roots"
    for tool in [gate.TOOL_RUN, gate.TOOL_JOB_START]:
        args = {"host": "lab", "command": "dir"}
        assert gate.check(folders, tool, args).verdict == "confirm"
        assert gate.check(HOST, tool, args, braveheart=True).verdict == "deny"
    assert gate.check(replace(HOST, access="rw", require_admin=True), gate.TOOL_RUN,
                      {"host": "lab", "command": "shutdown /s"}, braveheart=True).verdict == "deny"
    for tool in (gate.TOOL_JOB_CHECK, gate.TOOL_JOB_STOP):
        assert gate.check(HOST, tool, {"host": "lab", "job": "0" * 12}, braveheart=True).verdict == "deny"
    assert not _tightening(HOST, {"whole_machine": False})
    assert not replace(HOST, os="").file_roots
    posix = replace(HOST, os="posix")
    assert posix.file_roots == ("/",)
    hits, _, dropped = search.parse("/work/note:4:ok\n/work/.ssh/key:2:bad\n/tmp/file:2:x\n#files 3\n",
                                    False, posix.file_roots, "/work")
    assert len(hits) == 1 and dropped == 2


@pytest.mark.parametrize("key", ["whole_machine", "require_admin"])
def test_new_permissions_are_boolean_and_local(tmp_path, key):
    store = HostStore(tmp_path)
    old = store.put("lab", dict(address=HOST.address, account="reader", auth="agent", access="rw", os="windows"))
    assert not _tightening(old, {key: True})
    for value in (1, "false", None, []):
        with pytest.raises(RemoteConfigError):
            store.put("lab", {key: value})


def test_turn_on_requires_fresh_review_and_reverting_restores_saved_folders(tmp_path):
    store = HostStore(tmp_path)
    store.put("lab", dict(address=HOST.address, account="reader", auth="agent", os="windows", roots=["C:/work"]))
    store.set_pin("lab", PIN)
    old = store.set_enabled("lab", True)
    assert not store.put("lab", dict(whole_machine=True)).enabled
    with pytest.raises(RemoteConfigError):
        store.set_enabled("lab", True, checked=old)
    assert len(store.set_enabled("lab", True).file_roots) == 26
    assert not store.put("lab", dict(access="rw")).enabled
    assert HostStore(tmp_path).get("lab").whole_machine
    assert store.put("lab", dict(whole_machine=False)).file_roots == ("/C:/work",)
    with pytest.raises(RemoteConfigError):
        store.put("lab", dict(roots=["C:/"]))
    with pytest.raises(RemoteConfigError):
        store.put("lab", dict(access="ro", require_admin=True))


@pytest.mark.parametrize("os_kind,reply", [("windows", "trigami-admin\r\n"), ("posix", "staff wheel")])
def test_admin_check_uses_fixed_command_and_pinned_host(tmp_path, os_kind, reply):
    t = Transport(tmp_path)
    with patch.object(t, "_run_ssh", return_value=Out(0, reply, "")) as invoke:
        t.check_admin(HOST, PIN, os_kind)
        assert invoke.call_args.kwargs["pin"] == PIN
        for failure in (Out(1, reply, ""), Out(0, "not-admin", ""), Out(0, reply, "", timed_out=True)):
            invoke.return_value = failure
            with pytest.raises(SshError):
                t.check_admin(HOST, PIN, os_kind)


class TestScopeApi(RemoteGuiCase):
    def test_admin_must_be_verified_before_enabling(self):
        _, _, h = self.put(access="rw", require_admin=True, whole_machine=True, os="windows")
        assert h["require_admin"] and h["whole_machine"] and not h["enabled"]
        mgr = self.inst.app._remote
        mgr.store.set_pin("box", PIN)
        with patch.object(mgr.transport, "check_admin", side_effect=SshError("no admin")):
            assert self.c.post("/api/remote/hosts/box/enable", {"enabled": True})[0] == 400
        assert not mgr.store.get("box").enabled
        with patch.object(mgr.transport, "check_admin") as verify:
            assert self.c.post("/api/remote/hosts/box/enable", {"enabled": True})[0] == 200
            verify.assert_called_once()
        assert mgr.store.get("box").enabled

    def test_broader_scope_remains_local_even_with_a_saved_host(self):
        self.put(access="rw")
        with patch("trigami.ui.remote_api._local_only", side_effect=RuntimeError("local only")) as local:
            from trigami.ui.remote_api import put_host
            for option in ("whole_machine", "require_admin"):
                with pytest.raises(RuntimeError, match="local only"):
                    put_host(self.inst.app, None, {option: True}, "box")
            assert local.call_count == 2
        h = self.inst.app._remote.store.get("box")
        assert not h.whole_machine and not h.require_admin

    def test_failed_admin_probe_does_not_pin_or_turn_on(self):
        self.put(access="rw", require_admin=True, whole_machine=True, os="windows")
        mgr = self.inst.app._remote
        with patch.object(mgr.transport, "keyscan", return_value=PIN), \
                patch.object(mgr.transport, "probe", return_value=("windows", "C:/Users/test")), \
                patch.object(mgr.transport, "check_admin", side_effect=SshError("no admin")):
            mgr.test("box")
            with pytest.raises(SshError):
                mgr.test("box", PIN.fingerprint)
        assert mgr.store.get("box").pin is None
        assert not mgr.store.get("box").enabled

    def test_easy_setup_modes_start_off(self):
        for preset in ("look", "folders", "admin"):
            with patch.object(setup, "ensure_key", return_value=(self.home / preset, KEY)):
                status, _, data = self.c.post("/api/remote/setup", dict(
                    name=preset, account="reader", address="192.168.1.2", os="windows", preset=preset,
                    whole_machine=True, roots=[]))
            assert status == 200, data.get("error")
            h = data["host"]
            assert h["whole_machine"] and not h["enabled"]
            assert h["access"] == ("ro" if preset == "look" else "rw")
            assert h["require_admin"] == (preset == "admin")

    def test_fingerprint_belongs_to_the_reviewed_login(self):
        self.put(os="windows")
        mgr = self.inst.app._remote
        with patch.object(mgr.transport, "keyscan", return_value=PIN), \
                patch.object(mgr.transport, "probe", return_value=("windows", "")) as probe:
            mgr.test("box")
            mgr.store.put("box", {"account": "other"})
            with pytest.raises(RemoteConfigError):
                mgr.test("box", PIN.fingerprint)
            probe.assert_not_called()
        assert mgr.store.get("box").pin is None

    def test_change_during_sign_in_cannot_pin_new_target_or_change_os(self):
        self.put(os="windows")
        mgr = self.inst.app._remote

        def changed(host, pin):
            mgr.store.put(host.name, {"port": host.port + 1})
            return "posix", "/home/reader"

        with patch.object(mgr.transport, "keyscan", return_value=PIN), \
                patch.object(mgr.transport, "probe", side_effect=changed):
            mgr.test("box")
            with pytest.raises(RemoteConfigError):
                mgr.test("box", PIN.fingerprint)
            assert mgr.store.get("box").pin is None
            mgr.store.set_pin("box", PIN)
            with pytest.raises(RemoteConfigError):
                mgr.test("box")
            assert mgr.store.get("box").os == "windows"

    def test_recheck_failure_switches_off_only_the_same_administrator(self):
        self.put(access="rw", require_admin=True, whole_machine=True, os="windows")
        mgr = self.inst.app._remote
        h = mgr.store.set_pin("box", PIN)
        active = mgr.store.set_enabled("box", True, checked=h)
        with patch.object(mgr.transport, "probe", return_value=("windows", "C:/Users/test")), \
                patch.object(mgr.transport, "check_admin", side_effect=SshError("no admin")):
            status, _, err = self.c.post("/api/remote/hosts/box/test", {})
            assert status == 400 and "switched off" in err["error"]
            assert mgr.store.get("box") == h
            assert mgr._live(active) is None
            mgr.store.set_enabled("box", True, checked=h)
            assert self.c.post("/api/remote/hosts/box/enable", {"enabled": True})[0] == 400
            assert not mgr.store.get("box").enabled

    def test_phone_shows_scope_and_rejects_change_while_waiting(self):
        from trigami.ui import remote_api
        from .test_remote_setup import FakePhone
        app = self.inst.app
        self.put(access="rw", require_admin=True, whole_machine=True, os="windows")
        mgr = app._remote
        mgr.store.set_pin("box", PIN)

        def answer(*args):
            assert "Administrator" in args[2] and "whole computer" in args[2]
            mgr.store.put("box", {"account": "other"})
            return True

        from trigami.remote.store import write_settings
        write_settings(self.home, True)
        with patch.object(remote_api, "_is_remote_request", return_value=True), \
                patch("trigami.ui.phone_api.bridge", return_value=FakePhone()), \
                patch.object(app.broker, "ask_phone_only", side_effect=answer) as ask, \
                patch.object(mgr.transport, "check_admin") as admin:
            assert self.c.post("/api/remote/hosts/box/enable", {"enabled": True})[0] == 409
            ask.assert_called_once()
            admin.assert_not_called()
        assert not mgr.store.get("box").enabled

    def test_dropping_admin_check_requires_local_review_and_new_enable(self):
        self.put(access="rw", require_admin=True, whole_machine=True, os="windows")
        mgr = self.inst.app._remote
        host = mgr.store.set_pin("box", PIN)
        active = mgr.store.set_enabled("box", True, checked=host)
        assert not _tightening(active, {"require_admin": False})
        changed = mgr.store.put("box", {"require_admin": False})
        assert not changed.enabled
        replacement = mgr.store.set_enabled("box", True)
        with patch.object(mgr.transport, "check_admin", side_effect=SshError("no admin")):
            with pytest.raises(RemoteConfigError):
                mgr.verify_admin(active, PIN, "windows")
        assert mgr.store.get("box") == replacement
