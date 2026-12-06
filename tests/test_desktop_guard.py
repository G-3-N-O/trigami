"""Desktop control, build 69 package D2: the guard (docs/designs/DESKTOP_CONTROL_DESIGN_1.13.0.md section 5; rules D-X, D-K, D-P, R12 to R22).
Pure functions on fake windows and elements: no real screen, no real input."""

import pytest

from trigami.desktop import guard
from trigami.desktop.guard import Elem, Me, Win

from .desktop_fakes import edit, notepad, trigami_win

ME = Me(pid=1, image="trigami", integrity=0x2000, sid="S-1-5-21-me")


def win(**kw):
    return notepad(**kw)


# ---- D-X1 to D-X3 (R1): the built-in block list -----------------------------------------------------------------------------------------
ALL_IMAGES = [(g, i) for g, imgs, _c in guard.BUILT_IN_BLOCK for i in imgs]
ALL_CLASSES = [(g, c) for g, _i, cls in guard.BUILT_IN_BLOCK for c in cls]


@pytest.mark.parametrize("group,image", ALL_IMAGES)
def test_DX_every_blocked_image_is_blocked_whatever_the_class(group, image):
    assert guard.blocked(win(image=image, cls="SomethingOrdinary", title="Hello")) != ""


@pytest.mark.parametrize("group,cls", ALL_CLASSES)
def test_DX_every_blocked_class_is_blocked_whatever_the_image(group, cls):
    assert guard.blocked(win(image="renamedprogram", cls=cls, title="Hello")) != ""


def test_DX_an_unreadable_image_or_class_is_blocked_and_notepad_is_not():
    assert guard.blocked(win(image="")) != ""
    assert guard.blocked(win(cls="")) != ""
    assert guard.blocked(None) != ""
    assert guard.blocked(win()) == ""


def test_DX_the_built_in_list_is_a_tuple_and_has_the_named_groups():
    assert isinstance(guard.BUILT_IN_BLOCK, tuple) and all(isinstance(g, tuple) for g in guard.BUILT_IN_BLOCK)
    names = " | ".join(g[0] for g in guard.BUILT_IN_BLOCK)
    for word in ("shell", "Explorer", "system tool", "remote desktop", "code editor", "browser", "password manager", "permission"):
        assert word in names
    images = {i for _g, imgs, _c in guard.BUILT_IN_BLOCK for i in imgs}
    assert {"cmd", "powershell", "explorer", "taskmgr", "regedit", "mstsc", "code", "chrome", "1password", "consent"} <= images


def test_DX_the_users_extra_list_adds_and_never_removes():
    from trigami.eyes.privacy import DenyList
    extra = DenyList(["calculator"])
    assert guard.blocked(win(image="calculator", title="Calculator"), extra) != ""
    assert guard.blocked(win(image="cmd"), DenyList([])) != ""  # an empty extra list changes nothing
    assert guard.blocked(win(image="cmd"), extra) != ""
    before = guard.BUILT_IN_BLOCK
    from trigami.desktop import settings
    assert not hasattr(settings, "BUILT_IN_BLOCK")
    assert guard.BUILT_IN_BLOCK is before


# ---- R17, R18 ------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("image", ["msdt", "hh", "msiexec", "regsvr32", "winstore.app"])
def test_R17_more_programs_are_blocked(image):
    assert guard.blocked(win(image=image)) != ""


def test_R17_the_office_vba_editor_class_is_blocked():
    assert guard.blocked(win(image="excel", cls="wndclass_desked_gsk")) != ""


def test_R18_chrome_widget_class_is_blocked_whatever_the_image():
    assert guard.blocked(win(image="someelectronapp", cls="Chrome_WidgetWin_1")) != ""


def test_R17_elevation_compares_integrity_level_and_user():
    ok = win()
    assert guard.elevation(ok, ME).ok
    assert not guard.elevation(win(elevated=True), ME).ok
    assert not guard.elevation(win(elevated=None), ME).ok
    assert not guard.elevation(win(integrity=0x3000), ME).ok          # higher integrity
    assert not guard.elevation(win(integrity=None), ME).ok            # unreadable
    assert not guard.elevation(win(sid="S-1-5-18"), ME).ok           # another user
    assert not guard.elevation(win(sid=None), ME).ok
    assert not guard.elevation(ok, Me(integrity=None, sid="x")).ok


# ---- D-X4 (R2): file dialogs -----------------------------------------------------------------------------------------------------------
def test_DX4_a_dialog_with_a_shell_view_is_a_file_dialog_and_a_message_box_is_not():
    fd = win(image="notepad", cls="#32770", child_classes=("SHELLDLL_DefView", "Edit"), owner=10)
    mb = win(image="notepad", cls="#32770", child_classes=("Static", "Button"))
    assert guard.is_file_dialog(fd) and guard.blocked(fd) != ""
    assert not guard.is_file_dialog(mb) and guard.blocked(mb) == ""
    owned = win(image="word", cls="NUIDialog", owner=10, child_classes=("DirectUIHWND",))
    assert guard.is_file_dialog(owned)


def test_DX4_a_modal_file_dialog_of_the_same_program_makes_events_to_the_owner_refused():
    owner = win(hwnd=10)
    dlg = win(hwnd=11, pid=owner.pid, cls="#32770", child_classes=("SHELLDLL_DefView",), owner=10, rect=(5000, 5000, 5100, 5100))
    chk = guard.check_target(owner, all_windows=[owner, dlg], foreground=owner, me=ME)
    assert not chk.ok and "file window" in chk.reason.lower()


# ---- D-X5 (R7) -----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("w", [win(image="consent", cls="Credential Dialog Xaml Host"), win(image="credentialuibroker"), win(image="logonui"),
                               win(title="Windows Security - sign in to continue"), win(title="Do you want to allow this app to make changes to your device?"),
                               win(image="consent", cls="#32770")])
def test_DX5_permission_and_credential_windows_are_blocked_and_end_the_session(w):
    assert guard.blocked(w) != ""
    assert guard.session_ending_block(w)
    w.hwnd, w.rect = 77, (0, 0, 100, 100)
    t = win(rect=(0, 0, 100, 100))
    chk = guard.check_target(t, all_windows=[t, w], foreground=t, me=ME)
    assert not chk.ok and chk.ends_session


def test_DX5_a_blocked_foreground_overlap_owner_or_click_point_each_blocks_the_target():
    t = win(hwnd=10, rect=(0, 0, 100, 100))
    cmd = win(hwnd=20, image="cmd", cls="ConsoleWindowClass", rect=(50, 50, 200, 200))
    far = win(hwnd=21, image="cmd", cls="ConsoleWindowClass", rect=(500, 500, 600, 600))
    assert not guard.check_target(t, all_windows=[t, cmd], foreground=t, me=ME).ok           # overlap
    assert guard.check_target(t, all_windows=[t, far], foreground=t, me=ME).ok               # no overlap
    assert not guard.check_target(t, all_windows=[t, far], foreground=cmd, me=ME).ok         # foreground
    assert not guard.check_target(t, all_windows=[t, far], foreground=t, at_point=cmd, me=ME).ok  # under the click point
    child = win(hwnd=11, owner=20, rect=(0, 0, 10, 10))
    assert not guard.check_target(child, all_windows=[child, t, cmd], foreground=t, me=ME).ok  # blocked owner
    assert not guard.check_target(child, all_windows=[child, t], foreground=t, me=ME).ok       # unreadable owner fails closed


def test_DW2_trigami_itself_and_its_helper_processes_are_never_acted_on():
    assert guard.blocked(trigami_win()) != ""
    assert guard.blocked(win(title="Trigami - Settings")) != ""
    assert guard.blocked(win(image="helper", pid=7, trigami_child=True)) != ""


def test_R14c_a_program_started_after_the_session_began_needs_a_new_card():
    late = win(created=2000.0)
    chk = guard.check_target(late, all_windows=[late], foreground=late, me=ME, session_start=1000.0)
    assert not chk.ok and chk.late
    assert guard.check_target(late, all_windows=[late], foreground=late, me=ME, session_start=1000.0, approved_late={late.hwnd}).ok
    unread = win(created=0.0)
    assert not guard.check_target(unread, all_windows=[unread], foreground=unread, me=ME, session_start=1000.0).ok


# ---- typing: D-P1, D-P2, R9, R22 ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kw", [dict(is_password=True), dict(is_password=None), dict(name="Password"), dict(automation_id="txtPIN"), dict(name="Card number"),
                                dict(name="One-time code"), dict(name="CVV"), dict(has_value=False), dict(read_only=True), dict(enabled=False)])
def test_DP1_typing_into_a_password_like_or_unprovable_box_is_refused(kw):
    assert not guard.element_ok_for_typing(edit(**kw)).ok


@pytest.mark.parametrize("role,ok", [("Edit", True), ("Document", True), ("ComboBox", False), ("Button", False), ("Pane", False)])
def test_R22_typing_needs_a_value_pattern_and_edit_or_document(role, ok):
    assert guard.element_ok_for_typing(edit(role=role)).ok is ok


def test_R9_focus_must_be_the_approved_element_and_the_window_must_pass():
    w = win()
    a = edit()
    kw = dict(all_windows=[w], foreground=w, me=ME)
    assert guard.focus_ok(a, edit(), w, **kw).ok
    assert not guard.focus_ok(a, edit(runtime_id=(9, 9)), w, **kw).ok     # another element
    assert not guard.focus_ok(a, edit(has_focus=False), w, **kw).ok
    assert not guard.focus_ok(a, None, w, **kw).ok                        # failed read
    assert not guard.focus_ok(a, edit(read_only=True), w, **kw).ok
    assert not guard.focus_ok(a, edit(is_password=True), w, **kw).ok
    cmd = win(image="cmd")
    assert not guard.focus_ok(a, edit(), cmd, all_windows=[cmd], foreground=cmd, me=ME).ok


def test_R14a_links_are_not_clicked():
    assert not guard.click_ok(edit(role="Hyperlink", name="Click here")).ok
    assert not guard.click_ok(edit(role="Text", name="https://example.org/x")).ok
    assert guard.click_ok(edit(role="Button", name="Save")).ok
    assert not guard.click_ok(None).ok


# ---- text: R14b, R15, D-P3 -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["ftp://example.org", "file:///c:/x", "javascript:alert(1)", "shell:startup", "ms-msdt:/id", "mailto:a@b.c", "\\\\host\\share",
                                  "see HTTP://ok.org and ftp://bad.org", "search-ms:query=x", "vbscript:x"])
def test_R14b_dangerous_addresses_are_not_typed(text):
    assert not guard.check_text(text).ok


@pytest.mark.parametrize("text", ["https://example.org/a?b=1", "http://example.org", "Note: this is fine", "Dear Max, call me: 555", "C:\\notes\\a.txt"])
def test_R14b_plain_text_and_http_addresses_are_typed(text):
    assert guard.check_text(text).ok


@pytest.mark.parametrize("ch", ["\u0000", "\u001f", "\u007f", "\u009f", "\u202e", "\u200b", "\ufeff", "\u2066", "\n", "\t"])
def test_R15_control_bidi_and_zero_width_characters_are_refused(ch):
    assert not guard.check_text(f"ab{ch}cd").ok


def test_R15_the_card_shows_escapes_and_length_is_capped():
    assert guard.escape_text("a\u202eb\u200bc") == "a\\u202eb\\u200bc"
    assert guard.escape_text("plain text.") == "plain text."
    assert not guard.check_text("x" * 201).ok and guard.check_text("x" * 200).ok
    assert not guard.check_text("").ok and not guard.check_text(None).ok


def test_DP3_a_registered_secret_is_refused():
    assert not guard.check_text("my secret hunter22", lambda t: t.replace("hunter22", "[x]")).ok
    assert guard.check_text("fine", lambda t: t).ok


# ---- keys: D-K1, D-K2, D-P4, R12, R16 --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("spec", ["Enter", "Tab", "Escape", "Backspace", "Delete", "Home", "End", "PageUp", "PageDown", "Up", "Down", "Left", "Right", "F1", "F12",
                                  "a", "z", "5", ".", "Space", "Ctrl+A", "Ctrl+Z", "Ctrl+Y", "Ctrl+S", "Ctrl+F", "Ctrl+P", "Ctrl+N", "Ctrl+O", "Alt+F4",
                                  "Shift+Tab", "Shift+Left", "Ctrl+Right"])
def test_DK1_each_listed_key_and_chord_is_accepted(spec):
    keys, why = guard.parse_keys(spec)
    assert keys is not None, why


@pytest.mark.parametrize("spec", ["Win", "Win+R", "Windows+E", "Ctrl+Alt+Delete", "Ctrl+Alt+Del", "Ctrl+Shift+Esc", "Alt+Tab", "Ctrl+Esc", "Ctrl+C", "Ctrl+X",
                                  "Ctrl+V", "Ctrl+Insert", "Shift+Insert", "Shift+Delete", "Ctrl+Shift+V", "Alt+F1", "Alt+Space", "PrintScreen", "Alt+Left",
                                  "VK_LAUNCH_MAIL", "Launch_App1", "Browser_Back", "Browser_Home", "Apps", "Menu", "Media_Play_Pause", "Volume_Up",
                                  "Sleep", "Insert", "Ctrl+Alt+Left", "", "Ctrl+", "NoSuchKey"])
def test_DK1_R16_every_refused_key_is_refused(spec):
    keys, why = guard.parse_keys(spec)
    assert keys is None and why


def test_R12_keys_that_type_are_marked():
    for spec, typed in (("a", True), ("Backspace", True), ("Delete", True), ("Space", True), (".", True), ("Enter", False), ("Tab", False),
                        ("Left", False), ("Ctrl+S", False), ("F5", False)):
        keys, _ = guard.parse_keys(spec)
        assert keys.types_char is typed, spec
