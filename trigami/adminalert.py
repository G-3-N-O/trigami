"""The "Windows will ask for administrator approval" alert (build 38a): its words, its three choices, and the seam
that connects it to a window (a card in the chat plus the phone) or to nobody (worker mode).

Two places raise it, with the same card and the same three buttons:
  * before a machine-wide install ("Everyone on this PC"): stack.ensure asks BEFORE winget starts;
  * while any command runs: trigami/uacwatch.py sees a waiting prompt and the command runner asks.

The card uses the locked rule `admin.prompt` (ui/broker.py): "Allow all" and remembered answers never press one of its
buttons. Braveheart answers it only by its "Ask before Trigami's administrator actions" restriction line (off: picks "pc" at
once; on: the card waits, then is approved if nobody answers). Windows' own administrator prompt still needs a person.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .uacwatch import CHOICE_PC, CHOICE_SKIP, CHOICE_USER, WAITING_TEXT

RULE = "admin.prompt"
TOOL = "admin_prompt"

LABEL_PC = "Approve at the PC"
LABEL_USER = "Install just for me instead"
LABEL_SKIP = "Skip"
CHOICES = [(CHOICE_PC, LABEL_PC), (CHOICE_USER, LABEL_USER), (CHOICE_SKIP, LABEL_SKIP)]

INSTALL_SETTING_LABEL = "Install new tools for"
INSTALL_JUST_ME = "Just me"
INSTALL_EVERYONE = "Everyone on this PC"
INSTALL_HINT = ("Just me puts new tools in your own folders and never asks Windows for administrator approval. "
                "Everyone on this PC installs for all accounts, and Windows will ask for approval on the screen.")

# ---- card texts ---------------------------------------------------------------------------------------------------
RULE_HELPER = "admin.helper"
TOOL_HELPER = "admin_helper"
CHOICE_HELPER = "helper"
LABEL_HELPER = "Install with the admin helper"
CHOICES_HELPER = [(CHOICE_HELPER, LABEL_HELPER), (CHOICE_USER, LABEL_USER), (CHOICE_SKIP, LABEL_SKIP)]


def helper_install_text(label: str) -> str:
    return (f"Installing {label} for everyone on this PC can use the admin helper you set up: it downloads a fixed, checked "
            "installer and runs it as administrator without a Windows prompt. Your click here is what sends the request. "
            "Choose how to go on.")


def before_install_text(label: str) -> str:
    return (f"Installing {label} for everyone on this PC needs Windows administrator approval. Windows will show a prompt "
            "on this PC's screen, and the install waits until somebody answers it there. Choose how to go on.")


def running_command_text() -> str:
    return ("A command is waiting for a Windows administrator prompt on this PC. It cannot go on until somebody answers "
            "the prompt on the screen. Choose how to go on.")


# ---- what the model is told when a command was stopped ----------------------------------------------------------------
def tool_result(choice: str) -> str:
    if choice == CHOICE_USER:
        return ("error: the command was stopped because it asked Windows for administrator approval. The person chose to "
                "install just for themselves: do the same thing with a per-user install that needs no administrator "
                "rights (for example a portable or zip download into a folder in the user profile, "
                "`winget install --scope user`, or `pip install --user`). Do not ask for administrator rights again.")
    return ("error: the command was stopped because it asked Windows for administrator approval, and the person chose to "
            "skip it. Pick another way that needs no administrator rights, or leave that step out and say so.")


STOPPED_NOTE = ("The command was stopped. If the Windows prompt is still on the screen, choose No on it (or leave it alone: "
                "it closes by itself in about two minutes). Do not approve it.")


def waiting_note() -> str:
    return WAITING_TEXT + ". Someone has to answer it on the PC's screen."


# ---- the seam -----------------------------------------------------------------------------------------------------
@dataclass
class Alerts:
    """What the harness gives a toolbox / the install flow so they can raise the alert.

    `ask(reason, command_text, still_open) -> choice id or ""` shows the card (None in worker mode: nobody can answer).
    `on_wait(active)` says "waiting for a Windows admin prompt" while one is open (the chat line, the worker's status)."""
    ask: Callable[[str, str, Callable[[], bool]], str] | None = None
    on_wait: Callable[[bool], object] | None = None
    worker: bool = False
    note: Callable[[str], object] | None = None  # one plain line in the chat (the window); None in worker mode
    # The locked card for a helper install (rule admin.helper). None where nobody can click (worker, text mode): then the
    # admin helper is never used, because it must only run after a click.
    ask_helper: Callable[[str, str, Callable[[], bool]], str] | None = None

    def choose(self, reason: str, command_text: str = "", still_open: Callable[[], bool] = lambda: True) -> str:
        if self.ask is None:
            return ""
        try:
            return str(self.ask(reason, command_text, still_open) or "")
        except Exception:
            return ""

    def choose_helper(self, reason: str, command_text: str = "", still_open: Callable[[], bool] = lambda: True) -> str:
        if self.ask_helper is None:
            return ""
        try:
            return str(self.ask_helper(reason, command_text, still_open) or "")
        except Exception:
            return ""


def admin_helper_installed(pid: str, probe=None) -> bool:
    """True when the optional admin helper (adminhelper.py) is installed for this account, running, and can install this
    package id. `probe(pid)` replaces the real check in tests."""
    if probe is not None:
        return bool(probe(pid))
    from . import adminhelper
    return adminhelper.usable_for(pid)
