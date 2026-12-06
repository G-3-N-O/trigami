"""Pick the right tools for a build (build 36).

A goal like "make a website" is best built with Node.js, "a Windows desktop app" with C# and .NET 8, and anything else in
Python. This module holds the whole mapping in one place:

  pick(goal)       -> stack id, from keywords only (no model call).
  detect(stack)    -> the tools that are missing on this computer.
  ensure(...)      -> ask once per project (a locked card, never an automatic yes), install with winget when the person
                      approves, remember the choice in `.trigami/stack.json`, and say what to tell the planner.

The harness runs winget itself, only with the package ids in PACKAGES, never through the shell tool. Every failure
(no winget, a declined or unanswerable UAC prompt, a non-zero exit, a timeout) ends in the Python fallback with a plain
message. PyInstaller is not part of this: a missing PyInstaller is an ordinary approved pip install.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .projmem import ProjectState

CHOICE_FILE = "stack.json"
INSTALL_TIMEOUT_S = 20 * 60
ASK_TOOL = "install_tools"  # the tool name on the approval card
ASK_RULE = "stack.install"  # the card's rule id; ui/broker.py never auto-approves it

# ---- the table: stacks, tools, packages --------------------------------------------------------------------------------
STACKS = {
    "python": {"label": "Python", "tools": ()},
    "dotnet": {"label": "C# and .NET 8", "tools": ("dotnet",)},
    "node": {"label": "Node.js", "tools": ("node", "npm")},
}
# tool -> winget package id. The ONLY ids the harness will ever install.
PACKAGES = {
    "dotnet": "Microsoft.DotNet.SDK.8",
    "node": "OpenJS.NodeJS.LTS",
    "npm": "OpenJS.NodeJS.LTS",
    "iscc": "JRSoftware.InnoSetup",
}
PACKAGE_LABEL = {"Microsoft.DotNet.SDK.8": "C# and .NET 8", "OpenJS.NodeJS.LTS": "Node.js",
                 "JRSoftware.InnoSetup": "Inno Setup"}
PACKAGE_MB = {"Microsoft.DotNet.SDK.8": 800, "OpenJS.NodeJS.LTS": 100, "JRSoftware.InnoSetup": 10}
WINGET_FLAGS = ("-e", "--silent", "--accept-source-agreements", "--accept-package-agreements", "--disable-interactivity")

# ---- picking ------------------------------------------------------------------------------------------------------------
# A language or framework the person names always wins (the earliest one in the text).
_NAMED = {
    "python": re.compile(r"\bpython\b"),
    "dotnet": re.compile(r"c#|\bcsharp\b|(?<![\w.])\.net\b|\bdotnet\b|\bwpf\b|\bwinforms\b|\bwinui\b"),
    "node": re.compile(r"\bnode(?:\.?js)?\b|\bjavascript\b|\btypescript\b|\breact\b|\bnext\.?js\b|\bexpress\.?js\b"),
}
_WEB = re.compile(r"\bweb ?site\b|\bweb page\b|\bweb app\b|\blanding page\b")
_DESKTOP = re.compile(r"\bwindows desktop app\b|\bdesktop app\b|\binstaller\b|\bmsix\b|\bsetup\.exe\b")
_INSTALLER = re.compile(r"\binstaller\b|\bsetup\.exe\b|\bmsix\b|\bsetup program\b")
_BUILD = re.compile(r"\b(?:build|make|create|write|develop|code)\b.{0,60}\b(?:app|apps|application|program|tool|site|website|game)\b")


def pick(goal: str) -> str:
    text = str(goal or "").lower()
    found = [(m.start(), sid) for sid, rx in _NAMED.items() for m in [rx.search(text)] if m]
    if found:
        return min(found)[1]
    if _WEB.search(text):
        return "node"
    if _DESKTOP.search(text):
        return "dotnet"
    return "python"


def wants_installer(goal: str) -> bool:
    return bool(_INSTALLER.search(str(goal or "").lower()))


def is_build_request(message: str) -> bool:
    """A chat message that asks to build something (an app, program, tool, site or game)."""
    return bool(_BUILD.search(str(message or "").lower()))


# ---- detecting ----------------------------------------------------------------------------------------------------------
def _known_paths(tool: str, environ=None) -> list[str]:
    env = os.environ if environ is None else environ
    pf = env.get("ProgramFiles") or r"C:\Program Files"
    pf86 = env.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
    local = env.get("LOCALAPPDATA") or ""
    paths = {
        "dotnet": [os.path.join(pf, "dotnet", "dotnet.exe")],
        "node": [os.path.join(pf, "nodejs", "node.exe")],
        "npm": [os.path.join(pf, "nodejs", "npm.cmd")],
        "iscc": [os.path.join(pf86, "Inno Setup 6", "ISCC.exe"), os.path.join(pf, "Inno Setup 6", "ISCC.exe")]
                + ([os.path.join(local, "Programs", "Inno Setup 6", "ISCC.exe")] if local else []),
    }
    from . import userinstall  # a per-user install ("Just me") puts tools in the profile
    return paths.get(tool, []) + userinstall.known_paths(tool, environ)


def find_tool(tool: str, which=shutil.which, exists=os.path.exists, environ=None) -> str:
    """Path of a tool: on the PATH, else in its known install folder; '' when it is not there."""
    found = which(tool)
    if found:
        return str(found)
    for p in _known_paths(tool, environ):
        if exists(p):
            return p
    from .bundled import bundled_path  # last: the git and ripgrep the installer ships (build 38a)
    return bundled_path(tool, exists=exists)


def needed_tools(stack: str, goal: str = "") -> list[str]:
    tools = list(STACKS.get(stack, STACKS["python"])["tools"])
    if stack == "dotnet" and wants_installer(goal):
        tools.append("iscc")
    return tools


def detect(stack: str, goal: str = "", which=shutil.which, exists=os.path.exists, environ=None) -> list[str]:
    """The tools this stack needs (and, for .NET with an installer in the goal, Inno Setup) that are missing."""
    return [t for t in needed_tools(stack, goal) if not find_tool(t, which, exists, environ)]


def packages_for(tools: list[str]) -> list[str]:
    out: list[str] = []
    for t in tools:
        pid = PACKAGES.get(t)
        if pid and pid not in out:
            out.append(pid)
    return out


# ---- the stored choice (.trigami/stack.json) ----------------------------------------------------------------------------
def load_choice(workspace) -> dict | None:
    try:
        data = json.loads((ProjectState(workspace).folder / CHOICE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("stack") in STACKS and data.get("decided") in ("installed", "fallback", "present"):
        return data
    return None


def save_choice(workspace, stack: str, decided: str, wanted: str = "", why: str = "", now=time.time) -> bool:
    data = {"stack": stack, "decided": decided, "ts": int(now())}
    if wanted and wanted != stack:
        data["wanted"] = wanted
    if why:
        data["why"] = why[:200]
    try:
        folder = ProjectState(workspace).ensure_folder()
        if folder is None:
            return False
        (folder / CHOICE_FILE).write_text(json.dumps(data), encoding="utf-8")
        return True
    except OSError:
        return False


# ---- PATH refresh -------------------------------------------------------------------------------------------------------
def _registry_paths() -> list[str]:
    """The machine and user Path values from the registry (raw, unexpanded)."""
    if sys.platform != "win32":
        return []
    import winreg
    out = []
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, "Environment")):
        try:
            with winreg.OpenKey(hive, key) as k:
                out.append(str(winreg.QueryValueEx(k, "Path")[0]))
        except OSError:
            pass
    return out


def refresh_path(environ=None, reader: Callable[[], list[str]] = _registry_paths) -> list[str]:
    """Add the registry's Path entries that this process does not have yet (a fresh install put its folder there).
    Entries already present keep their place; returns the entries added."""
    env = os.environ if environ is None else environ
    key = next((k for k in env if k.upper() == "PATH"), "PATH")
    have = [p for p in str(env.get(key, "")).split(os.pathsep) if p]
    seen = {os.path.normcase(os.path.normpath(p)) for p in have}
    added = []
    for raw in reader():
        for part in str(raw).split(";"):
            part = os.path.expandvars(part.strip().strip('"')) if environ is None else _expand(part.strip().strip('"'), env)
            norm = os.path.normcase(os.path.normpath(part)) if part else ""
            if part and "%" not in part and norm not in seen:
                seen.add(norm)
                added.append(part)
    if added:
        env[key] = os.pathsep.join(have + added)
    return added


def _expand(text: str, env) -> str:
    return re.sub(r"%([^%]+)%", lambda m: str(env.get(m.group(1), m.group(0))), text)


# ---- installing ---------------------------------------------------------------------------------------------------------
CANCELED_CODES = {0x8A150056, 0x800704C7, 0x8A150019, 1223}  # the person (or an unanswerable UAC prompt) said no
ALREADY_CODES = {0x8A150061, 0x8A15002B}  # already installed / nothing to do


CANCEL_CODE = -999999  # run_winget's answer when the run was canceled and winget was killed


def run_winget(argv: list[str], timeout: float, on_line: Callable[[str], None],
               is_canceled: Callable[[], bool] | None = None) -> int | None:
    """Run winget, streaming its lines to `on_line`. The exit code, None when it timed out (and was killed), or
    CANCEL_CODE when `is_canceled` turned true (polled every second; winget is killed)."""
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                            encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def pump() -> None:
        for line in proc.stdout:  # type: ignore[union-attr]
            on_line(line)

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    deadline = time.monotonic() + timeout
    while True:
        try:
            code = proc.wait(timeout=max(0.0, min(1.0, deadline - time.monotonic())))
            break
        except subprocess.TimeoutExpired:
            canceled = False
            if is_canceled is not None:
                try:
                    canceled = bool(is_canceled())
                except Exception:
                    canceled = False
            if canceled or time.monotonic() >= deadline:
                proc.kill()
                proc.wait()
                t.join(2)
                return CANCEL_CODE if canceled else None
    t.join(5)
    return code


def _clean_line(line: str) -> str:
    text = str(line).replace("\r", " ").strip()
    return text if re.search(r"[A-Za-z0-9]{2}", text) else ""


def install_package(pid: str, runner=run_winget, which=shutil.which, emit=lambda t: None, audit=None,
                    timeout: float = INSTALL_TIMEOUT_S, is_canceled: Callable[[], bool] | None = None) -> tuple[bool, str]:
    """Install one package from the fixed table. (ok, plain message). Never raises."""
    label = PACKAGE_LABEL.get(pid, pid)
    if pid not in PACKAGE_LABEL:
        return False, "that package is not on the list Trigami may install"
    ok, why = False, ""
    code = None
    if which("winget") is None:
        why = "winget (the Windows package installer) was not found on this computer"
    else:
        argv = ["winget", "install", "--id", pid, *WINGET_FLAGS]
        emit(f"Installing {label} with winget...")
        seen: list[str] = []

        def on_line(line: str) -> None:
            text = _clean_line(line)
            if text:
                seen.append(text)
                emit(text[:200])

        try:
            code = runner(argv, timeout, on_line) if is_canceled is None else runner(argv, timeout, on_line, is_canceled)
        except (OSError, ValueError):
            why = "winget could not be started"
        else:
            tail = " ".join(seen[-6:]).lower()
            if code == CANCEL_CODE:
                why = "the install was canceled"
            elif code is None:
                why = f"the install took longer than {int(timeout // 60)} minutes and was stopped"
            elif code == 0 or (code & 0xFFFFFFFF) in ALREADY_CODES:
                ok = True
            elif (code & 0xFFFFFFFF) in CANCELED_CODES or "cancel" in tail:
                why = "the Windows permission prompt (UAC) was declined or could not be answered"
            else:
                why = f"winget stopped with an error (exit code {code & 0xFFFFFFFF:#x})"
    if audit is not None:
        try:
            audit.event("install_tools", decision="allow" if ok else "fail", package=pid, exit_code=code if code is not None else "none",
                        reason="installed with winget" if ok else why)
        except Exception:
            pass
    return ok, ("" if ok else why)


def _audit_user_install(audit, pid: str, ok: bool, why: str) -> None:
    if audit is not None:
        try:
            audit.event("install_tools", decision="allow" if ok else "fail", package=pid, exit_code="none",
                        reason="installed for this user only" if ok else why)
        except Exception:
            pass


SKIPPED = "the install was skipped"


def _install_with_helper(pid: str, label: str, emit, audit, request=None) -> tuple[bool, str] | None:
    """Send the install request to the admin helper (after the person's click). (ok, why), or None when the helper could not
    be reached at all (nothing was asked of it). The request carries only the package id."""
    from . import adminhelper
    emit(f"Installing {label} with the admin helper...")
    res = (request or adminhelper.request)(pid)
    if res.unreachable:
        emit(res.why)
        return None
    if audit is not None:
        try:
            audit.event("install_tools", decision="allow" if res.ok else "fail", package=pid,
                        exit_code=res.code if res.code is not None else "none",
                        reason="installed by the admin helper" if res.ok else res.why)
        except Exception:
            pass
    if res.ok and res.restart:
        emit("Windows wants a restart to finish this install.")
    return res.ok, ("" if res.ok else res.why)


def install_one(pid: str, *, scope: str, alerts=None, worker: bool = False, runner=run_winget, which=shutil.which,
                emit=lambda t: None, audit=None, is_canceled=None, deps=None, environ=None) -> tuple[bool, str, str]:
    """Install one package from the table, the way the setting says. (ok, why, how) with how = "user", "machine" or
    "skipped". "Just me" never asks Windows for administrator rights. "Everyone on this PC" pauses first, before winget
    starts, and raises the admin alert (adminalert.py): Approve at the PC, Install just for me instead, Skip. Nobody at a
    prompt (worker) or no way to ask: never machine-wide when a per-user install can do it."""
    from . import adminalert, uacwatch, userinstall
    label = PACKAGE_LABEL.get(pid, pid)
    if pid not in PACKAGE_LABEL:
        return False, "that package is not on the list Trigami may install", "machine"
    if uacwatch.running_elevated():  # never install from an elevated Trigami: nothing would ask, which is the point of the alert
        return False, uacwatch.ELEVATED_WARNING, "skipped"
    use = scope if scope in ("user", "machine") else "user"
    asked = False  # the person already chose "Approve at the PC" for this install
    if use == "machine" and (worker or (alerts is not None and alerts.worker)):
        use = "user"  # nobody can click: never machine-wide, and never through the admin helper (it needs a click)
    if use == "machine" and alerts is not None and alerts.ask_helper is not None and adminalert.admin_helper_installed(pid):
        # The optional admin helper (adminhelper.py) installs this without a Windows prompt, but only after the person
        # clicks this locked card (rule admin.helper: allow-all and remembered answers never press it; Braveheart presses it only through its line "Ask before Trigami's administrator actions").
        choice = alerts.choose_helper(adminalert.helper_install_text(label), f"admin helper: install {pid}")
        if choice == adminalert.CHOICE_HELPER:
            done = _install_with_helper(pid, label, emit, audit)
            if done is not None:
                return done[0], done[1], "machine"
            # the helper could not be reached (stopped, busy): go on with the usual Windows prompt below
        elif choice == adminalert.CHOICE_USER:
            use = "user"
        else:
            return False, SKIPPED, "skipped"
    if use == "machine" and alerts is not None:
        choice = alerts.choose(adminalert.before_install_text(label), f"winget install --id {pid}")
        if choice == adminalert.CHOICE_USER:
            use = "user"
        elif choice != adminalert.CHOICE_PC:
            return False, SKIPPED, "skipped"
        else:
            asked = True
    # While winget runs, a waiting Windows prompt is reported ("Waiting for a Windows admin prompt"); one nobody was asked
    # about (a per-user install that still elevates) raises the same alert, and "Install just for me" / "Skip" stop winget.
    stop = threading.Event()
    watcher = uacwatch.NO_WATCH
    if alerts is not None and not worker and not alerts.worker:
        on_prompt = None if asked else (lambda still_open: alerts.choose(
            adminalert.running_command_text(), f"winget install --id {pid}", still_open))
        watcher = uacwatch.PromptWatcher(on_prompt, stop.set, on_wait=alerts.on_wait)

    def canceled() -> bool:
        return stop.is_set() or bool(is_canceled and is_canceled())
    cancel_arg = canceled if (watcher is not uacwatch.NO_WATCH or is_canceled is not None) else None
    stopped = "it asked for Windows administrator approval and was stopped"
    if use == "user":
        with watcher:
            res = userinstall.install(pid, emit, deps, environ, cancel_arg)
        if watcher.decision:
            emit(adminalert.STOPPED_NOTE)
            return False, stopped, "skipped"
        _audit_user_install(audit, pid, res.ok, res.why)
        return res.ok, res.why, "user"
    with watcher:
        ok, why = install_package(pid, runner, which, emit, audit, is_canceled=cancel_arg)
    if watcher.decision:
        emit(adminalert.STOPPED_NOTE)
        return False, stopped, "skipped"
    return ok, why, "machine"


def register_folders(tools: list[str], register: Callable[[str], object] | None, which=shutil.which,
                     exists=os.path.exists, environ=None) -> None:
    """Tell toolfolders about the new programs (it only accepts folders it considers safe) so the sandbox can run them."""
    if register is None:
        return
    for t in tools:
        path = find_tool(t, which, exists, environ)
        if path:
            try:
                register(path)
            except Exception:
                pass


# ---- the flow -----------------------------------------------------------------------------------------------------------
@dataclass
class Outcome:
    stack: str = "python"
    line: str = ""  # one line for the planner and the run
    note: str = ""  # a plain sentence for the person (and the job note), when the stack is not what was wanted
    asked: bool = False
    installed: bool = False


def _line(stack: str, wanted: str, why: str = "") -> str:
    label = STACKS[stack]["label"]
    if stack != wanted:
        return f"Build this in Python ({STACKS[wanted]['label']} is not installed and the user chose not to install it)"
    return f"Build this with {label}" + (f" ({why})" if why else "")


def ask_text(missing: list[str]) -> str:
    ids = packages_for(missing)
    names = " plus ".join(PACKAGE_LABEL[i] for i in ids)
    mb = sum(PACKAGE_MB[i] for i in ids)
    return (f"This is best built with {names} (about {mb} MB, not installed). Approve to install it now with winget "
            "(this accepts the package's license), or Decline to build it in Python instead.")


def ensure(workspace, goal: str, *, ask: Callable[[str, dict, str], bool], worker: bool = False,
           runner=run_winget, which=shutil.which, exists=os.path.exists, environ=None, reader=_registry_paths,
           emit: Callable[[str], None] = lambda t: None, audit=None, register: Callable[[str], object] | None = None,
           now=time.time, is_canceled: Callable[[], bool] | None = None, platform: str | None = None,
           install_scope: str | Callable[[], str] = "user", alerts=None, user_deps=None) -> Outcome:
    """Decide the stack for this project, once. `ask(tool, args, reason)` is the approval card (locked: it must never
    answer yes by itself); `worker` says nobody can answer it, so it is not shown."""
    stored = load_choice(workspace)
    if stored and stored.get("decided") == "fallback" and stored.get("wanted") in STACKS:
        try:  # the tools may have been installed since: switch to the natural stack when they are all there
            if not detect(stored["wanted"], goal, which, exists, environ):
                save_choice(workspace, stored["wanted"], "present", now=now)
                return Outcome(stored["wanted"], _line(stored["wanted"], stored["wanted"]))
        except Exception:
            pass
    if stored:
        wanted = stored.get("wanted") or stored["stack"]
        return Outcome(stored["stack"], _line(stored["stack"], wanted if wanted in STACKS else stored["stack"]))
    natural = pick(goal)
    missing = detect(natural, goal, which, exists, environ)
    if not missing:
        save_choice(workspace, natural, "present", now=now)
        return Outcome(natural, _line(natural, natural))
    label = STACKS[natural]["label"]
    main_missing = [t for t in missing if t in STACKS[natural]["tools"]]
    fallback = "python" if main_missing else natural  # only the installer is missing: keep the stack, skip the installer
    pids = packages_for(missing)
    reason = ask_text(missing)
    approved = False
    if not worker and not _winget_usable(which, exists, environ, platform):
        return _fallback(workspace, natural, fallback, label, missing, goal, now, store=False,
                         why=f"{_names(missing)} not installed and winget (the Windows package installer) is not available here")
    if not worker:
        try:
            approved = bool(ask(ASK_TOOL, {"stack": natural, "packages": pids}, reason))
        except Exception:
            approved = False
        auto = False
        try:  # 1.9.2 / build 84: Braveheart (its line "Ask before installing software" is off) answered this card
            auto = bool(approved and getattr(ask, "auto_install", None) and ask.auto_install())
        except Exception:
            auto = False
        if audit is not None:
            try:
                audit.record(ASK_TOOL, {"stack": natural, "packages": ", ".join(pids)}, verdict="allow" if auto else "confirm",
                             auto_allowed=auto, reason=("auto-approved by Braveheart (the line Ask before installing software is off): " + reason) if auto else reason,
                             confirmed=approved)
            except Exception:
                pass
    if worker and (platform or sys.platform) != "win32":
        return _fallback(workspace, natural, fallback, label, missing, goal, now, store=False,
                         why=f"{_names(missing)} not installed and per-user installs are only set up for Windows")
    scope_override = ""
    if worker:
        # Build 40: nobody can answer a card in worker mode, but a per-user install ("Just me") needs no administrator
        # and touches only the user's own profile, so it goes ahead. "Everyone on this PC" and the admin helper stay
        # off here (install_one also forces the per-user scope when `worker` is set).
        approved = True
        scope_override = "user"
        if audit is not None:
            try:
                audit.record(ASK_TOOL, {"stack": natural, "packages": ", ".join(pids)}, verdict="allow", auto_allowed=True,
                             reason="worker mode: per-user install, no administrator", confirmed=True)
            except Exception:
                pass
    if not approved:
        return _fallback(workspace, natural, fallback, label, missing, goal, now, store=True,
                         why=f"{_names(missing)} not installed and you chose not to install it")
    failed = ""
    try:
        scope = str(install_scope() if callable(install_scope) else install_scope)
    except Exception:
        scope = "user"
    scope = scope_override or scope
    for pid in pids:
        ok, why, how = install_one(pid, scope=scope, alerts=alerts, worker=worker, runner=runner, which=which, emit=emit,
                                   audit=audit, is_canceled=is_canceled, deps=user_deps, environ=environ)
        if not ok:
            failed = (f"{PACKAGE_LABEL[pid]} was not installed: you chose to skip it" if why == SKIPPED
                      else f"{PACKAGE_LABEL[pid]} could not be installed: {why}")
            break
    if not failed:
        refresh_path(environ, reader)
        still = detect(natural, goal, which, exists, environ)
        if still:
            failed = f"{_names(still)} still not found after the install"
        else:
            register_folders(needed_tools(natural, goal), register, which, exists, environ)
    if failed:
        emit(failed)
        canceled = False
        try:
            canceled = bool(is_canceled and is_canceled())
        except Exception:
            pass
        return _fallback(workspace, natural, fallback, label, missing, goal, now, store=not canceled and not worker, why=failed)  # nobody chose: a person is asked next time
    save_choice(workspace, natural, "installed", now=now)
    return Outcome(natural, _line(natural, natural), f"Installed {_names(missing)}.", asked=True, installed=True)


def _winget_usable(which, exists, environ, platform: str | None) -> bool:
    """The install card is only shown on Windows with winget present (on PATH or in the WindowsApps folder)."""
    if (platform or sys.platform) != "win32":
        return False
    if which("winget"):
        return True
    env = environ if environ is not None else os.environ
    base = env.get("LOCALAPPDATA") or ""
    return bool(base) and bool(exists(os.path.join(base, "Microsoft", "WindowsApps", "winget.exe")))


def _names(tools: list[str]) -> str:
    names = [PACKAGE_LABEL[i] for i in packages_for(tools)]
    return " and ".join(names) + (" is" if len(names) == 1 else " are")


def _fallback(workspace, natural, fallback, label, missing, goal, now, *, store: bool, why: str) -> Outcome:
    if store:
        save_choice(workspace, fallback, "fallback", wanted=natural, why=why, now=now)
    line = (_line(fallback, natural) if fallback != natural else
            f"Build this with {label} (the installer tool is not installed, so do not build an installer)")
    base = "Built in Python" if fallback == "python" else f"Built with {label} without an installer"
    return Outcome(fallback, line, f"{base}: {why[0].upper() + why[1:]}." if why else f"{base}.", asked=store)


def default_register(home, audit=None, project: str = "", keep_out=()) -> Callable[[str], object]:
    """A `register` for `ensure`: puts a program's folder on the tool-folder list when toolfolders considers it safe."""
    from . import toolfolders
    return lambda program: toolfolders.add_auto(home, program, audit, None, project, keep_out)


def job_hook(workspace, *, ask, worker: bool = False, emit=lambda t: None, audit=None, register=None, **kw):
    """The callable a JobLoop runs before planning: goal -> Outcome."""
    return lambda goal: ensure(workspace, goal, ask=ask, worker=worker, emit=emit, audit=audit, register=register, **kw)


def chat_prepare(workspace, message: str, **kw) -> Outcome | None:
    """For a chat message: only a build-type message with no stored choice asks; a stored choice just gives its line."""
    if not is_build_request(message):
        return None
    return ensure(workspace, message, **kw)
