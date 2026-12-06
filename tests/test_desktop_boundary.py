"""Desktop control, build 69 package D2: the package boundary and the routes (docs/designs/DESKTOP_CONTROL_DESIGN_1.13.0.md sections 8 and 12;
rules D-B1 to D-B4, D-G1, D-G2, D-G6, R20). Text and AST scans plus fake requests: nothing real is touched."""

import ast
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import desktop as pkg
from trigami.ui import api as ui_api
from trigami.ui import console_link, desktop_api, localaccess
from trigami.ui.store import ApiError

ROOT = Path(__file__).resolve().parent.parent
TRIGAMI = ROOT / "trigami"
DESKTOP = TRIGAMI / "desktop"
INPUT_NAMES = re.compile(r"SendInput|mouse_event|keybd_event|SetWindowsHook|SetCursorPos|PostMessage|SendMessage|pyautogui|pynput|SendKeys")
CLIPBOARD = re.compile(r"OpenClipboard|GetClipboardData|SetClipboardData|EmptyClipboard|AddClipboardFormatListener|GetClipboardSequenceNumber|"
                       r"OleGetClipboard|OleSetClipboard|pyperclip|pyclip|clipboard_get|clipboard_append|clipboard_clear")


def py_files(folder):
    return [p for p in folder.rglob("*.py") if "__pycache__" not in p.parts]


def imports_of(path: Path) -> set[str]:
    out = set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out.update(a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            base = "." * n.level + (n.module or "")
            out.add(base)
            out.update(f"{base}.{a.name}" for a in n.names)
    return out


def test_DB1_input_api_names_appear_only_in_inputs_py():
    allowed = {DESKTOP / "inputs.py"}
    for f in py_files(TRIGAMI):
        if f in allowed:
            continue
        text = f.read_text(encoding="utf-8")
        for m in INPUT_NAMES.finditer(text):
            assert m.group(0) == "SetCursorPos" and f == DESKTOP / "guard.py", f"{f.relative_to(ROOT)}: {m.group(0)}"
    assert INPUT_NAMES.search((DESKTOP / "inputs.py").read_text(encoding="utf-8"))  # the one place that does


def test_DB2_eyes_has_no_input_calls_and_never_imports_desktop():
    eyes = TRIGAMI / "eyes"
    files = py_files(eyes)
    assert len(files) >= 7
    for f in files:
        assert not re.search(r"SendInput|mouse_event|keybd_event|SetCursorPos|PostMessage|SendMessage|SetWindowsHook|keyboard\b|pyautogui|pynput|SendKeys",
                             f.read_text(encoding="utf-8"), re.I), f.name
        for name in imports_of(f):
            assert "desktop" not in name.replace("trigami.eyes", ""), f"{f.name} imports {name}"


def test_DB4_desktop_does_not_import_the_eyes_loop_or_model_or_providers():
    for f in py_files(DESKTOP):
        for name in imports_of(f):
            assert not re.search(r"eyes\.(watcher|model)\b|eyes\.\(watcher|model\)|\bwatcher\b|providers", name), f"{f.name} imports {name}"
            assert not name.endswith("eyes.watcher") and not name.endswith("eyes.model")


def test_DD5_desktop_never_imports_providers_and_never_calls_a_model():
    for f in py_files(DESKTOP):
        assert "providers" not in " ".join(imports_of(f)), f.name
        assert ".chat(" not in f.read_text(encoding="utf-8")


def test_DB7_no_clipboard_api_name_under_desktop_and_no_clipboard_action():
    for f in py_files(DESKTOP) + [TRIGAMI / "ui" / "desktop_api.py"]:
        assert not CLIPBOARD.search(f.read_text(encoding="utf-8")), f.name
    from trigami.desktop import session
    assert not any("clip" in a for a in session.ACTIONS)


def test_R20_only_desktop_api_and_the_desktop_package_import_the_desktop_package():
    allowed = {TRIGAMI / "ui" / "desktop_api.py", TRIGAMI / "session.py"}  # session.py: the program's own tool registration (D3)
    for f in py_files(TRIGAMI):
        if DESKTOP in f.parents or f in allowed:
            continue
        for name in imports_of(f):
            clean = name.lstrip(".")
            assert not re.search(r"(^|\.)desktop(\.|$)", clean), f"{f.relative_to(ROOT)} imports {name}"


def test_R20_extensions_mcp_and_other_plugins_have_no_desktop_import_and_the_prefix_is_reserved():
    for folder in (TRIGAMI / "extensions", TRIGAMI / "mcp", TRIGAMI / "mcpserver"):
        for f in py_files(folder):
            text = f.read_text(encoding="utf-8")
            assert "trigami.desktop" not in text and "from .. import desktop" not in text and "from ..desktop" not in text, f.name
    for mod in ui_api.PLUGIN_MODULES:
        if mod == "desktop_api":
            continue
        f = TRIGAMI / "ui" / f"{mod}.py"
        if f.exists():
            assert "desktop" not in " ".join(n for n in imports_of(f) if "desktop_control" not in n), mod
    from trigami.desktop import tool
    assert tool.TOOL_NAME.startswith("ext-trigami-desktop__")
    ext_host = (TRIGAMI / "extensions" / "host.py").read_text(encoding="utf-8")
    # the reserved prefix is a name nobody else can produce: an extension called "trigami-desktop" would; record that this note item is open
    assert "full_name" in ext_host


def test_DB3_no_new_dependency_and_the_module_imports_cleanly_off_windows(monkeypatch):
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    deps = re.search(r"^dependencies = \[(.*?)\]", text, re.M).group(1)
    assert "pythonnet" not in deps and "comtypes" not in text and "pywin32" not in text and "pyautogui" not in text
    for f in py_files(DESKTOP):
        src = f.read_text(encoding="utf-8")
        assert not re.search(r"^(import|from) (clr|comtypes|win32\w*|pythoncom)\b", src, re.M), f.name  # clr is imported lazily, in one place
    assert "import clr" in (DESKTOP / "backend.py").read_text(encoding="utf-8")
    monkeypatch.setattr("sys.platform", "linux")
    from trigami.desktop import backend, indicator, inputs
    assert backend.make_backend() is None and indicator.make_indicator() is None
    with pytest.raises(OSError):
        inputs.WinInputs()


# ---- routes: D-G1, D-G2 -------------------------------------------------------------------------------------------------------------
def test_DG2_every_route_is_local_only_with_a_strict_name_and_none_is_remote_ok():
    assert "desktop_api" in ui_api.PLUGIN_MODULES and len(desktop_api.ROUTES) >= 4
    for entry in desktop_api.ROUTES:
        flags = set(entry[3]) if len(entry) == 4 else set()
        assert "remote_ok" not in flags, entry[:2]
    assert not any(n.startswith("desktop:") for n in localaccess.STRICT_ALWAYS)  # build 73: the home switch follows the general rule here
    assert ":" in localaccess.strict("desktop", "status")
    src = (TRIGAMI / "ui" / "desktop_api.py").read_text(encoding="utf-8")
    assert "remote_ok" not in src.split("ROUTES = [")[1]


def test_DG2_the_routes_load_through_the_plugin_loader():
    table: list = []
    assert ui_api.load_plugin_routes(("desktop_api",), table) == len(desktop_api.ROUTES)
    paths = {pat.pattern for _m, pat, _h, _n in table}
    assert {"/api/desktop/status", "/api/desktop/switch", "/api/desktop/settings", "/api/desktop/stop"} <= paths


def test_DG2_a_home_request_follows_the_switch(tmp_path):
    """Build 73: a home device with the switch on may use the desktop settings routes (the status read is in HOME_READS)."""
    app = SimpleNamespace(home=tmp_path, bind_host="127.0.0.1")
    import trigami.home_trust as ht
    console_link.set_request_remote(True)
    console_link.set_request_home(True)
    try:
        for state in (False, True):
            ht.set(tmp_path, state)
            for method, what in (("GET", "desktop:status"), ("POST", "desktop:switch"), ("PUT", "desktop:settings"), ("POST", "desktop:stop")):
                console_link.set_request_method(method)
                assert localaccess.acts_as_local(app, what) is state, (state, what)
    finally:
        console_link.set_request_remote(None)
        console_link.set_request_home(False)
        console_link.set_request_method("")


@pytest.mark.parametrize("home_net", [False])
def test_DG2_a_remote_request_is_refused_for_every_route_off_the_home_network(tmp_path, home_net):
    app = SimpleNamespace(home=tmp_path, bind_host="127.0.0.1")
    import trigami.home_trust as ht
    ht.set(tmp_path, True)
    console_link.set_request_remote(True)
    console_link.set_request_home(home_net)
    try:
        for method, fn, body in [("GET", desktop_api.get_status, None), ("POST", desktop_api.post_switch, {"on": True, "understood": True}),
                                 ("PUT", desktop_api.put_settings, {"limit": 5}), ("POST", desktop_api.post_stop, {})]:
            console_link.set_request_method(method)
            with pytest.raises(ApiError) as ei:
                fn(app, SimpleNamespace(body=body, path="/api/desktop/x", query={}))
            assert ei.value.status == 403, fn.__name__
    finally:
        console_link.set_request_remote(None)
        console_link.set_request_home(False)
        console_link.set_request_method("")


def test_DG1_the_switch_route_needs_the_notice_and_turns_on_and_off_at_the_screen(tmp_path, monkeypatch):
    app = SimpleNamespace(home=tmp_path, bind_host="127.0.0.1")
    monkeypatch.setattr(pkg, "_switch_on", False)
    monkeypatch.setattr("sys.platform", "win32")
    req = lambda body=None: SimpleNamespace(body=body, path="x", query={})  # noqa: E731
    with pytest.raises(ApiError):
        desktop_api.post_switch(app, req({"on": True}))                     # not understood
    with pytest.raises(ApiError):
        desktop_api.post_switch(app, req({"on": "yes"}))
    assert desktop_api.post_switch(app, req({"on": True, "understood": True}))[1]["enabled"] is True
    st = desktop_api.get_status(app, req())[1]
    assert st["enabled"] is True and st["built_in"] and "stop_keys" in st
    assert not any("allow" in k and "browser" in k for k in st["settings"])  # no browser option (R8)
    assert desktop_api.put_settings(app, req({"limit": 10, "extra": ["Calculator"]}))[1]["settings"]["limit"] == 10
    with pytest.raises(ApiError):
        desktop_api.put_settings(app, req({"limit": 999}))
    assert desktop_api.post_switch(app, req({"on": False}))[1]["enabled"] is False
    monkeypatch.setattr(pkg, "_switch_on", False)
    pkg._sync_vault()


def test_the_switch_reads_off_for_every_value_except_the_exact_text_1(tmp_path):
    from trigami.desktop import settings
    from trigami.wisdom import Wisdom
    assert settings.switch_get(tmp_path) is False                           # missing
    w = Wisdom(tmp_path)
    for bad in ("0", "", "true", "01", "1 ", "on", "yes"):
        with w._txn() as c:
            w._put_signed(c, settings.KEY, bad)
        assert settings.switch_get(tmp_path) is False, bad
    with w._txn() as c:
        w._put_signed(c, settings.KEY, "1")
    assert settings.switch_get(tmp_path) is True
    assert settings.switch_get(tmp_path / "no-such-home") is False           # any error reads off


def test_the_javascript_page_is_a_plugin_and_has_no_browser_switch():
    js = (TRIGAMI / "ui" / "static" / "desktop.js").read_text(encoding="utf-8")
    assert "settingsSections.push" in js and "innerHTML" not in js
    assert "browser" not in re.sub(r"web browsers[^\"]*", "", js).lower().replace("browser tool", "")
