"""Build 126, part B: "Don't ask again on this computer" on the box of a network dashboard with administrator rights.
Fakes only: an injected registry and box. conftest.py fails any test that reaches the real ones."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import uacwatch
from trigami.config import audit_log_path
from trigami.ui import api, launch, windows_admin as wa
from trigami.ui.store import ApiError

from .test_build84_lines import as_remote, call, new_app

SID = "S-1-5-21-1-2-3-1001"
HOST = "0.0.0.0"
ROOT = Path(__file__).resolve().parent.parent


class FakeKey:
    def __init__(self):
        self.values: dict = {}
        self.calls: list[str] = []
        self.fail: set[str] = set()

    def _go(self, what):
        self.calls.append(what)
        if what in self.fail:
            raise PermissionError(what)

    def read(self, name):
        self._go("read")
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name]

    def write(self, name, text):
        self._go("write")
        self.values[name] = text

    def names(self):
        self._go("names")
        return list(self.values)

    def delete(self, name):
        self._go("delete")
        return self.values.pop(name, None) is not None


class Box:
    def __init__(self, answer=(True, True)):
        self.answer, self.shown = answer, 0
        self.details, self.tick = "", None

    def __call__(self, details, tick):
        self.shown, self.details, self.tick = self.shown + 1, details, tick
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def windows(monkeypatch, *, elevated=True, sid=SID):
    monkeypatch.setattr(wa, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(uacwatch, "running_elevated", lambda: elevated)
    monkeypatch.setattr(uacwatch, "elevation", lambda: elevated)
    monkeypatch.setattr(wa, "_user_sid", lambda: sid)


@pytest.fixture
def home(tmp_path, monkeypatch):
    windows(monkeypatch)
    folder = tmp_path / "Home"
    folder.mkdir()
    return folder


def rows(home):
    path = audit_log_path(home)
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if '"windows_admin' in x]


def said(row, name):
    args = row["args"]
    return (json.loads(args) if isinstance(args, str) else args)[name]


def start(home, key, box, host=HOST, plain=False):
    return wa.allow_network_start(home, host, plain, registry=key, dialog=box)


def remembered(home, key):
    assert start(home, key, Box())
    (name, text), = key.values.items()
    return name, json.loads(text)


def test_a_tick_with_yes_is_remembered_and_the_next_start_does_not_ask(home):
    key, box = FakeKey(), Box()
    assert start(home, key, box) and box.shown == 1
    name, entry = remembered(home, key)
    folder = str(home.resolve()).lower()
    assert name == f"{SID}|{folder}"
    assert entry == {"v": 1, "sid": SID, "folder": folder, "host": HOST, "plain_http": False, "date": date.today().isoformat()}
    again = Box((False, False))
    assert start(home, key, again) and again.shown == 0
    assert wa.remembered_date(home, HOST, False, registry=key) == date.today().isoformat()
    first, second = rows(home)[0], rows(home)[-1]
    assert [said(first, k) for k in ("answer", "tick", "stored", "box")] == ["yes", "yes", "yes", "task_dialog"]
    assert first["verdict"] == "allow" and first["confirmed"] is True
    assert said(second, "asked") == "no" and second["auto_allowed"] is True and second["confirmed"] is None


@pytest.mark.parametrize("change", ["sid", "folder", "host", "plain"])
def test_each_bound_item_changed_alone_asks_again(home, monkeypatch, tmp_path, change):
    key = FakeKey()
    remembered(home, key)
    where, host, plain = home, HOST, False
    if change == "sid":
        monkeypatch.setattr(wa, "_user_sid", lambda: SID + "9")
    elif change == "folder":
        where = tmp_path / "other"
        where.mkdir()
    elif change == "host":
        host = "::"
    else:
        plain = True
    box = Box((False, False))
    assert not start(where, key, box, host, plain) and box.shown == 1
    assert wa.remembered_date(where, host, plain, registry=key) == ""


@pytest.mark.parametrize("change", ["sid", "folder", "host", "plain_http"])
def test_the_data_is_compared_too_not_only_the_name(home, change):
    key = FakeKey()
    name, entry = remembered(home, key)
    entry[change] = True if change == "plain_http" else entry[change] + "x"
    key.values[name] = json.dumps(entry)
    box = Box((False, False))
    assert not start(home, key, box) and box.shown == 1


def bad_entries(entry):
    without = {k: v for k, v in entry.items() if k != "date"}
    yield from ["", "{", "[]", "null", "true", '"yes"', "1", "[" * 3000, "{" + " " * 5000 + "}"]
    for changed in (without, {**entry, "extra": 1}, {**entry, "v": 2}, {**entry, "v": True}, {**entry, "v": "1"},
                    {**entry, "v": 1.0}, {**entry, "plain_http": 0}, {**entry, "plain_http": "false"}, {**entry, "date": ""},
                    {**entry, "date": 20261227}, {**entry, "date": "2026-13-40"}, {**entry, "date": "20261227"},
                    {**entry, "date": None}, {**entry, "host": None}):
        yield json.dumps(changed)
    yield from [b"{}", 1, None, ["x"], json.dumps(entry).encode()]  # another registry type


def test_malformed_data_asks(home):
    key = FakeKey()
    name, entry = remembered(home, key)
    for bad in bad_entries(entry):
        key.values[name] = bad
        box = Box((False, False))
        assert not start(home, key, box), bad
        assert box.shown == 1, bad
        assert wa.remembered_date(home, HOST, False, registry=key) == "", bad


def test_an_unreadable_key_asks(home):
    key = FakeKey()
    remembered(home, key)
    key.fail = {"read"}
    box = Box((False, False))
    assert not start(home, key, box) and box.shown == 1


@pytest.mark.parametrize("answer", [(False, True), (False, False), (1, True), ("yes", True)])
def test_a_tick_without_yes_counts_for_nothing(home, answer):
    key = FakeKey()
    assert not start(home, key, Box(answer))
    assert not key.values and "write" not in key.calls
    row = rows(home)[-1]
    assert [said(row, k) for k in ("answer", "tick", "stored")] == ["no", "yes" if answer[1] else "no", "no"]
    assert row["verdict"] == "deny"


def test_yes_without_the_tick_stores_nothing(home):
    key = FakeKey()
    assert start(home, key, Box((True, False))) and not key.values
    assert said(rows(home)[-1], "tick") == "no"


@pytest.mark.parametrize("fail", [{"write"}, {"read"}])
def test_a_failure_to_store_never_blocks_the_start(home, fail):
    key = FakeKey()
    key.fail = fail
    assert start(home, key, Box())
    assert said(rows(home)[-1], "stored") == "no"


def test_without_a_user_id_it_asks_and_stores_nothing(home, monkeypatch):
    def none():
        raise OSError("no token")

    monkeypatch.setattr(wa, "_user_sid", none)
    key, box = FakeKey(), Box()
    assert start(home, key, box) and box.shown == 1 and not key.calls
    assert said(rows(home)[-1], "stored") == "no"
    assert wa.remembered_date(home, HOST, False, registry=key) == ""


def test_not_elevated_reads_and_asks_nothing(home, monkeypatch):
    windows(monkeypatch, elevated=False)
    key, box = FakeKey(), Box((False, False))
    assert start(home, key, box) and box.shown == 0 and not key.calls and not rows(home)
    assert wa.remembered_date(home, HOST, False, registry=key) == "" and not key.calls


def test_other_systems_are_untouched(home, monkeypatch):
    monkeypatch.setattr(wa, "sys", SimpleNamespace(platform="linux"))
    key, box = FakeKey(), Box((False, False))
    assert start(home, key, box) and box.shown == 0 and not key.calls and not rows(home)
    assert wa.remembered_date(home, HOST, False, registry=key) == "" and not key.calls
    source = Path(wa.__file__).read_text(encoding="utf-8")
    assert not [x for x in source.splitlines() if x.startswith(("import ctypes", "import winreg", "from ctypes"))]


def test_a_box_that_cannot_be_drawn_falls_back_to_the_plain_one(home, monkeypatch):
    asked = []
    monkeypatch.setattr(wa, "_local_confirmation", lambda message: asked.append(message) or True)
    key = FakeKey()
    assert start(home, key, Box(OSError("no box"))) and len(asked) == 1 and not key.values
    assert "change the whole PC" in asked[0]
    row = rows(home)[-1]
    assert [said(row, k) for k in ("answer", "tick", "box")] == ["yes", "no", "message_box"]
    monkeypatch.setattr(wa, "_local_confirmation", lambda message: False)
    assert not start(home, key, Box(AttributeError("x")))


def test_both_boxes_failing_is_no(home, monkeypatch):
    def broken(message):
        raise RuntimeError("no user32")

    monkeypatch.setattr(wa, "_local_confirmation", broken)
    assert not start(home, FakeKey(), Box(ValueError("x")))
    assert rows(home)[-1]["verdict"] == "deny"


@pytest.mark.skipif(os.name != "nt", reason="Windows")
def test_the_real_user_id_is_read_from_the_token():
    sid = wa._user_sid()  # its own token only: no registry, no box
    assert sid.startswith("S-1-") and wa._user_sid() == sid


def test_the_headers_structure_is_packed():
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        pytest.skip("64-bit layout")
    assert ctypes.sizeof(wa._task_config_type()) == 160


def test_the_key_is_in_hklm_64_bit_view(monkeypatch):
    seen = []

    class Handle:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    kinds = {"text": 1, "binary": 3}
    fake = SimpleNamespace(
        HKEY_LOCAL_MACHINE="HKLM", KEY_WOW64_64KEY=0x100, KEY_QUERY_VALUE=1, KEY_SET_VALUE=2, REG_SZ=1,
        OpenKeyEx=lambda root, path, res, access: seen.append((root, path, access)) or Handle(),
        CreateKeyEx=lambda root, path, res, access: seen.append((root, path, access)) or Handle(),
        QueryValueEx=lambda key, name: ("data", kinds[name]),
        QueryInfoKey=lambda key: (0, 2, 0), EnumValue=lambda key, i: (f"v{i}", "", 1),
        SetValueEx=lambda key, name, res, kind, text: seen.append((name, kind, text)),
        DeleteValue=lambda key, name: seen.append(("deleted", name)))
    monkeypatch.setattr(wa, "_winreg", lambda: fake)
    key = wa.AdminStartKey()
    assert key.read("text") == "data"
    with pytest.raises(ValueError):
        key.read("binary")
    key.write("n", "t")
    key.delete("n")
    assert key.names() == ["v0", "v1"]
    opened = [x for x in seen if x[0] == "HKLM"]
    assert len(opened) == 5 and all(x[1] == r"SOFTWARE\G3NO SYSTEMS\Trigami\AdminStart" and x[2] & 0x100 for x in opened)
    assert ("n", 1, "t") in seen and ("deleted", "n") in seen


# ---- review follow-ups ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("answer", [(False, False), (False, True), (True, False)])
def test_a_later_answer_without_the_tick_ends_the_older_yes(home, answer):
    key = FakeKey()
    remembered(home, key)
    start(home, key, Box(answer), "::")  # another address: the box is back
    assert not key.values


def test_a_failure_to_remove_never_changes_the_answer(home):
    key = FakeKey()
    key.fail = {"delete"}
    assert start(home, key, Box((True, False))) and not start(home, key, Box((False, False)))


@pytest.mark.parametrize("host", ["mypc", "mypc.local", "", "fe80::1%12", "192.0.2.66 "])
def test_a_name_or_a_zoned_address_is_never_remembered(home, host):
    key, box = FakeKey(), Box((True, True))  # even a box that claims a tick
    assert start(home, key, box, host) and box.tick is False
    assert "write" not in key.calls and said(rows(home)[-1], "tick") == "no"
    name = f"{SID}|{str(home.resolve()).lower()}"
    key.values[name] = json.dumps({"v": 1, "sid": SID, "folder": str(home.resolve()).lower(), "host": host, "plain_http": False,
                                   "date": "2026-12-27"})
    assert wa.remembered_date(home, host, False, registry=key) == ""
    again = Box((False, False))
    assert not start(home, key, again, host) and again.shown == 1


@pytest.mark.parametrize("host", ["192.0.2.66", "0.0.0.0", "::", "fd00::5"])
def test_an_address_gets_the_tick(home, host):
    key, box = FakeKey(), Box()
    assert start(home, key, box, host) and box.tick is True and key.values


@pytest.mark.parametrize("plain", [False, True])
def test_the_box_says_the_address_and_the_folder(home, monkeypatch, plain):
    box = Box((False, False))
    start(home, FakeKey(), box, "192.0.2.66", plain)
    address = "Address: 192.0.2.66" + (" (not encrypted)" if plain else "")
    folder = wa._shown(str(home.resolve()), 70)  # the box cuts a long path in the middle; how it cuts is tested below
    assert folder.endswith("Home") and box.details == f"{address}\nFolder: {folder}"
    asked = []
    monkeypatch.setattr(wa, "_local_confirmation", lambda message: asked.append(message) or False)
    start(home, FakeKey(), Box(OSError("no box")), "192.0.2.66", plain)
    assert asked[0].endswith("\n\n" + box.details)


def test_what_the_box_shows_is_cleaned_and_cut(tmp_path):
    details = wa._details(tmp_path / ("x" * 300) / "end", "a\r\nFolder: C:\\fake\u202e\u2028" + "h" * 200, False)
    lines = details.split("\n")
    assert len(lines) == 2 and lines[1].startswith("Folder: ") and lines[1].endswith("end") and "..." in lines[1]
    assert len(lines[0]) <= 70 and len(lines[1]) <= 100
    assert not any(c in details for c in "\r\u202e\u2028")


@pytest.mark.parametrize("answer", [True, False])
def test_an_unknown_elevation_asks_with_the_plain_box_and_reads_nothing(home, monkeypatch, answer):
    key = FakeKey()
    remembered(home, key)
    key.calls.clear()
    monkeypatch.setattr(uacwatch, "running_elevated", lambda: False)
    monkeypatch.setattr(uacwatch, "elevation", lambda: None)
    asked = []
    monkeypatch.setattr(wa, "_local_confirmation", lambda message: asked.append(message) or answer)
    box = Box()
    assert start(home, key, box) is answer
    assert len(asked) == 1 and box.shown == 0 and "read" not in key.calls and "write" not in key.calls
    assert said(rows(home)[-1], "elevation") == "unknown"
    monkeypatch.setattr(uacwatch, "elevation", lambda: False)
    assert start(home, key, box) and len(asked) == 1


REAL_ELEVATION = uacwatch.elevation  # taken at import, before conftest wraps it


def test_elevation_is_none_only_when_windows_does_not_say(monkeypatch):
    monkeypatch.setattr(uacwatch, "sys", SimpleNamespace(platform="linux"))
    assert REAL_ELEVATION() is False
    monkeypatch.setattr(uacwatch, "sys", SimpleNamespace(platform="win32"))

    def broken(*args, **kwargs):
        raise OSError("no")

    monkeypatch.setattr(ctypes, "WinDLL", broken, raising=False)
    assert REAL_ELEVATION() is None


def test_a_first_reading_that_failed_cannot_let_an_elevated_start_through(home, monkeypatch):
    monkeypatch.setattr(uacwatch, "running_elevated", lambda: False)
    box = Box((False, False))  # elevation() still says True
    assert not start(home, FakeKey(), box) and box.shown == 1


def test_the_log_says_removed_only_when_something_was(app, key):
    app.set_braveheart(True)
    app.set_braveheart(False)
    assert not rows(app.home)
    remembered(app.home, key)
    start(app.home, key, Box((False, False)), "::")
    assert said(rows(app.home)[-1], "removed") == "yes"
    start(app.home, key, Box((False, False)), "::")
    assert "removed" not in json.dumps(rows(app.home)[-1])


def test_uninstall_removes_this_users_answers_only():
    key = FakeKey()
    key.values = {f"{SID}|c:\\a": "x", f"{SID}|c:\\b": "y", f"{SID}9|c:\\a": "z"}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(wa, "_user_sid", lambda: SID)
        wa.forget_all_of_this_user(registry=key)
        assert list(key.values) == [f"{SID}9|c:\\a"]
        patch.setattr(wa, "_user_sid", lambda: "")
        key.values["|odd"] = "x"
        wa.forget_all_of_this_user(registry=key)
        key.fail = {"names"}
        wa.forget_all_of_this_user(registry=key)
    assert list(key.values) == [f"{SID}9|c:\\a", "|odd"]


@pytest.mark.parametrize("elevated", [True, False])
@pytest.mark.parametrize("installed", [True, False])
def test_the_uninstall_step_asks_windows_nothing_extra(tmp_path, monkeypatch, elevated, installed):
    from trigami import sandbox_net, uninstall
    forgotten, ran = [], []
    monkeypatch.setattr(uninstall, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(uacwatch, "running_elevated", lambda: elevated)
    monkeypatch.setattr(wa, "forget_all_of_this_user", lambda: forgotten.append(1))
    monkeypatch.setattr(sandbox_net, "installed", lambda: installed)
    monkeypatch.setattr(sandbox_net, "run_elevated", lambda action: ran.append(action) or (True, ""))
    uninstall.remove_network_block(tmp_path)
    assert forgotten == ([1] if elevated else []) and ran == (["uninstall"] if installed else [])


def test_the_elevated_uninstall_helper_forgets_and_removes(monkeypatch):
    from trigami import sandbox_net
    done = []
    monkeypatch.setattr(wa, "forget_all_of_this_user", lambda: done.append("answer"))
    monkeypatch.setattr(sandbox_net, "remove", lambda: done.append("block"))
    assert sandbox_net._cli("uninstall") == sandbox_net.ERR_OK and done == ["answer", "block"]
    done.clear()
    assert sandbox_net._cli("remove") == sandbox_net.ERR_OK and done == ["block"]


@pytest.mark.parametrize("off", ["option", "braveheart"])
def test_turning_it_off_forgets_the_answer(app, key, off):
    if off == "option":
        call(app, "PUT", "/api/windows-admin", {"enabled": True, "confirm": True})
    else:
        app.set_braveheart(True)
    remembered(app.home, key)
    app.admin_remembered = "2026-12-27"
    if off == "option":
        call(app, "PUT", "/api/windows-admin", {"enabled": False})
    else:
        call(app, "DELETE", "/api/braveheart")
    assert not key.values and state(app) == ""


@pytest.mark.parametrize("why", ["not elevated", "cannot delete"])
def test_turning_it_off_keeps_the_line_when_nothing_was_removed(app, key, monkeypatch, why):
    remembered(app.home, key)
    app.admin_remembered = "2026-12-27"
    if why == "not elevated":
        monkeypatch.setattr(uacwatch, "running_elevated", lambda: False)
    else:
        key.fail = {"delete"}
    app.set_braveheart(True)
    app.set_braveheart(False)
    call(app, "PUT", "/api/windows-admin", {"enabled": False})
    assert key.values and state(app) == "2026-12-27"


# ---- the page and the API ---------------------------------------------------------------------------------------------
@pytest.fixture
def app(tmp_path, monkeypatch):
    a = new_app(tmp_path)
    windows(monkeypatch)
    a.windows_admin_control = True
    yield a
    a.shutdown()


@pytest.fixture
def key(app, monkeypatch):
    k = FakeKey()
    monkeypatch.setattr(wa, "AdminStartKey", lambda: k)
    return k


def state(app):
    return api.get_state(app, None)[1]["windows_admin"]["remembered"]


def forget(app):
    return call(app, "DELETE", "/api/windows-admin/remembered")


def test_the_state_shows_the_date_without_reading_the_registry_each_time(app, key):
    assert state(app) == ""
    remembered(app.home, key)
    app.admin_remembered = wa.remembered_date(app.home, HOST, False)
    reads = key.calls.count("read")
    assert state(app) == state(app) == date.today().isoformat()
    assert key.calls.count("read") == reads


@pytest.mark.parametrize("remote", [False, True])
def test_removal_from_any_signed_in_page(app, key, monkeypatch, remote):
    remembered(app.home, key)
    app.admin_remembered = "2026-12-27"
    if remote:
        as_remote(monkeypatch)
    assert forget(app) == (200, {"remembered": ""})
    assert not key.values and state(app) == ""
    assert forget(app)[0] == 200  # gone already is fine
    assert said(rows(app.home)[-1], "remembered") == "removed"
    assert start(app.home, key, Box((False, False))) is False


def test_removal_needs_the_elevated_program(app, key, monkeypatch):
    remembered(app.home, key)
    app.admin_remembered = "2026-12-27"
    monkeypatch.setattr(uacwatch, "running_elevated", lambda: False)
    with pytest.raises(ApiError) as error:
        forget(app)
    assert error.value.status == 409 and "administrator" in error.value.message
    assert key.values and app.admin_remembered == "2026-12-27" and "delete" not in key.calls


def test_a_removal_windows_refuses_is_said_and_the_line_stays(app, key):
    remembered(app.home, key)
    app.admin_remembered = "2026-12-27"
    key.fail = {"delete"}
    with pytest.raises(ApiError) as error:
        forget(app)
    assert error.value.status == 409 and state(app) == "2026-12-27"


def test_nothing_in_the_api_can_set_it(app, key):
    path = "/api/windows-admin/remembered"
    for method in ("GET", "PUT", "POST"):
        with pytest.raises(ApiError) as error:
            call(app, method, path, {"remembered": "2026-12-27"} if method != "GET" else None)
        assert error.value.status == 405
    assert [m for m, p, _f, _n in api.ROUTES if p.pattern == path] == ["DELETE"]
    for extra in ({"remembered": True}, {"remember": True}, {"dont_ask": True}):
        with pytest.raises(ApiError) as error:
            call(app, "PUT", "/api/windows-admin", {"enabled": True, "confirm": True, **extra})
        assert error.value.status == 400
    call(app, "PUT", "/api/windows-admin", {"enabled": True, "confirm": True})
    for section in ("advanced", "ui"):
        try:
            call(app, "PUT", f"/api/{section}", {"remembered": True, "admin_remembered": "2026-12-27"})
        except ApiError:
            pass
    assert not key.values and "write" not in key.calls and state(app) == ""
    for name in ("gui.json", "config.toml"):
        (app.home / name).write_text('{"admin_remembered": "2026-12-27", "remembered": true}', encoding="utf-8")
    box = Box((False, False))
    assert not start(app.home, key, box) and box.shown == 1


@pytest.mark.parametrize("plain", [False, True])
def test_the_launcher_passes_the_binding_and_refuses_on_no(tmp_path, monkeypatch, plain):
    seen = []
    monkeypatch.setattr(launch.GuiConfig, "auth_token", lambda self: "t" * 20)
    monkeypatch.setattr(wa, "allow_network_start", lambda home, host, plain_http: seen.append((home, host, plain_http)) or False)
    with pytest.raises(launch.LaunchError):
        launch.start_instance(host=HOST, home=tmp_path / "h", plain_http=plain)
    assert seen == [(tmp_path / "h", HOST, plain)]


def test_a_remembered_start_reaches_the_page(tmp_path, monkeypatch):
    windows(monkeypatch)
    key, box, home = FakeKey(), Box(), tmp_path / "h"
    home.mkdir()
    (home / "gui.json").write_text(json.dumps({"auth_token": "t" * 20}), encoding="utf-8")
    assert start(home, key, box, "127.0.0.2", True)  # the entry, for the address used below
    monkeypatch.setattr(wa, "AdminStartKey", lambda: key)
    monkeypatch.setattr(launch, "is_loopback_host", lambda host: host != "127.0.0.2")  # "a network bind" that stays on this PC
    inst = launch.start_instance(host="127.0.0.2", home=home, plain_http=True, workspace=str(tmp_path), trust_env=False)
    try:
        assert box.shown == 1  # the first one; a second box would be the real one, which fails the test
        assert inst.app.snapshot()["windows_admin"]["remembered"] == date.today().isoformat()
    finally:
        inst.stop()


def test_the_page(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not on PATH")
    done = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "build126_admin.test.js")], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=240, cwd=str(ROOT))
    assert done.returncode == 0, (done.stdout + done.stderr)[-4000:]
