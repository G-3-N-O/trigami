"""Desktop control: the guard (design note docs/designs/DESKTOP_CONTROL_DESIGN_1.13.0.md, section 5 and rules D-X, D-K, D-P, R12 to R22).

Pure functions and constants. Nothing here touches the screen: every check works on plain `Win` / `Elem` values that a back end fills
in, so the tests use fakes. Every check fails closed: a value that could not be read counts as a match.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from ..eyes import privacy as _privacy

# ---- the built-in block list (a constant: no setting, route, file, extension, model or Braveheart can change it) ----------------------
_GROUPS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("a command window or shell",
     ("cmd", "powershell", "powershell_ise", "pwsh", "windowsterminal", "wt", "conhost", "openconsole", "wsl", "wslhost", "wslg", "bash", "sh",
      "zsh", "ssh", "scp", "sftp", "putty", "plink", "kitty", "mintty", "alacritty", "wezterm", "git-bash",
      # build 69 (D4): programs that run code or commands for you
      "python", "pythonw", "idle", "wish", "wish86", "wish86t", "git-gui", "gitk", "conemu", "conemu64", "conemuc", "conemuc64", "cmder",
      "mobaxterm", "securecrt", "securefx", "winscp", "totalcmd", "totalcmd64", "vbe6", "vbe7"),
     ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow", "mintty", "PuTTY", "VirtualConsoleClass", "TMobaXtermForm",
      "TTOTAL_CMD")),
    ("File Explorer, the desktop, the taskbar or the Run box",
     ("explorer", "searchhost", "startmenuexperiencehost", "shellexperiencehost"),
     ("CabinetWClass", "ExploreWClass", "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")),
    ("a system tool",
     ("taskmgr", "regedit", "regedt32", "mmc", "services", "eventvwr", "compmgmt", "diskmgmt", "secpol", "gpedit", "msconfig", "perfmon", "resmon",
      "control", "systemsettings", "netplwiz", "lusrmgr", "wscript", "cscript", "mshta", "rundll32", "msdt", "hh", "msiexec", "regsvr32", "winstore.app"),
     ("TaskManagerWindow", "RegEdit_RegEdit", "wndclass_desked_gsk")),
    ("a remote desktop or virtual machine window",
     ("mstsc", "msra", "quickassist", "vmconnect", "vmms", "vmwp", "vmware", "vmware-vmx", "vmplayer", "vmware-view", "virtualbox", "virtualboxvm",
      "vboxsvc", "qemu-system-x86_64", "parsecd", "anydesk", "teamviewer", "rustdesk", "chromeremotedesktop", "moonlight", "sunshine", "rdpclip"),
     ("TscShellContainerClass", "UIContainerClass")),
    ("a code editor",
     ("code", "code - insiders", "cursor", "windsurf", "zed", "devenv", "rider64", "idea64", "pycharm64", "webstorm64", "clion64", "goland64",
      "rubymine64", "phpstorm64", "datagrip64", "androidstudio64", "studio64", "eclipse", "sublime_text", "notepad++", "atom", "vim", "gvim",
      "nvim-qt", "emacs", "xcode"),
     ()),
    ("a web browser (use the browser tool for the web)",
     ("chrome", "msedge", "msedgewebview2", "firefox", "brave", "opera", "vivaldi", "iexplore", "arc", "tor"),
     ("Chrome_WidgetWin_1", "Chrome_RenderWidgetHostHWND", "MozillaWindowClass")),
    ("a password manager", tuple(sorted(_privacy.PRIVATE_PROCESSES)), ()),
    ("a sign-in, permission or security window",
     ("consent", "credentialuibroker", "credentialenrollmentmanager", "logonui", "lockapp", "securityhealthsystray", "securityhealthhost", "smartscreen",
      "credwiz", "keymgr", "windowssecurity", "fodhelper", "wsreset", "useraccountcontrolsettings", "ngc"),
     ("Credential Dialog Xaml Host",)),
)
_SECURITY_GROUP = "a sign-in, permission or security window"
BUILT_IN_BLOCK = tuple((name, images, classes) for name, images, classes in _GROUPS)  # a tuple of tuples: nothing can be edited in place
_IMAGES = {i.lower(): n for n, imgs, _c in BUILT_IN_BLOCK for i in imgs}
_CLASSES = {c.lower(): n for n, _i, cls in BUILT_IN_BLOCK for c in cls}
_SECURITY_IMAGES = frozenset(i.lower() for n, imgs, _c in BUILT_IN_BLOCK if n == _SECURITY_GROUP for i in imgs)
TRIGAMI_TITLE = re.compile(r"^\s*trigami\b", re.I)
PERMISSION_TITLE_RE = re.compile(
    r"allow or deny|wants to access|permission request|do you want to allow|make changes to your device|protected your pc|unrecognized app|"
    r"user account control|credentials|windows security|sign in to continue|verify it'?s you|windows hello", re.I)
FILE_DIALOG_CHILDREN = frozenset({"shelldll_defview", "directuihwnd", "duiviewwndclassname", "shelltabwindowclass"})
DIALOG_CLASS = "#32770"

MAX_TEXT = 200


@dataclass
class Win:
    """What a back end knows about one top-level window. A field it could not read stays at its unreadable default."""
    hwnd: int
    pid: int = 0
    image: str = ""            # lowercase file name without .exe; "" when unreadable
    image_path: str = ""       # full path; "" when unreadable
    cls: str = ""              # window class; "" when unreadable
    title: str = ""
    rect: tuple = (0, 0, 0, 0)
    owner: int = 0             # GW_OWNER, 0 when none
    visible: bool = True
    cloaked: bool = False
    created: float = 0.0       # process start, seconds since the epoch (0 when unreadable)
    integrity: int | None = None
    sid: str | None = None
    elevated: bool | None = None
    child_classes: tuple = ()  # window classes of the descendants
    trigami_child: bool = False  # a process Trigami itself started, or Trigami itself


@dataclass
class Elem:
    id: str = ""
    role: str = ""             # "Edit", "Button", "Hyperlink" ...
    name: str = ""
    automation_id: str = ""
    enabled: bool = True
    value: str | None = None
    has_value: bool = False    # exposes a ValuePattern
    read_only: bool = True
    is_password: bool | None = None  # None: could not be read
    has_focus: bool = False
    rect: tuple = (0, 0, 0, 0)
    runtime_id: tuple = ()
    hwnd: int = 0


@dataclass
class Me:
    pid: int = 0
    image: str = ""
    integrity: int | None = None
    sid: str | None = None
    started: float = 0.0


@dataclass
class Check:
    ok: bool
    reason: str = ""
    ends_session: bool = False
    late: bool = False      # only a new card for this program can clear it (R14c)


OK = Check(True)


# ---- windows -------------------------------------------------------------------------------------------------------------------------
def is_file_dialog(win: Win) -> bool:
    if win.cls.lower() == DIALOG_CLASS:
        return any(c.lower() in FILE_DIALOG_CHILDREN for c in win.child_classes)
    return bool(win.owner) and any(c.lower() in FILE_DIALOG_CHILDREN for c in win.child_classes)


def blocked(win: Win | None, extra=None) -> str:
    """A plain-words reason, or "" when the window is allowed. Built-in list first, then the user's extras."""
    if win is None:
        return "That window could not be read."
    if not win.image or not win.cls:
        return "That window could not be identified."
    if win.trigami_child or TRIGAMI_TITLE.match(win.title or ""):
        return "That is Trigami itself."
    why = _IMAGES.get(win.image.lower()) or _CLASSES.get(win.cls.lower())
    if why:
        return f"That is {why}."
    if win.cls.lower() == DIALOG_CLASS and win.image.lower() in _SECURITY_IMAGES:
        return f"That is {_SECURITY_GROUP}."
    if PERMISSION_TITLE_RE.search(win.title or ""):
        return f"That is {_SECURITY_GROUP}."
    if is_file_dialog(win):
        return "A file window is open. Close it yourself, then try again."
    if extra is not None:
        try:
            if extra.match(_privacy.WindowInfo(hwnd=win.hwnd, title=win.title, process=win.image + ".exe", pid=win.pid, rect=tuple(win.rect))):
                return "That window is on your private list."
        except Exception:  # noqa: BLE001
            return "That window could not be checked."
    return ""


def session_ending_block(win: Win | None) -> bool:
    """A credential, permission or UAC window ends the session, not just the action."""
    if win is None:
        return False
    return (win.image.lower() in _SECURITY_IMAGES or bool(PERMISSION_TITLE_RE.search(win.title or ""))
            or (win.cls.lower() == DIALOG_CLASS and win.image.lower() in _SECURITY_IMAGES) or win.cls.lower() in {c.lower() for c in ("Credential Dialog Xaml Host",)})


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def check_target(target: Win | None, *, all_windows, foreground: Win | None, at_point: Win | None = None, extra=None,
                 session_start: float = 0.0, approved_late: set | frozenset = frozenset(), me: Me | None = None) -> Check:
    """Every window check of section 5.1 "What a block covers" (target, owner chain, click point, foreground, overlaps), the file-dialog
    popup rule, the integrity and user checks (R17) and the late-program rule (R14c)."""
    why = blocked(target, extra)
    if why:
        return Check(False, why, session_ending_block(target))
    by_hwnd = {w.hwnd: w for w in all_windows}
    seen, owner = set(), target.owner
    while owner:
        if owner in seen:
            return Check(False, "That window's owner could not be checked.")
        seen.add(owner)
        ow = by_hwnd.get(owner)
        if ow is None:
            return Check(False, "That window's owner could not be read.")
        why = blocked(ow, extra)
        if why:
            return Check(False, why, session_ending_block(ow))
        owner = ow.owner
    for label, other in (("foreground", foreground), ("click", at_point)):
        if label == "click" and at_point is None:
            continue
        why = blocked(other, extra)
        if why:
            return Check(False, why, session_ending_block(other))
    for w in all_windows:
        if w.hwnd == target.hwnd or not w.visible or w.cloaked:
            continue
        if w.pid == target.pid and is_file_dialog(w):
            return Check(False, "A file window is open. Close it yourself, then try again.")
        if _overlap(w.rect, target.rect):
            why = blocked(w, extra)
            if why:
                return Check(False, why, session_ending_block(w))
    el = elevation(target, me)
    if not el.ok:
        return el
    if session_start and target.hwnd not in approved_late and (not target.created or target.created > session_start):
        return Check(False, "That program was started after control began, so it needs its own approval first.", late=True)
    return OK


def elevation(target: Win, me: Me | None) -> Check:
    """R17: elevated, higher integrity or another user, or any of the three unreadable, is refused."""
    msg = "This program is running as administrator or as another user; Trigami cannot and will not control it."
    if target.elevated is None or target.elevated:
        return Check(False, msg)
    if target.integrity is None or target.sid is None:
        return Check(False, msg)
    if me is None or me.integrity is None or me.sid is None:
        return Check(False, msg)
    if target.integrity > me.integrity or target.sid != me.sid:
        return Check(False, msg)
    return OK


# ---- the element checks (R9, R12, R14a, R22) ------------------------------------------------------------------------------------------
PASSWORD_WORDS = re.compile(
    r"pass(?:word|code|phrase)|\bpin\b|\bcvv\b|\bcvc\b|card\s*(?:number|no\b)|security code|one[- ]?time|verification|\botp\b|2fa|two[- ]factor|"
    r"\bsecret\b|\bssn\b|social security|recovery (?:key|code)|seed phrase", re.I)
TYPING_TYPES = ("edit", "document")


_PIN_CAMEL = re.compile(r"PIN(?![a-z])")  # "txtPIN", "PIN code": an id often glues the word to a prefix


def password_like(elem: Elem) -> bool:
    text = f"{elem.name} {elem.automation_id}"
    return bool(PASSWORD_WORDS.search(text) or _PIN_CAMEL.search(text))


def element_ok_for_typing(elem: Elem | None) -> Check:
    if elem is None:
        return Check(False, "The box could not be read, so nothing was typed.")
    if elem.is_password is None or elem.is_password:
        return Check(False, "That is a password box (or cannot be proven not to be). Type it yourself.")
    if password_like(elem):
        return Check(False, "That box looks like it takes a password, PIN, card number or code. Type it yourself.")
    if not elem.has_value or elem.read_only:
        return Check(False, "That box cannot be typed into by the assistant.")
    if elem.role.lower() not in TYPING_TYPES:
        return Check(False, "Only plain text boxes can be typed into.")
    if not elem.enabled:
        return Check(False, "That box is turned off.")
    return OK


def focus_ok(approved: Elem | None, focused: Elem | None, focus_win: Win | None, *, all_windows, foreground, extra=None, me=None,
             session_start: float = 0.0, approved_late=frozenset()) -> Check:
    """R9 and R22: the focused element is the approved one, has keyboard focus, is an editable Edit or Document box that is not a password
    box, and sits in a window that passes every window check. Any failed read is a failure."""
    if approved is None or focused is None:
        return Check(False, "The box with focus could not be read.")
    if (focused.runtime_id != approved.runtime_id or focused.automation_id != approved.automation_id or focused.role != approved.role
            or not focused.runtime_id):
        return Check(False, "The focus moved to another place.")
    if not focused.has_focus:
        return Check(False, "The box lost focus.")
    ok = element_ok_for_typing(focused)
    if not ok.ok:
        return ok
    return check_target(focus_win, all_windows=all_windows, foreground=foreground, extra=extra, me=me, session_start=session_start,
                        approved_late=approved_late)


def click_ok(elem: Elem | None) -> Check:
    """R14a: a hyperlink starts a program the block list never saw."""
    if elem is None:
        return Check(False, "That item could not be read.")
    if elem.role.lower() == "hyperlink" or re.match(r"\s*[a-z][a-z0-9+.-]*://", elem.name or "", re.I):
        return Check(False, "That is a link. Links are not clicked by the assistant; open it yourself.")
    if not elem.enabled:
        return Check(False, "That item is turned off.")
    return OK


# ---- text (R14b, R15, D-P3) ----------------------------------------------------------------------------------------------------------
_BAD_CHARS = re.compile("[\u0000-\u001f\u007f-\u009f​-‏‪-‮⁠-⁤⁦-⁩﻿]")
_SCHEME = re.compile(r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]{1,30}):(?://)")
_COLON_SCHEMES = re.compile(r"(?i)(?<![a-z0-9+.-])(javascript|vbscript|file|mailto|shell|search-ms|tel|sms|data:[a-z]+/|ms-[a-z0-9-]+):")
_UNC = re.compile(r"\\\\[^\s\\]")


def escape_text(text: str) -> str:
    """The text with every control, bidirectional, zero-width or other non-printable character written as \\uXXXX."""
    out = []
    for ch in text:
        if _BAD_CHARS.match(ch) or (not ch.isprintable() and ch != " ") or unicodedata.category(ch) in ("Cf", "Cc", "Co", "Cs"):
            out.append(f"\\u{ord(ch):04x}" if ord(ch) <= 0xFFFF else f"\\U{ord(ch):08x}")
        else:
            out.append(ch)
    return "".join(out)


def check_text(text: object, scrub=None) -> Check:
    if not isinstance(text, str) or not text:
        return Check(False, "There is no text to type.")
    if len(text) > MAX_TEXT:
        return Check(False, f"That text is longer than {MAX_TEXT} characters.")
    if _BAD_CHARS.search(text) or any(unicodedata.category(c) in ("Cf", "Cc", "Co", "Cs") for c in text):
        return Check(False, "That text has hidden or control characters in it, so it will not be typed.")
    for m in _SCHEME.finditer(text):
        if m.group(1).lower() not in ("http", "https"):
            return Check(False, "That text has a web or program address that is not plain http or https, so it will not be typed.")
    if _COLON_SCHEMES.search(text) or _UNC.search(text):
        return Check(False, "That text has a program, file or network address in it, so it will not be typed.")
    if scrub is not None:
        try:
            if scrub(text) != text:
                return Check(False, "That text contains a saved secret, so it will not be typed.")
        except Exception:  # noqa: BLE001
            return Check(False, "That text could not be checked, so it will not be typed.")
    return OK


# ---- keys (D-K, R12, R16) ----------------------------------------------------------------------------------------------------------------
_MODS = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift", "win": "win", "windows": "win", "meta": "win", "cmd": "win", "super": "win"}
_NAMED = {"enter": "enter", "return": "enter", "tab": "tab", "esc": "escape", "escape": "escape", "backspace": "backspace", "delete": "delete",
          "del": "delete", "home": "home", "end": "end", "pageup": "pageup", "pagedown": "pagedown", "space": "space",
          "up": "up", "down": "down", "left": "left", "right": "right"}
_FKEYS = {f"f{i}" for i in range(1, 13)}
_PUNCT = set("`~!@#$%^&*()-_=+[]{};:'\",.<>/?\\|")
_NEEDS_SHIFT = set("~!@#$%^&*()_+{}|:\"<>?")  # build 69 (D4): on a US keyboard these (and capital letters) need Shift, which the key sender does not add
_CHORDS = {frozenset(("ctrl", k)) for k in ("a", "z", "y", "s", "f", "p", "n", "o")} | {frozenset(("alt", "f4")), frozenset(("shift", "tab"))}
_ARROWS = {"up", "down", "left", "right"}
_REFUSED_PREFIX = ("launch", "browser", "media", "volume", "sleep", "apps", "menu", "prtsc", "printscreen", "snapshot", "insert", "ins", "pause", "numlock",
                   "capslock", "scroll", "lwin", "rwin", "power", "play", "stop")
TYPES_CHAR_KEYS = {"space", "backspace", "delete"}


@dataclass
class Keys:
    mods: tuple
    key: str
    types_char: bool


def parse_keys(spec: object) -> tuple[Keys | None, str]:
    """(Keys, "") for a key or chord the whitelist accepts, or (None, plain-words reason)."""
    if not isinstance(spec, str) or not spec.strip() or len(spec) > 40:
        return None, "That key is not recognized."
    parts = [p.strip() for p in spec.strip().split("+")]
    if "" in parts[:-1]:
        return None, "That key is not recognized."
    if spec.strip().endswith("++"):
        parts = parts[:-2] + ["+"]
    keyname = parts[-1]
    mods = []
    for p in parts[:-1]:
        m = _MODS.get(p.lower())
        if m is None:
            return None, "That key is not recognized."
        mods.append(m)
    low = keyname.lower()
    if "win" in mods or low in ("win", "windows", "meta", "cmd", "super"):
        return None, "The Windows key is never pressed by the assistant."
    if low.startswith(_REFUSED_PREFIX) or low.startswith(("vk_launch", "vk_browser", "vk_apps", "vk_media", "vk_volume", "vk_sleep")):
        return None, "That key starts another program or changes the computer, so it is not pressed."
    if low == "del" and "ctrl" in mods and "alt" in mods:
        return None, "That key combination is not pressed by the assistant."
    if len(keyname) == 1:
        name = keyname.lower() if keyname.isalnum() else keyname
        if not (keyname.isascii() and (keyname.isalnum() or keyname in _PUNCT)):
            return None, "That key is not recognized."
        if not mods and (keyname.isupper() or keyname in _NEEDS_SHIFT):
            return None, "That key needs Shift, which is not added. Use the type action for text."
    elif low in _NAMED:
        name = _NAMED[low]
    elif low in _FKEYS:
        name = low
    else:
        return None, "That key is not recognized."
    mset = frozenset(mods)
    if len(mset) != len(mods):
        return None, "That key is not recognized."
    if not mset:
        if name == "insert":
            return None, "That key is not pressed by the assistant."
        return Keys((), name, name in TYPES_CHAR_KEYS or (len(name) == 1)), ""
    if name in ("c", "x", "v", "insert") or (name == "delete" and "shift" in mset):
        return None, "The clipboard is never used by the assistant, so copy, cut and paste are not pressed."
    if mset == {"ctrl", "alt"} or "alt" in mset and name != "f4":
        return None, "Alt combinations other than Alt+F4 are not pressed by the assistant."
    if frozenset(mset | {name}) in _CHORDS:
        return Keys(tuple(sorted(mset)), name, False), ""
    if mset <= {"shift", "ctrl"} and len(mset) == 1 and name in _ARROWS | {"home", "end", "pageup", "pagedown"}:
        return Keys(tuple(sorted(mset)), name, False), ""
    return None, "That key combination is not allowed."


def keys_text(keys: Keys) -> str:
    name = keys.key.upper() if len(keys.key) == 1 or keys.key in _FKEYS else keys.key.capitalize()
    return "+".join([m.capitalize() for m in keys.mods] + [name])


# ---- typed-text log and misc ---------------------------------------------------------------------------------------------------------
def clean_window_title(title: str, limit: int = 80) -> str:
    return escape_text(" ".join((title or "").split()))[:limit]


def point_in(rect, x: int, y: int) -> bool:
    return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]


@dataclass
class Settings:
    """What the person can change (desktop.json). Nothing here can touch BUILT_IN_BLOCK."""
    stop_key: str = "ctrl+alt+esc"
    limit: int = 50
    once_per_program: bool = False
    extra: list = field(default_factory=list)


STOP_KEYS = ("ctrl+alt+esc", "ctrl+alt+pause", "ctrl+alt+f12")
