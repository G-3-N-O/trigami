"""Confirm broker: turns the executor's blocking confirm callback into a GUI round trip.

The callback runs on the run thread. It registers a pending record, publishes a
`confirm` event and blocks on a threading.Event. The HTTP thread that handles
POST /api/confirm (or cancel, or shutdown, or the timeout) resolves it. The default
answer for anything that is not a clear yes is deny.

Braveheart (build 84, item 225) is "allow all with restriction lines" (trigami/bhlines.py). With Braveheart ON, Braveheart answers
the locked cards too: a card whose line is OFF (or that has no line) is answered yes at once; a card whose line is ON is shown, and
when nobody answers, the "If nobody answers a card" setting decides: approve after N seconds (by "braveheart-wait", never for a
saved-login card) or refuse at the normal timeout. With Braveheart OFF nothing here changes: a locked card needs a person.
"""

from __future__ import annotations

import difflib
import secrets
import threading
import time
from collections import OrderedDict
from typing import Callable

from ..cli import MAX_CONFIRM_CHARS, clean, describe_call
from .. import bhlines
from ..fallback import FALLBACK_FULL_RULE, FALLBACK_STEP_RULE
from ..policy import is_sensitive_path

DEFAULT_TIMEOUT_S = 600.0  # a person at the keyboard gets ten minutes; an unanswered card still means no
MAX_DIFF_LINES = 200
MAX_DIFF_BYTES = 200_000  # neither the old nor the new text is diffed above this
_DONE_KEEP = 500  # resolved ids remembered, so a late second answer gets 409 and not 404


class ConflictError(Exception):
    """The confirm was already answered."""


MAX_EDIT_CHARS = 1500  # the Edit box on a private-mode card; the scrubber cuts the final text to its own limit


# Rule id (policy.Decision.rule) -> the settings anchor that would change the outcome.
_EXACT = {
    "web.private_host": "safety.local_network",
    "web.non_get": "safety.web_methods",
    "web.methods_off": "safety.web_methods",
    "browse.ask": "safety.browse",
    "browse.needs_full": "safety.browse",
    "browse.sensitive": None,
    "browse.ext_sensitive": None,
    "exfil.after_read": None,
    "file.outside_roots": "projects.roots",
    "file.read_only_root": "projects.roots",
    "hard_deny": None,
    "bot.bypass": "safety.bot_bypass",
    "bot.captcha": None,
    "sandbox.blocked": "safety.sandbox",
    "admin.prompt": "advanced.install_scope",
    "admin.helper": "advanced.install_scope",
}
_PREFIX = (
    ("locked.", None),
    ("mcp.", "connections.servers"),
    ("remote.", "machines.hosts"),
    ("ext.", "extensions.list"),
    ("shell.", "safety.shell"),
    ("web.", "safety.web"),
    ("file.", "safety.auto_allow"),
)


def setting_for(rule: str) -> str | None:
    """Settings anchor for a rule id, or None when no setting can change it (locked, hard deny)."""
    if rule in _EXACT:
        return _EXACT[rule]
    for prefix, anchor in _PREFIX:
        if rule.startswith(prefix):
            return anchor
    return None


def _clip(lines: list[str]) -> str:
    if len(lines) > MAX_DIFF_LINES:
        extra = len(lines) - MAX_DIFF_LINES
        lines = lines[:MAX_DIFF_LINES] + [f"... {extra} more lines not shown"]
    return "\n".join(lines)


def build_diff(guard, args: dict) -> dict | None:
    """Diff for a write_file confirm, or None. Reads the current file through the policy
    guard (same roots and hard-deny set as the tools). Secret-looking paths get sizes only."""
    raw, new = args.get("path"), args.get("content")
    if not isinstance(raw, str) or not isinstance(new, str):
        return None
    target, _why, _root, _hard = guard.resolve(raw, write=True)
    if target is None:
        return None
    try:
        exists = target.is_file()
        old_size = target.stat().st_size if exists else 0
    except OSError:
        return None
    out = {"path": clean(str(target)), "old_exists": exists, "old_size": old_size,
           "new_size": len(new.encode("utf-8", "replace")), "unified": ""}
    if is_sensitive_path(target):
        out["skipped"] = "sensitive"  # never show or read the contents of a secret-looking file
        return out
    if old_size > MAX_DIFF_BYTES or out["new_size"] > MAX_DIFF_BYTES:
        out["skipped"] = "too_large"
        return out
    old = ""
    if exists:
        try:
            old = target.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            out["skipped"] = "binary"
            return out
        if "\x00" in old:
            out["skipped"] = "binary"
            return out
    lines = list(difflib.unified_diff(
        old.splitlines(), new.splitlines(), fromfile="current" if exists else "(new file)",
        tofile="proposed", lineterm=""))
    out["unified"] = clean(_clip(lines))
    return out


# Cards a profile, "allow all" or a remembered answer may never turn into an automatic yes: with Braveheart OFF the person clicks
# (or taps on the phone). Braveheart (build 84) answers them through its restriction lines (bhlines.line_for_rule), except the two
# phone-only cards, which stay outside Braveheart. stack.install is "install a toolchain on this computer" (trigami/stack.py).
# admin.prompt (build 38a): a Windows administrator prompt is about to appear, or is waiting, for a command.
# admin.helper (build 38a, item 4d): the click that sends one install request to the optional admin helper service.
# browse.sensitive: a password or a payment (build 36); browse.ext_sensitive: posting, sending, a login form or an account change in the person's own browser (build 51)
DESKTOP_RULE = "desktop.act"  # build 69 (D3): a click, key press or text typed in another program; only a press at this computer's own screen answers it
PHONE_ONLY = bhlines.PHONE_ONLY
# Release 1.22.0 (security review C1): Braveheart never answers a Microsoft 365 send card, not even when it is switched on while the card waits
# (the policy refuses these calls while Braveheart is on, but a run that started with it off holds a card Braveheart could still answer).
# Braveheart's own lines and rules are untouched; this card simply is not one of the ones it answers. It stays until a person answers or it times out.
BRAVEHEART_NEVER = frozenset({"m365.outward"})
# Launch 2.0 (deep dive S8): one rule. A LOCKED card is never answered by "Don't ask again", "Stop asking in this chat" (allow all) or any
# other remembered answer. A card is locked when the policy marked it locked (Decision.locked: graph.write to Microsoft 365, office.shared,
# locked.secret_store, locked.harness_path, locked.mcp_path, exfil.after_read, ...) or when its rule is in NEVER_AUTO_RULES (the cards the
# harness raises itself, which have no Decision). PHONE_ONLY and BRAVEHEART_NEVER are subsets of it: the phone-only cards and the M365 send
# card are locked cards with one extra limit each. Braveheart is separate: it answers locked cards by its restriction lines (bhlines).
NEVER_AUTO_RULES = frozenset({"m365.outward", "doc.office_foreign", "stack.install", "browse.sensitive", "browse.ext_sensitive", "exfil.after_read", "admin.prompt", "admin.helper", "remote.enable_device", "wisdom.approve_device", "vault.fill", "vault.after", DESKTOP_RULE, FALLBACK_STEP_RULE, FALLBACK_FULL_RULE}) | PHONE_ONLY | BRAVEHEART_NEVER  # vault.fill (build 69, B5): a saved login typed into a page


def is_locked_card(rule: str, locked: bool) -> bool:
    """S8: whether a card is locked, so no remembered answer and no "allow all" may answer it."""
    rule = str(rule or "")
    return bool(locked) or rule in NEVER_AUTO_RULES or rule.startswith("locked.")
BH_BY = ("braveheart", "braveheart-wait")


class _Pending:
    def __init__(self, cid: str, run: str, payload: dict) -> None:
        self.id = cid
        self.run = run
        self.payload = payload
        self.event = threading.Event()
        self.approved = False
        self.by = ""  # how it ended: the user's name for it, "timeout", "cancel", ...
        self.choice = ""  # a choice card: the id of the button that was pressed ("" for no answer)
        self.args_ref: dict | None = None  # the caller's args dict: a private-mode card writes its Edit text back here
        self.rule = str(payload.get("rule") or "")
        self.tool = str(payload.get("tool") or "")
        self.line: str | None = None  # the Braveheart line that governs this card (None: none)
        self.go: str | None = None  # a choice card: the button id Braveheart may press ("" / None: it may not)
        self.fixed_s: float | None = None  # a card with its own timeout (phone-only): no Braveheart wait
        self.raised = time.monotonic()
        self.raised_wall = time.time()
        self.timeout_s = 0.0


class ConfirmBroker:
    def __init__(self, publish: Callable[[str, dict], object], *, timeout_s: float = DEFAULT_TIMEOUT_S,
                 audit_fn: Callable[[dict], None] | None = None) -> None:
        self._publish = publish
        self.timeout_s = timeout_s
        self._lock = threading.Lock()
        self._pending: dict[str, _Pending] = {}
        self._done: OrderedDict[str, None] = OrderedDict()
        self._closed = False
        self._listeners: list[Callable[[str, dict], object]] = []
        # "Don't ask again for this rule in this chat" and "Allow all for this chat": kept for one chat, never saved.
        self.auto_rules: set[str] = set()
        self.auto_all: bool = False
        self.scope: str = ""  # the chat id the remembered answers belong to
        self.braveheart: bool = False  # on: Braveheart answers the cards its restriction lines do not keep (see the module note)
        self.lines: bhlines.BHLines = bhlines.BHLines()  # the restriction lines; the app pushes the saved ones with set_lines
        self.last_by: dict[str, str] = {}  # run id -> how its last ask() card ended (see last_by_for)
        self.audit_fn = audit_fn  # called with {"event": "confirm_auto", run, rule, tool, by, approved} for every approval by Braveheart

    @property
    def approve_installs(self) -> bool:
        """1.9.2 name for "the line 'Ask before installing software' is off while Braveheart is on"."""
        with self._lock:
            return bool(self.braveheart and not self.lines.on("ask_installs"))

    def set_scope(self, chat_id: str) -> None:
        """Remembered answers belong to one chat: a different chat starts asking again."""
        with self._lock:
            if chat_id != self.scope:
                self.scope = chat_id
                self.auto_rules = set()
                self.auto_all = False

    def reset_run(self) -> None:
        """Forget the remembered answers (used when the chat changes, see set_scope)."""
        with self._lock:
            self.auto_rules = set()
            self.auto_all = False

    # ---- Braveheart and its lines ------------------------------------------------------------
    def _gate_on(self, p: _Pending) -> bool:
        """Braveheart is on and this card's line is ON (the card is shown). Caller holds the lock."""
        return bool(self.braveheart and p.line and self.lines.on(p.line) and p.fixed_s is None)

    def _wait_applies(self, p: _Pending) -> bool:
        """The no-answer rule will approve this card when it is not answered. Caller holds the lock."""
        return bool(self._gate_on(p) and self.lines.unanswered == "approve" and p.rule not in bhlines.NO_WAIT_APPROVE
                    and (not p.payload.get("choices") or p.go))

    def _duration(self, p: _Pending) -> float:
        """Seconds from the raise to the end of the wait: the short wait when it will approve, else the normal timeout."""
        if p.fixed_s is not None:
            return p.fixed_s
        return float(self.lines.wait_s) if self._wait_applies(p) else p.timeout_s

    def _can_auto(self, rule: str, line: str | None, choices) -> tuple[bool, str | None]:
        """(Braveheart may answer this card yes at once, the button it presses). Caller holds the lock; it only reads."""
        if rule in PHONE_ONLY or rule in BRAVEHEART_NEVER or not self.braveheart:
            return False, None
        if line is not None and self.lines.on(line):
            return False, None
        if not choices:
            return True, None
        go = bhlines.GO_AHEAD.get(rule)
        return (go in [c.get("id") for c in choices]), go

    def _audit_auto(self, run: str, rule: str, tool: str, by: str, approved: bool) -> None:
        fn = self.audit_fn
        if fn is None:
            return
        try:
            fn({"event": "confirm_auto", "run": run, "rule": rule, "tool": tool, "by": by, "approved": bool(approved)})
        except Exception:
            pass

    def set_lines(self, lines: bhlines.BHLines) -> None:
        """The restriction lines changed. With Braveheart on, a waiting card whose line is now OFF is answered yes now, and one whose
        wait changed gets its new deadline and is published again."""
        with self._lock:
            self.lines = lines.copy()
        self._refresh_pending()

    def set_braveheart(self, on: bool) -> None:
        """Braveheart on: a waiting card with no line, or a line that is OFF, is answered yes now; a card whose line is ON gets the short
        deadline (or keeps the normal one) and is published again. Off: every waiting card goes on to the normal timeout, counted from
        when it was raised, and then is denied."""
        with self._lock:
            self.braveheart = on
        self._refresh_pending()
        if on:  # build 69 (B5, Q1): every "yes for this chat" to a saved login is forgotten and every browser that received a fill is closed
            try:
                from .. import vault
                vault.on_braveheart(True)
            except Exception:
                pass

    def _refresh_pending(self) -> None:
        with self._lock:
            pend = list(self._pending.values())
            ready = [(p.id, p.go if p.payload.get("choices") else None) for p in pend if self._can_auto(p.rule, p.line, p.payload.get("choices"))[0]]
            republish = []
            for p in pend:
                if p.id in {i for i, _ in ready}:
                    continue
                wait = self._wait_applies(p)
                dur = self._duration(p)
                end_wall = p.raised_wall + dur
                if p.payload.get("bh_wait") != wait or abs(float(p.payload.get("deadline", 0)) - end_wall) > 0.5:
                    p.payload["bh_wait"] = wait
                    p.payload["deadline"] = end_wall
                    p.payload["timeout_s"] = dur
                    republish.append(dict(p.payload))
        for cid, go in ready:
            self._resolve(cid, True, "braveheart", {"choice": go} if go else None, audit=True,
                          only_if=lambda p: self._can_auto(p.rule, p.line, p.payload.get("choices"))[0])
        for payload in republish:
            self._publish("confirm", payload)
            self._notify("pending", payload)

    def installs_auto(self) -> bool:
        """True while Braveheart is on and the line "Ask before installing software" is off: a stack.install card is answered yes at once."""
        return self.approve_installs

    def set_approve_installs(self, on: bool) -> bool:
        """1.9.2 wrapper over the line ask_installs: "Approve installs too" is that line turned off. It only turns on while Braveheart is
        on (returns whether it is on now). Turning it on also answers any install card already waiting."""
        with self._lock:
            if on and not self.braveheart:
                return False
            new = self.lines.copy()
            new.lines["ask_installs"] = not bool(on)
        self.set_lines(new)
        return self.approve_installs

    def add_listener(self, fn: Callable[[str, dict], object]) -> None:
        """`fn("pending", payload)` when a confirm is raised and `fn("resolved", {id, run, approved, by})`
        when it ends, however it ends. Listeners only observe: they cannot answer except through
        `answer`, and one that raises is ignored. They must not block (the run thread calls them)."""
        with self._lock:
            if fn not in self._listeners:
                self._listeners.append(fn)

    def remove_listener(self, fn) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def _notify(self, kind: str, data: dict) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(kind, dict(data))
            except Exception:
                pass

    # ---- run thread ------------------------------------------------------------
    def make_callback(self, run_id: str, executor, is_canceled: Callable[[], bool] = lambda: False):
        """The 3-argument confirm callback for one run. `executor` supplies last_decision."""

        def confirm(tool: str, args: dict, reason: str) -> bool:
            return self._confirm(run_id, executor, is_canceled, tool, args, reason)

        # The run reads the restriction lines through its own callback when it starts (session.open_session): which protections to
        # keep under Braveheart and which lines to put in the audit header. A function, so a later change is seen by the next run.
        confirm.bh_lines = lambda: self.lines.copy()  # type: ignore[attr-defined]
        return confirm

    def _confirm(self, run_id, executor, is_canceled, tool, args, reason) -> bool:
        if self._closed or is_canceled():
            return False
        shown = describe_call(tool, args)
        if len(shown) > MAX_CONFIRM_CHARS:
            self._publish("agent", {"run": run_id, "kind": "warning", "data": {
                "message": f"declined: {clean(tool)} call is too large to review ({len(shown)} characters)"}})
            return False
        decision = getattr(executor, "last_decision", None)
        rule = getattr(decision, "rule", "") or ""
        diff = None
        if tool in ("write_file", "edit_file"):
            # Only confirm verdicts get here, so a denied path never has its contents read.
            try:
                if tool == "edit_file":  # build 81: the diff of the whole file as the edit would leave it
                    after = executor.toolbox.edit_preview(args)
                    diff = build_diff(executor.policy.guard, {"path": args.get("path"), "content": after}) if after is not None else None
                else:
                    diff = build_diff(executor.policy.guard, args)
            except Exception:
                diff = None
        base = rule.rsplit("+", 1)[-1]  # launch 2.0 (B8): a merged card "<outside rule>+<base rule>" names what its base names
        server = tool.split("__", 1)[0] if base.startswith("mcp.") and "__" in tool else ""
        # A network machine asked (1.21): the reason starts "<machine> as <account>:", and the card names it.
        machine = reason.split(":", 1)[0] if base.startswith("remote.") and " as " in reason.split(":", 1)[0] else ""
        return self._ask(run_id, is_canceled, tool, shown, reason, rule,
                         bool(getattr(decision, "locked", False)), diff, server, machine, args)

    def ask(self, run_id: str, tool: str, reason: str, rule: str,
            is_canceled: Callable[[], bool] = lambda: False) -> bool:
        """A synthetic confirm for something the harness itself wants to do (not an agent tool
        call), such as the recall probe. Same card, same timeout, default deny."""
        if self._closed or is_canceled():
            return False
        return self._ask(run_id, is_canceled, tool, "", reason, rule, rule in NEVER_AUTO_RULES, None)

    def ask_choice(self, run_id: str, tool: str, reason: str, rule: str, choices: list[tuple[str, str]],
                   is_canceled: Callable[[], bool] = lambda: False, still_wanted: Callable[[], bool] | None = None,
                   args_text: str = "") -> str:
        """A card with its own buttons, `choices` = [(id, label), ...] (build 38a: the Windows admin prompt alert).
        Returns the id that was pressed, or "" when nobody answered in time, the run was canceled, `still_wanted`
        turned false (the thing the card is about went away: the card closes itself) or Trigami closed. Only a rule in
        NEVER_AUTO_RULES may be used. With Braveheart off no setting or remembered answer can press a button; with Braveheart on,
        only its go-ahead button (bhlines.GO_AHEAD), by the line and the wait.
        Latent: a choice card whose rule has no GO_AHEAD entry is never answered by Braveheart (all four current choice rules are mapped)."""
        if rule not in NEVER_AUTO_RULES:
            raise ValueError("a choice card must use a locked rule")
        if self._closed or is_canceled():
            return ""
        pending = self._ask_pending(run_id, is_canceled, tool, args_text, reason, rule, True, None,
                                    choices=[{"id": i, "label": clean(lab)} for i, lab in choices], still_wanted=still_wanted)
        return pending.choice if pending is not None and pending.approved else ""

    def ask_screen_choice(self, run_id: str, tool: str, reason: str, rule: str, choices: list[tuple[str, str]],
                          is_canceled: Callable[[], bool] = lambda: False, args_text: str = "") -> str:
        """A locked choice card that only counts when it was answered at this computer's own screen (build 69, D3: desktop control).
        Returns the pressed choice id only when `pending.by` is "screen", or "braveheart" / "braveheart-wait" (build 84: Braveheart
        presses only the one-time "once", by the line "Ask before controlling the desktop"); any other answerer, no answer, a timeout, a
        cancel or a closed Trigami returns "". "Allow all" and a remembered answer can never press it."""
        if rule != DESKTOP_RULE or self._closed or is_canceled():
            return ""
        pending = self._ask_pending(run_id, is_canceled, tool, args_text, reason, rule, True, None,
                                    choices=[{"id": i, "label": clean(lab)} for i, lab in choices])
        if pending is None or not pending.approved or getattr(pending, "by", "") not in ("screen", *BH_BY):
            return ""
        return pending.choice or ""

    def ask_phone_only(self, run_id: str, tool: str, shown: str, reason: str, rule: str, machine: str,
                       timeout_s: float) -> bool:
        """A locked card that only counts when it was answered from the paired phone (build 61: turning a machine on from
        another device). An answer from any GUI, remembered answers and Braveheart all count as no. Default deny on timeout. Braveheart's
        lines never apply to these (item 225 leaves device trust outside Braveheart)."""
        if rule not in NEVER_AUTO_RULES or self._closed:
            return False
        pending = self._ask_pending(run_id, lambda: False, tool, shown, reason, rule, True, None, "", machine,
                                    timeout_s=float(timeout_s))
        return bool(pending is not None and pending.approved and pending.by == "phone")

    def _ask(self, run_id, is_canceled, tool, shown, reason, rule, locked, diff, server: str = "", machine: str = "",
             args: dict | None = None) -> bool:
        pending = self._ask_pending(run_id, is_canceled, tool, shown, reason, rule, locked, diff, server, machine, args)
        with self._lock:  # how this run's last card ended ("screen", "phone", "braveheart", "braveheart-wait", "timeout", ...); see last_by_for
            self.last_by[str(run_id)] = str(getattr(pending, "by", "") or "") if pending is not None else ""
            while len(self.last_by) > 200:
                self.last_by.pop(next(iter(self.last_by)))
        return bool(pending is not None and pending.approved)

    def last_by_for(self, run_id: str) -> str:
        """Build 84: who ended the last card `ask` (or a confirm) raised for this run: "screen", "phone", "braveheart" (at once),
        "braveheart-wait" (the wait approved it), "timeout", "cancel", "remembered" ... or "" when unknown. Read it right after
        `ask(...)` returns; ask's own return type stays bool."""
        with self._lock:
            return self.last_by.get(str(run_id), "")

    def _ask_pending(self, run_id, is_canceled, tool, shown, reason, rule, locked, diff, server: str = "", machine: str = "",
                     args: dict | None = None, choices: list | None = None, still_wanted=None, timeout_s: float | None = None):
        private = tool == "model_fallback" and isinstance(args, dict) and args.get("private") is True
        line = bhlines.line_for_rule(rule, locked, tool, private)
        with self._lock:
            bh = self.braveheart and rule not in PHONE_ONLY
            auto, go = self._can_auto(rule, line, choices) if bh else (False, None)
        if auto:  # Braveheart answers it yes at once: no line, or the line is OFF
            by = "braveheart"
            self._notify("resolved", {"id": "", "run": run_id, "approved": True, "by": by})
            self._audit_auto(run_id, rule, tool, by, True)
            done = _Pending("", run_id, {})
            done.approved, done.by, done.choice = True, by, go or ""
            return done
        if not bh and not private and not is_locked_card(rule, locked):  # S8: a locked card and a private hand-off are never remembered
            with self._lock:
                remembered = self.auto_all or (bool(rule) and rule in self.auto_rules)
            if remembered:
                self._notify("resolved", {"id": "", "run": run_id, "approved": True, "by": "remembered"})
                done = _Pending("", run_id, {})
                done.approved = True
                return done
        timeout = float(self.timeout_s if timeout_s is None else timeout_s)
        cid = secrets.token_hex(8)
        payload = {
            "run": run_id, "id": cid, "tool": clean(tool), "args_text": clean(shown), "reason": clean(reason),
            "rule": rule, "setting": setting_for(rule), "locked": locked,
            "diff": diff, "timeout_s": timeout, "deadline": time.time() + timeout, "bh_wait": False,
        }
        if server:
            payload["server"] = clean(server)  # an MCP server asked: the card names it
        if machine:
            payload["machine"] = clean(machine)  # a network machine is the target: the card names it
        if choices:
            payload["choices"] = choices  # the card shows these buttons instead of Allow and Deny
        if tool == "model_fallback" and isinstance(args, dict) and args.get("private") is True:
            payload["private"] = True  # only this card takes an edited text and the "don't ask again" tick
        pending = _Pending(cid, run_id, payload)
        pending.args_ref = args if payload.get("private") else None
        pending.line = line
        pending.timeout_s = timeout
        pending.fixed_s = timeout if rule in PHONE_ONLY else None  # a phone-only card has its own timeout and no Braveheart wait
        if choices:
            go_id = bhlines.GO_AHEAD.get(rule)
            pending.go = go_id if go_id in [c.get("id") for c in choices] else None
        with self._lock:
            if self._closed:
                return None
            self._pending[cid] = pending
            if pending.fixed_s is None:  # the card shows how long the wait is, and whether the end of it approves
                dur = self._duration(pending)
                payload["bh_wait"] = self._wait_applies(pending)
                payload["timeout_s"], payload["deadline"] = dur, pending.raised_wall + dur
        self._publish("confirm", payload)
        self._notify("pending", payload)
        # A cancel that landed between the first check and the insert above found nothing to resolve.
        if is_canceled():
            self._resolve(cid, False, "cancel")
        elif self._closed:
            self._resolve(cid, False, "shutdown")
        while not pending.event.is_set():
            with self._lock:
                left = pending.raised + self._duration(pending) - time.monotonic()
            if left <= 0:
                self._expire(cid)
                if pending.event.is_set():
                    break
                time.sleep(0.01)  # the state changed under us (the wait is not due yet): look again
                continue
            pending.event.wait(min(left, 0.5) if (still_wanted is not None or pending.fixed_s is None) else left)
            if still_wanted is not None and not pending.event.is_set():
                try:
                    wanted = bool(still_wanted())
                except Exception:
                    wanted = True
                if not wanted:
                    self._resolve(cid, False, "gone")
                elif is_canceled():
                    self._resolve(cid, False, "cancel")
        if tool == "model_fallback" and isinstance(args, dict):
            args["_resolved_by"] = getattr(pending, "by", "")  # build 48: the hand-off code tells a timeout from a "no"
        return pending

    # ---- HTTP threads ------------------------------------------------------------
    def answer(self, cid: str, approved: bool, by: str = "user", text: str | None = None,
               skip_chat: bool | None = None, remember_rule: bool = False, allow_all_run: bool = False,
               choice: str | None = None) -> None:
        """Raises KeyError for an unknown id and ConflictError for one already answered. `text` (an edited
        question) and `skip_chat` are for a private-mode hand-off card only: ValueError for any other."""
        with self._lock:
            pend = self._pending.get(cid)
            ids = [c.get("id") for c in (pend.payload.get("choices") or [])] if pend is not None else []
        if ids:  # a choice card is answered by one of its buttons, and never remembered
            if choice not in ids:
                raise ValueError("this question needs one of its choices: " + ", ".join(map(str, ids)))
            approved, remember_rule, allow_all_run = True, False, False
            if self._resolve(cid, True, by, {"choice": choice}):
                return
            raise ConflictError(cid)
        if choice is not None and pend is not None:
            raise ValueError("this question has no choices")
        extras = {}
        if text is not None:
            extras["edited"] = text[:MAX_EDIT_CHARS]
        if skip_chat is not None:
            extras["skip_chat"] = bool(skip_chat)
        if extras:
            with self._lock:
                pending = self._pending.get(cid)
                if pending is not None and pending.args_ref is None:
                    raise ValueError("only a private-mode hand-off card takes an edit or a skip")
        if approved and (remember_rule or allow_all_run):
            with self._lock:
                pending = self._pending.get(cid)
                rule = str(pending.payload.get("rule") or "") if pending is not None else ""
                if rule == DESKTOP_RULE:  # a desktop-control card is never remembered and never "allow all"
                    remember_rule = allow_all_run = False
                if pending is not None and is_locked_card(rule, bool(pending.payload.get("locked"))):
                    remember_rule = allow_all_run = False  # S8: a locked card is answered once; nothing is remembered from it
                if allow_all_run:
                    self.auto_all = True
                elif rule and remember_rule:
                    self.auto_rules.add(rule)
        if self._resolve(cid, bool(approved), by, extras):
            return
        with self._lock:
            if cid in self._done:
                raise ConflictError(cid)
        raise KeyError(cid)

    def _expire(self, cid: str) -> bool:
        """The wait ran out. Decided here, under the lock, from the state now: Braveheart still on, the line still ON, the setting
        "approve", and the card not a saved-login card: approved by "braveheart-wait". Otherwise (or when the short wait is not due
        yet, because something changed) as before: denied by "timeout" once the normal timeout is over."""
        def decide(p: _Pending):
            now = time.monotonic()
            if self._wait_applies(p):
                if now - p.raised + 0.005 < float(self.lines.wait_s):
                    return None
                return True, "braveheart-wait", ({"choice": p.go} if p.payload.get("choices") else None)
            if now - p.raised + 0.005 < self._duration(p):
                return None
            return False, "timeout", None
        return self._resolve(cid, False, "timeout", decide=decide)

    def _resolve(self, cid: str, approved: bool, by: str, extras: dict | None = None, *, decide=None, audit: bool = False,
                 only_if=None) -> bool:
        """End one pending card. `decide(pending)` (under the lock) may change the answer, or return None to leave the card waiting;
        `only_if(pending)` (under the lock) leaves it waiting when false. `audit` writes the Braveheart audit row."""
        with self._lock:
            pending = self._pending.get(cid)
            if pending is None:
                return False
            if only_if is not None and not only_if(pending):
                return False
            if decide is not None:
                got = decide(pending)
                if got is None:
                    return False
                approved, by, extras = got
            del self._pending[cid]
            pending.approved = approved
            pending.by = by
            if approved and extras and extras.get("choice"):
                pending.choice = str(extras["choice"])
            elif approved and extras and pending.args_ref is not None:
                pending.args_ref.update(extras)
            self._done[cid] = None
            while len(self._done) > _DONE_KEEP:
                self._done.popitem(last=False)
        pending.event.set()
        done = {"run": pending.run, "id": cid, "approved": approved, "by": by}
        if pending.choice:
            done["choice"] = pending.choice
        if audit or by in BH_BY:
            self._audit_auto(pending.run, pending.rule, pending.tool, by, approved)
        self._publish("confirm_resolved", done)
        self._notify("resolved", done)
        return True

    def cancel_all(self, by: str = "cancel") -> int:
        """Resolve every pending confirm as deny."""
        with self._lock:
            ids = list(self._pending)
        return sum(1 for cid in ids if self._resolve(cid, False, by))

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
        self.cancel_all("shutdown")
        from ..session import end_desktop_all  # build 69 (D3): the program closes, every desktop-control session ends
        end_desktop_all("app")

    def pending_payloads(self) -> list[dict]:
        with self._lock:
            return [dict(p.payload) for p in self._pending.values()]
