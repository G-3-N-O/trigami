"""Build 83: dist/latest.json writer (packaging/build.py) and the run-gui.ps1 pause handshake. No build is run."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HAVE_UPDATE = (ROOT / "trigami" / "update.py").is_file()


@pytest.fixture(scope="module")
def build():
    spec = importlib.util.spec_from_file_location("trigami_packaging_build83", ROOT / "packaging" / "build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def parser(monkeypatch):
    """The real trigami.update when it exists; otherwise a minimal stand-in so the writer itself can still be tested."""
    if HAVE_UPDATE:
        return None
    fake = types.ModuleType("trigami.update")
    fake.PRODUCTION_URL = "https://trigami.dev/update/latest.json"
    fake.parse_manifest = lambda data, **kw: json.loads(data)
    monkeypatch.setitem(sys.modules, "trigami.update", fake)
    return fake


@pytest.fixture
def installer(tmp_path):
    p = tmp_path / "Trigami-Setup-1.19.0.exe"
    p.write_bytes(b"fake installer bytes" * 100)
    return p


def test_fields_hash_and_notes(build, parser, installer, tmp_path):
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "1.19.0.txt").write_bytes("New: one\r\n- two \u00e9\r\n".encode("utf-8"))
    out = tmp_path / "dist" / "latest.json"
    data = build.write_latest_json(installer, "1.19.0", "83", "2026-11-20", notes, out)
    raw = out.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    on_disk = json.loads(raw.decode("utf-8"))
    assert on_disk == data
    assert list(on_disk) == sorted(on_disk)  # sorted keys
    assert on_disk["version"] == "1.19.0" and on_disk["build"] == "83" and on_disk["date"] == "2026-11-20"
    assert on_disk["url"] == "https://trigami.dev/download/Trigami-Setup-1.19.0.exe"
    assert on_disk["sha256"] == hashlib.sha256(installer.read_bytes()).hexdigest()
    assert on_disk["size"] == installer.stat().st_size
    assert on_disk["min_version"] == "1.19.0" == build.MIN_UPDATE_VERSION
    assert on_disk["notes"] == "New: one\n- two \u00e9\n"
    assert '  "build"' in raw.decode("utf-8")  # indent 2


def test_missing_notes_warns_and_is_empty(build, parser, installer, tmp_path):
    out = tmp_path / "latest.json"
    data = build.write_latest_json(installer, "1.19.0", "83", "2026-11-20", tmp_path / "nonotes", out)
    assert data["notes"] == ""
    assert json.loads(out.read_text(encoding="utf-8"))["notes"] == ""


def test_missing_notes_warning_text(build, parser, installer, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(build, "log", seen.append)
    build.write_latest_json(installer, "1.19.0", "83", "2026-11-20", tmp_path / "nonotes", tmp_path / "x.json")
    assert any("WARNING" in m and "1.19.0.txt" in m for m in seen)


@pytest.mark.parametrize("bad", ["1.19.0/../x", "1.19.0?a=b", "1.19", "1.19.0 ", "v1.19.0", "1.19.0%2e", "1.19.0" + chr(92) + "x"])
def test_url_unsafe_version_refused(build, parser, installer, tmp_path, bad):
    out = tmp_path / "latest.json"
    with pytest.raises(ValueError):
        build.write_latest_json(installer, bad, "83", "2026-11-20", tmp_path, out)
    assert not out.exists()


@pytest.mark.skipif(not HAVE_UPDATE, reason="trigami/update.py does not exist yet (worker W1); the real parser check is skipped")
def test_output_parses_with_real_parser(build, installer, tmp_path):
    from trigami import update
    out = tmp_path / "latest.json"
    build.write_latest_json(installer, "1.19.0", "83", "2026-11-20", tmp_path, out)
    m = update.parse_manifest(out.read_bytes(), test_mode=False, manifest_url=update.PRODUCTION_URL)
    assert m.version == "1.19.0" and m.size == installer.stat().st_size


def test_invalid_manifest_fails_the_writer(build, parser, installer, tmp_path, monkeypatch):
    """The re-parse is a real gate: if the parser rejects the manifest, nothing is written."""
    import trigami.update as upd  # real or the stand-in
    def reject(data, **kw):
        raise ValueError("bad manifest")
    monkeypatch.setattr(upd, "parse_manifest", reject)
    out = tmp_path / "latest.json"
    with pytest.raises(ValueError):
        build.write_latest_json(installer, "1.19.0", "83", "2026-11-20", tmp_path, out)
    assert not out.exists()


def test_release_date_reader(build):
    assert build.read_release_date() == __import__("trigami.brand", fromlist=["x"]).RELEASE_DATE


PS1 = ROOT / "packaging" / "lab" / "run-gui.ps1"
NEEDS_LAB = pytest.mark.skipif(not PS1.exists(), reason="packaging/lab is not in the public export")


@NEEDS_LAB
def test_run_gui_has_pause_handshake():
    text = PS1.read_text(encoding="utf-8")
    for needle in ("TRIGAMI_SUPERVISOR_PAUSE", "gui-update.pause", "paused for an update", "1200", "$PauseFile"):
        assert needle in text, needle
    for old in ("KillOnClose", "run-gui.stop", "BackoffSeconds", "taskkill.exe"):  # the rest is unchanged
        assert old in text, old


@NEEDS_LAB
@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell parser check is Windows only")
def test_run_gui_parses():
    cmd = ("$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile($env:PS1_FILE,[ref]$t,[ref]$e);"
           "if($e){$e|Out-String;exit 1}")
    import os
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True, text=True,
                       timeout=60, env=dict(os.environ, PS1_FILE=str(PS1)), creationflags=subprocess.CREATE_NO_WINDOW)
    assert r.returncode == 0, r.stdout + r.stderr
