"""One-button setup for "Claude (my sign-in)" (build 54): find Claude Code, install it per user if it is missing, start its own
browser sign-in if needed, and report "ready" so the window can show the notice, add the model and make it the fallback.

The steps, each one a plain status the window shows:
  checking -> need_install (waits for a yes) -> installing -> need_login (starts by itself) -> signing_in -> ready
  or error with the next thing to do.

What this never does: read, type or store a password or token. `claude auth login` opens Anthropic's own sign-in page in the
browser and keeps the result in Claude Code's own store; Trigami only asks `claude auth status` whether it worked. The install
runs Anthropic's official per-user installer (https://claude.ai/install.ps1, or install.sh) with a fixed command line; it needs no
administrator rights and lands in the user's own profile (.local/bin). Only after the person said yes to the install card.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

from . import cli as _cli
from .base import ProviderError

INSTALL_SECONDS = 600
LOGIN_SECONDS = 300
INSTALL_URL = {"win32": "https://claude.ai/install.ps1", "other": "https://claude.ai/install.sh"}
STATES = ("idle", "checking", "need_install", "installing", "need_login", "signing_in", "ready", "error")


def install_argv(platform: str | None = None) -> list[str]:
    """The fixed installer command: Anthropic's official script, per user, no administrator rights."""
    if (platform or sys.platform) == "win32":
        root = os.environ.get("SystemRoot") or r"C:\Windows"
        ps = str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
        return [ps, "-NoProfile", "-NonInteractive", "-Command", f"irm {INSTALL_URL['win32']} | iex"]
    return ["bash", "-c", f"curl -fsSL {INSTALL_URL['other']} | bash"]


def check_signature(prefix: list[str], run=None, platform: str | None = None) -> tuple[bool, str]:
    """(ok, detail): the freshly installed claude.exe must carry a valid Authenticode signature from Anthropic before it is ever
    run. Windows only; elsewhere the installer's own checks stand and this says ok."""
    if (platform or sys.platform) != "win32":
        return True, "not checked on this system"
    run = run or _cli.run_program
    path = str(prefix[0]).replace("'", "''")
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    ps = str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    script = (f"$s = Get-AuthenticodeSignature -LiteralPath '{path}'; "
              "Write-Output ($s.Status.ToString() + '|' + $(if ($s.SignerCertificate) { $s.SignerCertificate.Subject } else { '' }))")
    try:
        code, out, _err = run([ps, "-NoProfile", "-NonInteractive", "-Command", script], "", env=_cli.child_env("claude-cli"), timeout=60)
    except ProviderError as exc:
        return False, f"the signature check could not run ({exc})"
    status, _, subject = (out or "").strip().partition("|")
    if code == 0 and status.strip() == "Valid" and "anthropic" in subject.lower():
        return True, subject.strip()[:120]
    return False, f"signature status {status.strip() or 'unknown'}" + (f", signer {subject.strip()[:80]}" if subject.strip() else "")


class ClaudeFlow:
    """One setup attempt. Runs on a thread; the window polls `view()`. `run`, `status` and `verify` are replaceable for tests."""

    def __init__(self, run=None, status=None, find=None, platform: str | None = None, verify=None):
        self.verify = verify or (lambda prefix: check_signature(prefix, platform=platform))
        self.run = run or _cli.run_program
        self.status = status or (lambda: _cli.cli_status("claude-cli"))
        self.find = find or (lambda: _cli.find_program("claude"))
        self.platform = platform
        self.state = "idle"
        self.message = ""
        self.cancel_flag = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ---- what the window sees (fixed words and a plain sentence; never a URL with a code or a token) ----
    def view(self) -> dict:
        return {"state": self.state, "message": self.message,
                "busy": self.state in ("checking", "installing", "signing_in")}

    def _set(self, state: str, message: str = "") -> None:
        self.state, self.message = state, message

    def cancel(self) -> None:
        self.cancel_flag.set()

    def start(self, allow_install: bool) -> dict:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self.view()
            self.cancel_flag = threading.Event()
            self._set("checking", "Looking for Claude Code on this computer...")
            self._thread = threading.Thread(target=self._go, args=(bool(allow_install),), name="trigami-claude-setup", daemon=True)
            self._thread.start()
        return self.view()

    def wait(self, seconds: float = 30.0) -> None:
        t = self._thread
        if t is not None:
            t.join(seconds)

    # ---- the steps ----
    def _check(self) -> dict:
        try:
            return self.status()
        except Exception as exc:  # the probe itself broke: say so, do not guess
            return {"installed": False, "signed_in": False, "detail": f"the check failed ({type(exc).__name__})"}

    def _go(self, allow_install: bool) -> None:
        try:
            st = self._check()
            if not st.get("installed"):
                if not allow_install:
                    self._set("need_install", "Claude Code is not installed on this computer.")
                    return
                if not self._install():
                    return
                prefix = self.find()
                if prefix:  # nothing downloaded runs (not even `claude auth status`) before its signature is checked
                    ok, detail = self.verify(prefix)
                    if not ok:
                        self._set("error", "Trigami did not run the downloaded Claude Code because its digital signature could not be "
                                           f"confirmed as Anthropic's ({detail}). Install it from https://code.claude.com yourself, "
                                           "then press Set up again.")
                        return
                st = self._check()
                if not st.get("installed"):
                    self._set("error", "The installer finished, but Trigami still cannot find the claude program. Close and reopen "
                                       "Trigami, then press Set up again. (It installs to .local\\bin in your user folder.)")
                    return
            if not st.get("signed_in"):
                if not self._login():
                    return
            self._set("ready", "Claude Code is installed and signed in.")
        except Exception as exc:
            self._set("error", f"Setup stopped unexpectedly ({type(exc).__name__}). Press Set up to try again.")

    def _install(self) -> bool:
        self._set("installing", "Installing Claude Code for your account only (no administrator needed). This can take a minute...")
        try:
            code, out, err = self.run(install_argv(self.platform), "", env=_cli.child_env("claude-cli"),
                                      timeout=INSTALL_SECONDS, cancel=self.cancel_flag)
        except ProviderError as exc:
            self._set("error", f"The Claude Code installer could not run: {exc}. You can install it yourself from "
                               "https://code.claude.com, then press Set up again.")
            return False
        if self.cancel_flag.is_set():
            self._set("error", "Setup was canceled.")
            return False
        if code != 0:
            tail = " ".join((err or out or "").split())[-160:]
            self._set("error", "The Claude Code installer did not finish" + (f" ({tail})" if tail else "") +
                      ". Check your internet connection and press Set up again, or install it from https://code.claude.com.")
            return False
        return True

    def _login(self) -> bool:
        prefix = self.find()
        if not prefix:
            self._set("error", "Claude Code was installed, but Trigami cannot find it yet. Close and reopen Trigami, then press Set up again.")
            return False
        self._set("signing_in", "A Claude sign-in page opened in your web browser. Sign in there; this page updates by itself.")
        stop = threading.Event()
        done: dict = {}

        def login() -> None:
            try:
                done["res"] = self.run(prefix + ["auth", "login"], "", env=_cli.child_env("claude-cli"),
                                       timeout=LOGIN_SECONDS, cancel=stop)
            except ProviderError as exc:
                done["err"] = str(exc)

        t = threading.Thread(target=login, name="trigami-claude-login", daemon=True)
        t.start()
        deadline = time.monotonic() + LOGIN_SECONDS
        while t.is_alive():
            if self.cancel_flag.is_set() or time.monotonic() > deadline:
                stop.set()
                break
            time.sleep(0.2)
        t.join(15)
        if self.cancel_flag.is_set():
            self._set("error", "Sign-in was canceled.")
            return False
        if self._check().get("signed_in"):
            return True
        if "err" in done:
            self._set("error", f"The Claude sign-in could not start: {done['err']}. Press Set up to try again.")
        else:
            self._set("error", "The Claude sign-in did not finish. Press Set up and complete the page that opens in your web browser. "
                               "You need a Claude Pro, Max, Team or Enterprise plan for Claude Code.")
        return False
