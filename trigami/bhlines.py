"""Build 84 (item 225): Braveheart is "allow all", with one switch per kind of question or protection ("restriction lines").

Braveheart answers every question card it can. A line turns one kind of card back on (an "ask" line: Trigami shows the card and
waits; with nobody answering, the "If nobody answers a card" setting applies) or one protection back on (a "protect" line: a hard
block that Braveheart keeps). With Braveheart off none of this applies: Trigami asks as usual.

The lines are saved in `<config home>/braveheart-lines.json` (kept when Braveheart goes off). The file is guarded like
`braveheart.on`: while the "protect settings" line is on, no run can reach it. This module holds the list, the defaults, the
validation, the file and the map from a card's rule to its line. It imports nothing from the rest of the program.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

FILE_NAME = "braveheart-lines.json"
VERSION = 1
UNANSWERED = ("approve", "refuse")
WAIT_MIN, WAIT_MAX, WAIT_DEFAULT = 10, 600, 60


@dataclass(frozen=True)
class Line:
    key: str
    group: str
    kind: str          # "ask" or "protect"
    label: str
    help: str


GROUPS: tuple[tuple[str, str], ...] = (
    ("computer", "This computer"),
    ("browser", "Browser and sign-ins"),
    ("machines", "Other machines and models"),
    ("protections", "Trigami's own protections"),
)

LINES: tuple[Line, ...] = (
    Line("ask_installs", "computer", "ask", "Ask before installing software",
         "On: Trigami shows the install card and waits. Off: Braveheart approves software installs at once."),
    Line("ask_admin", "computer", "ask", "Ask before Trigami's administrator actions",
         "On: the administrator-prompt and admin-helper cards wait for an answer. Off: Braveheart goes ahead at once "
         "(Windows' own administrator prompt still needs a person)."),
    Line("ask_desktop", "computer", "ask", "Ask before controlling the desktop",
         "On: each click or key press in another program shows a card and waits. Off: Braveheart allows that one action at once."),
    Line("ask_office", "computer", "ask", "Ask before opening an outside Office file in Office",
         "On: opening an Office file that did not come from this computer shows a card. Off: Braveheart opens it at once."),
    Line("ask_browser", "browser", "ask",
         "Ask before posting, sending, deleting or downloading in a browser (Trigami's browser and your own)",
         "On: those actions show a card and wait. Off: Braveheart allows them at once."),
    Line("ask_logins", "browser", "ask", "Ask before using a saved login",
         "On: each login's own setting applies as before, and a login card is never approved by the wait. "
         "Off: Braveheart may use any saved login without asking."),
    Line("ask_other_machines", "machines", "ask",
         "Ask before risky actions on other machines (restart, password commands, deleting folders, .env files)",
         "On: those actions on a network machine show a card and wait. Off: Braveheart allows them at once."),
    Line("ask_paid_model", "machines", "ask", "Ask before sending text to a paid model (fallback and private mode)",
         "On: a hand-off that sends the chat, a step or private-mode text to a paid model shows a card and waits (a one-question hand-off "
         "is never asked about under Braveheart). Off: Braveheart answers at once. The daily limit and the monthly dollar cap always hold."),
    Line("protect_settings", "protections", "protect", "Protect Trigami's own settings, spending limits and activity record",
         "On: a run cannot touch them. Turning this off lets a run change every switch on this page, the spending limits and the activity record."),
    Line("protect_program", "protections", "protect", "Protect Trigami's program files",
         "On: a run cannot write to or run commands in the folders that hold Trigami's program. Off: it can."),
    Line("protect_destructive", "protections", "protect", "Block commands that wipe a drive, and very large writes",
         "On: a run cannot format or wipe a drive, delete a drive, a home folder or a parent of one, or write a file over about 1 MB. Off: it can."),
)

KEYS: tuple[str, ...] = tuple(l.key for l in LINES)
ASK_KEYS: tuple[str, ...] = tuple(l.key for l in LINES if l.kind == "ask")
PROTECT_KEYS: tuple[str, ...] = tuple(l.key for l in LINES if l.kind == "protect")
_LABELS = {l.key: l.label for l in LINES}

# Fresh install: every ask line off (allow all), every protect line on.
FRESH_DEFAULTS: dict[str, bool] = {k: (k in PROTECT_KEYS) for k in KEYS}


def upgrade_defaults(approve_installs: bool) -> dict[str, bool]:
    """An install that already existed: keep what each card does today under Braveheart. Remote-machine cards were answered at
    once, everything else asked; "Approve installs too" meant installs were answered at once."""
    out = {k: True for k in KEYS}
    out["ask_other_machines"] = False
    out["ask_installs"] = not bool(approve_installs)
    return out


def clamp_wait(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return WAIT_DEFAULT
    return max(WAIT_MIN, min(WAIT_MAX, n))


@dataclass
class BHLines:
    lines: dict = field(default_factory=lambda: dict(FRESH_DEFAULTS))
    unanswered: str = "approve"
    wait_s: int = WAIT_DEFAULT

    def on(self, key: str) -> bool:
        return bool(self.lines.get(key, FRESH_DEFAULTS.get(key, True)))

    def protect_on(self) -> frozenset:
        return frozenset(k for k in PROTECT_KEYS if self.on(k))

    def off_keys(self) -> list:
        return [k for k in KEYS if not self.on(k)]

    def protections_off(self) -> list:
        return [k for k in PROTECT_KEYS if not self.on(k)]

    def protections_off_labels(self) -> list:
        return [_LABELS[k] for k in self.protections_off()]

    def to_dict(self) -> dict:
        return {"version": VERSION, "lines": {k: self.on(k) for k in KEYS},
                "unanswered": self.unanswered, "wait_s": int(self.wait_s)}

    @classmethod
    def from_dict(cls, data, base: dict | None = None) -> "BHLines":
        """Validated: unknown keys are dropped, a missing or non-boolean key takes `base` (default: the fresh default), the wait is
        clamped to 10..600 seconds and `unanswered` is "approve" or "refuse"."""
        base = FRESH_DEFAULTS if base is None else base
        data = data if isinstance(data, dict) else {}
        raw = data.get("lines") if isinstance(data.get("lines"), dict) else {}
        lines = {k: (raw[k] if isinstance(raw.get(k), bool) else bool(base.get(k, FRESH_DEFAULTS[k]))) for k in KEYS}
        un = data.get("unanswered")
        return cls(lines, un if un in UNANSWERED else "approve", clamp_wait(data.get("wait_s", WAIT_DEFAULT)))

    def copy(self) -> "BHLines":
        return BHLines(dict(self.lines), self.unanswered, self.wait_s)


def _path(home) -> Path:
    return Path(home) / FILE_NAME


def save(home, lines: BHLines) -> bool:
    """Write the file atomically (a temp file in the same folder, then a replace). False when it could not be written."""
    path = _path(home)
    tmp = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".bhlines-", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(lines.to_dict(), fh, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def load(home, *, existing_install: bool, approve_installs: bool = False) -> BHLines:
    """The saved lines, or (no file, or one that cannot be read) the defaults: the upgrade defaults for an install that already
    existed when the program started, the fresh defaults otherwise. The defaults are written down at once, so a later start does
    not read an install that began fresh as an old one."""
    path = _path(home)
    base = upgrade_defaults(approve_installs) if existing_install else FRESH_DEFAULTS
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return BHLines.from_dict(data, base)
    except Exception:  # a hostile or broken file (deep nesting raises RecursionError, bad bytes ValueError): safe defaults, protections on
        pass
    out = BHLines(dict(base))
    save(home, out)
    return out


# ---- which line answers which card ---------------------------------------------------------------------------------
PHONE_ONLY = frozenset({"remote.enable_device", "wisdom.approve_device"})   # device trust: outside Braveheart, answered on the paired phone only
GO_AHEAD = {"admin.prompt": "pc", "admin.helper": "helper", "vault.fill": "allow", "vault.after": "allow", "desktop.act": "once"}
NO_WAIT_APPROVE = frozenset({"vault.fill", "vault.after"})   # a saved-login card is never approved by the wait

_RULE_LINE = {
    "stack.install": "ask_installs",
    "admin.prompt": "ask_admin", "admin.helper": "ask_admin",
    "desktop.act": "ask_desktop",
    "doc.office_foreign": "ask_office",
    "browse.sensitive": "ask_browser", "browse.ext_sensitive": "ask_browser", "exfil.after_read": "ask_browser", "exfil.outside_read": "ask_browser", "exfil.outside_upload": "ask_browser", "exfil.outside_shell": "ask_browser", "exfil.outside_tool": "ask_browser",
    "vault.fill": "ask_logins", "vault.after": "ask_logins",
    "fallback.step": "ask_paid_model", "fallback.full": "ask_paid_model",
}


def line_for_rule(rule: str, locked: bool, tool: str = "", private: bool = False) -> str | None:
    """The ask line that governs a card, or None: no line, so Braveheart answers it yes at once (and a phone-only card is not
    Braveheart's at all). Remote-machine rules count only when the card is locked."""
    rule = rule or ""
    if "+" in rule:  # launch 2.0 (B8): "<outside rule>+<base rule>": the base rule's own line governs when it has one, else the outside rule's
        for part in reversed(rule.split("+")):
            got = line_for_rule(part, locked, tool, private)
            if got is not None:
                return got
        return None
    if rule in PHONE_ONLY:
        return None
    if rule in _RULE_LINE:
        return _RULE_LINE[rule]
    if rule.startswith("remote.") and locked:
        return "ask_other_machines"
    if private and tool == "model_fallback":
        return "ask_paid_model"
    return None
