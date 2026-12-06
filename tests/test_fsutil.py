"""fsutil.write_atomic and read_json replace hand-written copies. Each old function is frozen below (copied from git HEAD before the
change) and compared with the live one in temp folders: bytes written, temp files left, errors, return values, permission calls."""

import json
import os
import threading
import time
import uuid
from pathlib import Path
from unittest import mock

import pytest

from trigami import abilities, autostart, catalog, fallback, fsutil, integrity, sandbox, toolfolders, tuning
from trigami.mcp import store as mcp_store
from trigami.share import store as share_store
from trigami.ui import store as ui_store


# ---- the old copies, frozen -------------------------------------------------------------------------------------
def old_a(path: Path, text: str) -> None:  # mcp/store._write, remote/store._write_file, share/store._write
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def old_b(path: Path, text: str) -> None:  # ui/store.atomic_write_text
    ui_store.ensure_private_dir(path.parent)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        ui_store.write_private_text(tmp, text)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def old_c(path: Path, text: str) -> None:  # fallback._write_atomic
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def old_text_write(path: Path, text: str, tmp_name: str) -> None:
    """tmp.write_text(...) then os.replace, no cleanup: catalog, integrity, sandbox, abilities, toolfolders, tuning, extensions,
    modelbroker, clip and eyes config, remote scratch, desktop settings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(tmp_name)
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def old_catalog_write_json(path, data):
    old_text_write(path, json.dumps(data, indent=1, sort_keys=True), path.name + f".{uuid.uuid4().hex[:8]}.tmp")


def old_integrity_save(path, version, files, build=""):
    try:
        old_text_write(path, json.dumps({"schema": integrity.SCHEMA, "version": version, "build": build, "files": files},
                                        indent=0, sort_keys=True), f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        return True
    except OSError:
        return False


def listing(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*"))


# ---- byte-for-byte, no temp left ---------------------------------------------------------------------------------
TEXTS = ["plain", "line one\nline two\n", "unicode: café ☃", "", "carriage\r\nreturn", "x" * 100000]


@pytest.mark.parametrize("text", TEXTS)
@pytest.mark.parametrize("new", [mcp_store._write, share_store._write], ids=["mcp", "share"])
def test_exact_copies_match_old_a(tmp_path, new, text):
    old_f, new_f = tmp_path / "old" / "d" / "f.json", tmp_path / "new" / "d" / "f.json"
    old_a(old_f, text)
    new(new_f, text)
    assert old_f.read_bytes() == new_f.read_bytes()
    assert listing(old_f.parent) == listing(new_f.parent) == ["f.json"]


@pytest.mark.parametrize("text", TEXTS)
def test_ui_store_matches_old_b(tmp_path, text):
    old_f, new_f = tmp_path / "old" / "d" / "f.json", tmp_path / "new" / "d" / "f.json"
    old_b(old_f, text)
    ui_store.atomic_write_text(new_f, text)
    assert old_f.read_bytes() == new_f.read_bytes()
    assert listing(old_f.parent) == listing(new_f.parent) == ["f.json"]


@pytest.mark.parametrize("text", TEXTS)
def test_fallback_matches_old_c_including_line_endings(tmp_path, text):
    old_f, new_f = tmp_path / "old" / "f.json", tmp_path / "new" / "f.json"
    old_c(old_f, text)
    fallback._write_atomic(new_f, text)
    assert old_f.read_bytes() == new_f.read_bytes()  # newline translation on Windows is part of the bytes
    assert listing(old_f.parent) == listing(new_f.parent) == ["f.json"]


def test_overwrite_replaces_the_old_content(tmp_path):
    f = tmp_path / "f.json"
    fsutil.write_atomic(f, "first")
    fsutil.write_atomic(f, "second")
    assert f.read_text() == "second"
    assert listing(tmp_path) == ["f.json"]


def test_autostart_write_json_matches_old(tmp_path):
    data = {"mode": "window", "args": ["--x", "café"]}
    old_f, new_f = tmp_path / "old" / "a.json", tmp_path / "new" / "a.json"
    old_f.parent.mkdir(parents=True)
    old_b(old_f, json.dumps(data, indent=2))  # old: mkdir, then ui/store.atomic_write_text
    autostart._write_json(new_f, data)
    assert old_f.read_bytes() == new_f.read_bytes()


def test_catalog_write_json_matches_old(tmp_path):
    data = {"keys": [{"b": 2, "a": 1}], "z": "café"}
    old_f, new_f = tmp_path / "old" / "c.json", tmp_path / "new" / "c.json"
    old_catalog_write_json(old_f, data)
    catalog._write_json(new_f, data)
    assert old_f.read_bytes() == new_f.read_bytes()
    assert listing(new_f.parent) == ["c.json"]


def test_integrity_save_matches_old_and_returns_the_same(tmp_path):
    files = {"a.py": "1" * 64, "sub/b.py": "2" * 64}
    old_f, new_f = tmp_path / "old" / "m.json", tmp_path / "new" / "m.json"
    assert old_integrity_save(old_f, "1.2", files, "9") is True
    assert integrity._save(new_f, "1.2", files, "9") is True
    assert old_f.read_bytes() == new_f.read_bytes()
    assert listing(new_f.parent) == ["m.json"]


def test_integrity_save_returns_false_when_the_folder_cannot_be_made(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a folder")
    assert old_integrity_save(blocker / "m.json", "1", {}) is False
    assert integrity._save(blocker / "m.json", "1", {}) is False


def test_integrity_save_returns_false_when_the_swap_fails(tmp_path):
    with mock.patch("os.replace", side_effect=OSError("read-only")):
        assert old_integrity_save(tmp_path / "o" / "m.json", "1", {}) is False
        assert integrity._save(tmp_path / "n" / "m.json", "1", {}) is False
    assert listing(tmp_path / "n") == []  # the new one cleans up its temp file; the old one left one behind


def test_sandbox_grants_match_old(tmp_path):
    data = {"version": 2, "projects": {"k": {"sid": "S-1-5-5-1-2", "pids": [], "denied": [], "paths": {}}}}
    new_home, old_home = tmp_path / "new", tmp_path / "old"
    sandbox._save_grants(new_home, data)
    p = sandbox._grants_path(old_home)
    old_text_write(p, json.dumps(data, indent=1), p.name + ".tmp")
    rel = sandbox._grants_path(new_home).relative_to(new_home)
    assert (old_home / rel).read_bytes() == (new_home / rel).read_bytes()
    assert sandbox._load_grants(new_home) == data
    assert sandbox._load_grants(tmp_path / "none") == {"version": 2, "projects": {}}


def test_abilities_write_matches_old_and_swallows_errors(tmp_path):
    data = {"model-x": {"vision": True}}
    abilities._write(tmp_path / "new", data)
    p = abilities._path(tmp_path / "old")
    old_text_write(p, json.dumps(data, indent=2), p.name + ".tmp-1")
    assert (tmp_path / "old" / abilities.FILE).read_bytes() == (tmp_path / "new" / abilities.FILE).read_bytes()
    assert abilities._read(tmp_path / "new") == data
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    abilities._write(blocker, data)  # swallowed, like before


def test_toolfolders_save_matches_old(tmp_path):
    data = {"version": 1, "discovered": True, "folders": [], "removed": []}
    assert toolfolders.save(tmp_path / "new", data) is True
    old_text_write(tmp_path / "old" / toolfolders.FILE_NAME, json.dumps(data, indent=2), "x.tmp")
    assert (tmp_path / "old" / toolfolders.FILE_NAME).read_bytes() == (tmp_path / "new" / toolfolders.FILE_NAME).read_bytes()
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    assert toolfolders.save(blocker, data) is False


def test_tuning_cache_matches_old(tmp_path):
    recs = [{"model": "m", "n": 1}]
    tuning._write_cache(tmp_path / "new", recs)
    p = tuning._cache_path(tmp_path / "old")
    old_text_write(p, json.dumps({"version": 1, "records": recs}, indent=1), p.name + ".tmp")
    assert p.read_bytes() == tuning._cache_path(tmp_path / "new").read_bytes()
    assert tuning._read_cache(tmp_path / "new") == recs
    assert tuning._read_cache(tmp_path / "missing") == []


def test_mcp_store_reads_odd_files_as_empty(tmp_path):
    s = mcp_store.McpStore(tmp_path)
    empty = {"servers": {}, "allow": {}, "disabled_tools": {}}
    assert s._load() == empty
    s.path.parent.mkdir(parents=True, exist_ok=True)
    for bad in ("not json", "[1, 2]", ""):
        s.path.write_text(bad, encoding="utf-8")
        assert s._load() == empty


# ---- permission and swap calls ----------------------------------------------------------------------------------
def _calls(fn, path, text):
    real_mkdir = Path.mkdir
    with mock.patch("os.open", wraps=os.open) as o, mock.patch("os.replace", wraps=os.replace) as r, \
            mock.patch.object(Path, "mkdir", autospec=True, side_effect=real_mkdir) as m:
        fn(path, text)
    return ([c.args[2] for c in o.call_args_list], [Path(c.args[1]).name for c in r.call_args_list],
            [c.kwargs.get("mode") for c in m.call_args_list])


def test_owner_only_file_mode_and_private_folder_mode_are_requested_as_before(tmp_path):
    new_modes, new_swaps, new_mk = _calls(ui_store.atomic_write_text, tmp_path / "n" / "f.json", "x")
    old_modes, old_swaps, old_mk = _calls(old_b, tmp_path / "o" / "f.json", "x")
    assert new_modes == old_modes == [0o600]
    assert new_swaps == old_swaps == ["f.json"]
    assert new_mk == old_mk == [0o700]


def test_plain_sites_ask_for_owner_only_and_a_normal_folder(tmp_path):
    new_modes, _s, new_mk = _calls(mcp_store._write, tmp_path / "n" / "f", "x")
    old_modes, _s, old_mk = _calls(old_a, tmp_path / "o" / "f", "x")
    assert new_modes == old_modes == [0o600]
    assert new_mk == old_mk == [None]


def test_write_text_sites_do_not_touch_os_open(tmp_path):
    with mock.patch("os.open", wraps=os.open) as o:
        catalog._write_json(tmp_path / "c.json", {})
        integrity._save(tmp_path / "m.json", "1", {})
    assert o.call_count == 0  # Path.write_text never used os.open; the system default mode is kept


# ---- errors ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("old, new", [(old_a, mcp_store._write), (old_c, fallback._write_atomic)])
def test_folder_cannot_be_made_raises_the_same_error(tmp_path, old, new):
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    with pytest.raises(OSError) as e_old:
        old(blocker / "sub" / "f.json", "x")
    with pytest.raises(OSError) as e_new:
        new(blocker / "sub" / "f.json", "x")
    assert type(e_old.value) is type(e_new.value)


def test_ui_store_swallows_the_folder_error_then_fails_at_the_file_like_before(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    with pytest.raises(OSError) as e_old:
        old_b(blocker / "sub" / "f.json", "x")
    with pytest.raises(OSError) as e_new:
        ui_store.atomic_write_text(blocker / "sub" / "f.json", "x")
    assert type(e_old.value) is type(e_new.value)


@pytest.mark.parametrize("old, new", [(old_a, mcp_store._write), (old_b, ui_store.atomic_write_text), (old_c, fallback._write_atomic)])
def test_failed_swap_raises_and_leaves_no_temp(tmp_path, old, new):
    for name, fn in (("o", old), ("n", new)):
        with mock.patch("os.replace", side_effect=OSError("denied")):
            with pytest.raises(OSError):
                fn(tmp_path / name / "f.json", "x")
        assert listing(tmp_path / name) == []


def test_fallback_retries_a_blocked_swap_five_times_then_raises(tmp_path):
    for n, fn in enumerate((old_c, fallback._write_atomic)):
        with mock.patch("os.replace", side_effect=PermissionError("in use")) as r, mock.patch("time.sleep") as s:
            with pytest.raises(PermissionError):
                fn(tmp_path / str(n) / "f.json", "x")
        assert r.call_count == 5 and s.call_count == 4


def test_fallback_succeeds_when_the_swap_unblocks(tmp_path):
    real = os.replace
    state = {"n": 0}

    def flaky(a, b):
        state["n"] += 1
        if state["n"] < 3:
            raise PermissionError("in use")
        return real(a, b)

    with mock.patch("os.replace", side_effect=flaky), mock.patch("time.sleep"):
        fallback._write_atomic(tmp_path / "f.json", "ok")
    assert (tmp_path / "f.json").read_text() == "ok" and state["n"] == 3


def test_other_oserror_on_swap_is_not_retried(tmp_path):
    with mock.patch("os.replace", side_effect=OSError("disk")) as r, mock.patch("time.sleep"):
        with pytest.raises(OSError):
            fallback._write_atomic(tmp_path / "f.json", "x")
    assert r.call_count == 1


# ---- read_json ------------------------------------------------------------------------------------------------------
def test_read_json_returns_default_for_every_kind_of_trouble(tmp_path):
    f = tmp_path / "f.json"
    assert fsutil.read_json(f, "d") == "d"  # missing
    f.write_text("{not json", encoding="utf-8")
    assert fsutil.read_json(f, "d") == "d"
    f.write_bytes(b"\xff\xfe\x00bad")  # not UTF-8
    assert fsutil.read_json(f, "d") == "d"
    f.write_text("[1]", encoding="utf-8")
    assert fsutil.read_json(f, "d", expect=dict) == "d"
    assert fsutil.read_json(f, "d", expect=(dict, list)) == [1]
    assert fsutil.read_json(f) == [1]
    assert fsutil.read_json(tmp_path, "d") == "d"  # a folder
    f.write_text("{}" + " " * 100, encoding="utf-8")
    assert fsutil.read_json(f, "d", max_bytes=10) == "d"
    assert fsutil.read_json(f, "d", max_bytes=1000) == {}


def test_share_and_catalog_readers_behave_as_before(tmp_path):
    f = tmp_path / "f.json"
    assert share_store._read(f) == {}
    f.write_text("[1]")
    assert share_store._read(f) == {}
    f.write_text('{"a": 1}')
    assert share_store._read(f) == {"a": 1}
    assert catalog._read_json(f) == {"a": 1}
    assert catalog._read_json(f, cap=2) is None
    f.write_text("[1]")
    assert catalog._read_json(f) == [1]  # any type, as before
    assert catalog._read_json(tmp_path / "missing") is None
