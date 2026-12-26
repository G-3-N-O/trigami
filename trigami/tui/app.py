"""The terminal view: a Textual app on top of `core.Backend`.

Rules this file keeps:

* Every string that came from a model, a tool, a server or a file is shown as a
  `rich.text.Text`, never as markup, so it cannot hide or fake part of an approval card.
* Approvals: Y allows, N or Esc denies, Enter never allows, and no time left means deny
  (the broker resolves it). Cards queue; the banner stays on screen over every screen.
* The red banner is the only red in the product.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from functools import partial

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import CommandPalette, DiscoveryHit, Hit, Hits, Provider
from textual.css.query import NoMatches
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widget import MountError, Widget
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.suggester import SuggestFromList
from textual.widgets import Button, Input, Markdown, OptionList, Select, Static, Switch, TabbedContent, TabPane, TextArea
from textual.widgets.option_list import Option

from .. import __version__, brand
from ..cli import clean
from . import theme as T
from .core import COMMANDS, Backend, TuiError, find_command, finish_check_line, parse_command, safety_lines, skill_page, skill_paste_line, summarize_call

MAX_ITEMS = 400
REPLY_KINDS = ("live", "assistant", "thought")  # model text: drawn as Markdown (see reply.py)
MAX_ARGS_SHOWN = 1500
MAX_DIFF_SHOWN = 40

SHORTCUTS = (
    ("Enter", "Send the task"),
    ("Esc", "Stop the running task"),
    ("Y / N", "Allow or deny an approval (Esc also denies; Enter never allows)"),
    ("?", "This list (when the box is empty)"),
    ("F1", "This list, any time"),
    ("Ctrl+K", "Search commands, settings and help"),
    ("Up / Down", "Earlier tasks you typed"),
    ("Ctrl+L", "Clear the screen"),
    ("Ctrl+Q", "Leave Trigami"),
)


class BusEvent(Message):
    """An event from the shared harness, posted from the run thread."""

    def __init__(self, kind: str, data: dict) -> None:
        super().__init__()
        self.kind, self.data = kind, data


@dataclass
class Item:
    kind: str  # user | assistant | thought | tool | note | warn | ok | live
    text: str
    status: str = ""
    extra: dict = field(default_factory=dict)


def _tokens(app) -> dict:
    return T.LIGHT if app.theme == T.THEME_NAMES["light"] else T.DARK


# ---- banner --------------------------------------------------------------------------------
class BannerBar(Static):
    """The braveheart / auto-allow banner. One on every screen, so it is never out of sight."""

    def on_mount(self) -> None:
        self.watch(self.app, "banner_lines", self._show, init=True)

    def _show(self, lines: list) -> None:
        self.display = bool(lines)
        text = Text()
        for i, line in enumerate(lines):
            text.append(("\n" if i else "") + clean(line))
        self.update(text)


# ---- the prompt ----------------------------------------------------------------------------------
class PromptInput(Input):
    BINDINGS = [Binding("up", "history(-1)", show=False), Binding("down", "history(1)", show=False)]

    def __init__(self, **kw) -> None:
        super().__init__(placeholder="Describe a task, or type / for commands", **kw)
        self.suggester = SuggestFromList([f"/{c.name}" for c in COMMANDS], case_sensitive=False)
        self._past: list[str] = []
        self._pos = 0

    def remember(self, text: str) -> None:
        if text and (not self._past or self._past[-1] != text):
            self._past.append(text)
        self._pos = len(self._past)

    def action_history(self, step: int) -> None:
        if not self._past:
            return
        self._pos = max(0, min(len(self._past), self._pos + step))
        self.value = self._past[self._pos] if self._pos < len(self._past) else ""
        self.cursor_position = len(self.value)

    def on_key(self, event: events.Key) -> None:
        if event.character == "?" and not self.value:
            event.stop()
            event.prevent_default()
            self.app.action_shortcuts()

    def on_paste(self, event: events.Paste) -> None:
        """A multi-line paste after /skill stays whole (one line, breaks written as \\n) instead of losing every line but the first."""
        text = event.text
        if "\n" not in text.strip("\r\n") or not (self.value.lstrip().lower().startswith("/skill") or text.lstrip().lower().startswith("/skill")):
            return  # anything else keeps the normal Input behavior
        event.stop()
        event.prevent_default()
        self.insert_text_at_cursor(skill_paste_line(text))


# ---- approvals --------------------------------------------------------------------------------------
def far_edit(payload: dict) -> tuple[str, str, str] | None:
    """(machine, path and the rest; old text; new text) of a remote_edit_file card, or None. A character that does not show, or that
    reorders the text around it, is written as [U+202E], as on the page."""
    if payload.get("tool") != "remote_edit_file":
        return None
    try:
        args = json.loads(payload.get("args_text") or "")
        old, new = args.pop("old_text"), args.pop("new_text")
    except (ValueError, KeyError, AttributeError, TypeError):
        return None
    if not (isinstance(old, str) and isinstance(new, str)):
        return None

    def seen(text: str) -> str:
        return "".join(f"[U+{ord(c):04X}]" if c not in "\n\t" and (unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") or c in "\u034f\u115f\u1160\u3164\uffa0") else c
                       for c in text.replace("\r\n", "\n"))

    return seen("; ".join(f"{k.replace('_', ' ')}: {v if isinstance(v, str) else json.dumps(v)}" for k, v in args.items())), seen(old), seen(new)


class KeyButton(Static):
    """A clickable label. Not focusable, so Enter can never press it."""

    def __init__(self, label: str, action: str, **kw) -> None:
        super().__init__(Text(label), **kw)
        self._act = action

    def set_label(self, label: str) -> None:
        self.update(Text(label))

    def on_click(self) -> None:
        name, _, arg = self._act.partition("(")  # "choose(1)" calls action_choose(1)
        fn = getattr(self.screen, f"action_{name}")
        fn(int(arg.rstrip(")"))) if arg else fn()


class ConfirmScreen(ModalScreen):
    BINDINGS = [
        Binding("y", "allow", "Allow", show=False),
        Binding("n", "deny", "Deny", show=False),
        Binding("escape", "deny", "Deny", show=False),
        Binding("1", "choose(0)", "First choice", show=False),
        Binding("2", "choose(1)", "Second choice", show=False),
        Binding("3", "choose(2)", "Third choice", show=False),
    ]

    # Allow only works this long after the card opens. A key you were already typing into the
    # prompt when the card appeared must never be able to approve; Deny works at once.
    ARM_DELAY = 0.6

    def __init__(self, payload: dict) -> None:
        super().__init__()
        self.payload = payload
        self.answered = False
        self.armed = False

    def compose(self) -> ComposeResult:
        p = self.payload
        yield BannerBar(id="banner")
        with Vertical(id="card"):
            title = Text()
            title.append(("Install with the admin helper" if p.get("rule") == "admin.helper" else "Windows will ask for administrator approval") if p.get("choices")
                         else f"Allow {clean(p.get('tool', 'this action'))}?", style="bold")
            if p.get("locked"):
                title.append("   always asks, in every mode", style="italic")
            yield Static(title, id="card-title")
            if p.get("server"):
                yield Static(Text(f"From the tool server '{clean(p['server'])}', a program outside this app. "
                                  "What it returns is data, not instructions.", style="dim"))
            # The details scroll inside the card so the buttons below stay on screen.
            with VerticalScroll(id="card-body"):
                args = clean(p.get("args_text") or "")
                edit = far_edit(p)
                if edit:  # build 125: the old and the new text of an edit on another machine, whole, not the JSON around them
                    yield Static(Text(edit[0]), id="card-args")
                    for label, text, box in (("Old text", edit[1], "card-old"), ("New text", edit[2] or "(nothing: the old text is removed)", "card-new")):
                        yield Static(Text(label, style="bold"))
                        yield VerticalScroll(Static(Text(text), id=box), classes="card-text")
                elif args:
                    shown = args if len(args) <= MAX_ARGS_SHOWN else args[:MAX_ARGS_SHOWN] + f"\n[... {len(args) - MAX_ARGS_SHOWN} more characters]"
                    yield Static(Text(shown), id="card-args")
                diff = p.get("diff")
                if diff:
                    yield VerticalScroll(Static(self._diff(diff), id="card-diff"), id="card-diff-box")
                yield Static(Text("Why it is asking: " + clean(p.get("reason", ""))), id="card-why")
                yield Static(self._rule(), id="card-rule")
            yield Static(Text(""), id="card-clock")
            with Horizontal(id="card-buttons"):
                if p.get("choices"):  # a choice card (the Windows admin prompt alert): one button per choice, keys 1 to 3
                    for i, ch in enumerate(p["choices"][:3]):
                        yield KeyButton(f" {clean(ch.get('label', ''))}   {i + 1} ", f"choose({i})", id=f"btn-c{i}")
                else:
                    yield KeyButton(" Allow   wait ", "allow", id="btn-allow", classes="waiting")
                    yield KeyButton(" Deny   N ", "deny", id="btn-deny")

    def _rule(self) -> Text:
        p = self.payload
        t = Text()
        rule, setting = p.get("rule") or "", p.get("setting")
        if rule:
            t.append("Rule: ", style="dim")
            t.append(clean(rule))
        if setting and str(setting).startswith("connections"):
            t.append("   Change it in /settings connections", style="dim")
        elif setting:
            t.append("   Change it in /settings > Safety", style="dim")
        elif rule:
            t.append("   No setting changes this one", style="dim")
        return t

    def _diff(self, diff: dict) -> Text:
        out = Text()
        if diff.get("skipped"):
            why = {"sensitive": "a secret-looking file, so its contents are not shown",
                   "too_large": "too large to show", "binary": "not text"}.get(diff["skipped"], "not shown")
            out.append(f"{clean(diff.get('path', ''))}: {why} ({diff.get('new_size', 0)} bytes)", style="dim")
            return out
        out.append(f"{clean(diff.get('path', ''))}  ", style="bold")
        out.append("new file" if not diff.get("old_exists") else "changes", style="dim")
        lines = clean(diff.get("unified", "")).splitlines()
        tk = _tokens(self.app)
        for line in lines[:MAX_DIFF_SHOWN]:
            style = tk["teal"] if line.startswith("+") and not line.startswith("+++") else (
                tk["coral"] if line.startswith("-") and not line.startswith("---") else tk["faint"])
            out.append("\n" + line, style=style)
        if len(lines) > MAX_DIFF_SHOWN:
            out.append(f"\n... {len(lines) - MAX_DIFF_SHOWN} more lines", style="dim")
        return out

    def on_mount(self) -> None:
        self.set_interval(0.5, self._tick)
        self.set_timer(self.ARM_DELAY, self._arm)
        self._tick()
        self._fit()

    def on_resize(self, _event=None) -> None:
        self._fit()

    def _fit(self) -> None:
        """Cap the scrolling details so title, clock and buttons always fit in the window."""
        try:
            banner = self.query_one("#banner").outer_size.height
            # card border 2 + margin-top 1 + title 1 + clock (margin 1 + 1) + buttons (margin 1 + 3)
            room = self.size.height - banner - 1 - 2 - 1 - 2 - 4
            self.query_one("#card-body").styles.max_height = max(3, room)
        except Exception:
            pass

    def _arm(self) -> None:
        self.armed = True
        if self.payload.get("choices"):
            return
        self.query_one("#btn-allow", KeyButton).set_label(" Allow   Y ")
        self.query_one("#btn-allow").remove_class("waiting")

    def _tick(self) -> None:
        left = max(0, int(self.payload.get("deadline", 0) - time.time() + 0.99))
        self.query_one("#card-clock", Static).update(Text(f"No answer in {left} s means deny", style="dim"))

    def action_allow(self) -> None:
        if self.armed and not self.payload.get("choices"):
            self._finish(True)

    def action_deny(self) -> None:
        if not self.payload.get("choices"):  # a choice card is answered by its buttons only (Esc never skips it)
            self._finish(False)

    def action_choose(self, index: int) -> None:
        choices = self.payload.get("choices") or []
        if self.armed and 0 <= index < len(choices):
            self._finish(str(choices[index].get("id")))

    def _finish(self, approved) -> None:
        if not self.answered:
            self.answered = True
            self.dismiss(approved)

    def resolved_elsewhere(self) -> None:
        """Answered by timeout, cancel or another front end: close without answering."""
        if not self.answered:
            self.answered = True
            self.dismiss(None)


class ApproveLaunchScreen(ModalScreen):
    """Approving a program to run. Shows exactly what will start; only typing the word 'run' approves."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, server: dict) -> None:
        super().__init__()
        self.server = server

    def compose(self) -> ComposeResult:
        plan = self.server["plan"]
        yield BannerBar(id="banner")
        with Vertical(id="card"):
            yield Static(Text(f"Let '{clean(self.server['name'])}' run on this computer?", style="bold"), id="card-title")
            with VerticalScroll(id="card-body"):
                yield Static(Text("Turning this server on starts this program as you, with your files and network. "
                                  "Approve only a program you trust. If the command, its folder or the program file "
                                  "changes, you are asked again."))
                yield Static(Text("Program: " + clean(plan["program"]) + "\nArguments: " + clean(str(plan["args"]))
                                  + "\nFolder: " + clean(plan["cwd"])
                                  + "\nVariables passed: " + (", ".join(plan["env_names"]) or "(none)")), id="card-args")
            yield Input(placeholder="type run and press Enter to approve, Esc to cancel", id="approve-word")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.value.strip().lower() != "run":
            self.dismiss(False)
            return
        try:
            self.app.backend.api("POST", f"/api/mcp/servers/{self.server['name']}/approve",
                                 {"digest": self.server["plan"]["digest"], "confirmed": True})
        except TuiError as exc:
            self.app.note(f"Not approved: {exc}", "warn")
            self.dismiss(False)
            return
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


# ---- help and shortcuts ------------------------------------------------------------------------------------
class HelpScreen(ModalScreen):
    BINDINGS = [Binding("escape", "close", "Close"), Binding("q", "close", "Close", show=False)]

    def __init__(self, topics: list[dict], slug: str | None = None) -> None:
        super().__init__()
        self.topics = topics
        self.slug = slug or (topics[0]["slug"] if topics else "")

    def compose(self) -> ComposeResult:
        yield BannerBar(id="banner")
        with Horizontal(id="help-body"):
            ol = OptionList(*[Option(Text(t["title"]), id=t["slug"]) for t in self.topics], id="help-list")
            yield ol
            with VerticalScroll(id="help-page"):
                yield Markdown("", id="help-md")
        yield Static(Text("Up and Down choose a topic. Esc closes.", style="dim"), id="help-foot")

    async def on_mount(self) -> None:
        ol = self.query_one("#help-list", OptionList)
        for i, t in enumerate(self.topics):
            if t["slug"] == self.slug:
                ol.highlighted = i
        ol.focus()
        await self._load(self.slug)

    async def _load(self, slug: str) -> None:
        if not slug:
            return
        try:
            body = self.app.backend.help_page(slug)
        except TuiError as exc:
            body = f"Could not load this topic: {exc}"
        await self.query_one("#help-md", Markdown).update(body)
        self.query_one("#help-page").scroll_home(animate=False)

    async def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id:
            await self._load(str(event.option.id))

    def action_close(self) -> None:
        self.dismiss(None)


class ShortcutsScreen(ModalScreen):
    BINDINGS = [Binding("escape", "close", show=False), Binding("q", "close", show=False),
                Binding("question_mark", "close", show=False), Binding("f1", "close", show=False)]

    def compose(self) -> ComposeResult:
        yield BannerBar(id="banner")
        with Vertical(id="shortcuts-card"):
            title = Text("Keyboard shortcuts", style="bold")
            title.append("    Esc closes", style="dim")
            yield Static(title, id="shortcuts-title")
            body = Text()
            for keys, what in SHORTCUTS:
                body.append(f"{keys:<12}", style="bold")
                body.append(f"{what}\n")
            body.append("\nCommands\n", style="bold")
            for c in COMMANDS:
                body.append(f"{c.usage:<20}", style="bold")
                body.append(f"{c.summary}\n")
            yield VerticalScroll(Static(body), id="shortcuts-scroll")

    def action_close(self) -> None:
        self.dismiss(None)


class SkillScreen(ModalScreen):
    """/skill NAME: a skill laid out to read (name, status, source, description, files, the SKILL.md text), scrollable."""
    BINDINGS = [Binding("escape", "close", show=False), Binding("q", "close", show=False)]

    def __init__(self, page: str) -> None:
        super().__init__()
        self.page = page

    def compose(self) -> ComposeResult:
        yield BannerBar(id="banner")
        with Vertical(id="skill-card"):
            yield Static(Text("Skill    Up, Down and PageUp, PageDown scroll    Esc closes", style="dim"), id="skill-title")
            yield VerticalScroll(Static(Text(self.page), id="skill-text"), id="skill-scroll")

    def on_mount(self) -> None:
        self.query_one("#skill-scroll").focus()

    def action_close(self) -> None:
        self.dismiss(None)


class SkillEditScreen(ModalScreen):
    """/skill with no name: a small editor for a skill you write yourself. Line 1 is `name: one-line description`, the steps follow."""
    BINDINGS = [Binding("escape", "cancel", show=False), Binding("ctrl+s", "save", show=False)]

    def compose(self) -> ComposeResult:
        yield BannerBar(id="banner")
        with Vertical(id="skill-edit-card"):
            yield Static(Text("New skill    Ctrl+S saves    Esc cancels", style="dim"), id="skill-edit-title")
            yield Static(Text("First line: name: one-line description. Then the steps, one per line."), id="skill-edit-help")
            yield TextArea("", id="skill-edit-text")

    def on_mount(self) -> None:
        self.query_one("#skill-edit-text", TextArea).focus()

    def action_save(self) -> None:
        self.dismiss(self.query_one("#skill-edit-text", TextArea).text)

    def action_cancel(self) -> None:
        self.dismiss(None)


# ---- settings -----------------------------------------------------------------------------------------------------------
class SettingsScreen(ModalScreen):
    BINDINGS = [Binding("escape", "close", "Close")]
    TABS = ("general", "safety", "models", "connections", "license", "advanced", "about")

    def __init__(self, tab: str = "general") -> None:
        super().__init__()
        self.tab = tab if tab in self.TABS else "general"

    def compose(self) -> ComposeResult:
        b: Backend = self.app.backend
        ui = b.api("GET", "/api/ui")
        adv = b.api("GET", "/api/advanced")
        yield BannerBar(id="banner")
        with Vertical(id="settings-card"):
            yield Static(Text("Settings", style="bold"), id="settings-title")
            with TabbedContent(initial=self.tab, id="settings-tabs"):
                with TabPane("General", id="general"):
                    yield Static(Text("Theme"), classes="lab")
                    yield Select([("Dark", "dark"), ("Light", "light"), ("Follow the computer (dark here)", "system")],
                                 value=ui["theme"], allow_blank=False, id="set-theme")
                    yield Static(Text("Advanced view (activity panel and details)"), classes="lab")
                    yield Switch(value=bool(ui["advanced"]), id="set-advanced")
                    yield Static(Text("Theme and the advanced view are shared with the app window.", style="dim"))
                with TabPane("Safety", id="safety"):
                    yield VerticalScroll(Static(Text(""), id="safety-lines"), id="safety-scroll")
                with TabPane("Models", id="models"):
                    yield OptionList(id="model-list")
                    yield Static(Text("Enter picks a model for the next task.", style="dim"))
                with TabPane("Connections", id="connections"):
                    yield Static(Text("Tool servers (MCP). Each is a program that runs as you. Off until you approve and turn it on; "
                                      "every use asks first."), classes="lab")
                    with TabbedContent(initial="mcp-p-servers", id="mcp-tabs"):
                        with TabPane("Servers", id="mcp-p-servers"):
                            with VerticalScroll(classes="mcp-pane"):
                                yield Static(Text(""), id="mcp-budget")
                                yield OptionList(id="mcp-list")
                                with VerticalScroll(id="mcp-detail-box"):
                                    yield Static(Text("No tool servers yet."), id="mcp-detail")
                                with Horizontal(id="mcp-buttons"):
                                    yield Button("Approve", id="mcp-approve")
                                    yield Button("Turn on/off", id="mcp-toggle")
                                    yield Button("Test", id="mcp-test")
                                    yield Button("Remove", id="mcp-remove")
                                with Horizontal(id="mcp-buttons2"):
                                    yield Button("Show log", id="mcp-log")
                                    yield Button("Install", id="mcp-install")
                                yield Input(placeholder="variable or header name to set a secret for", id="mcp-secret-name")
                                yield Input(placeholder="secret value (hidden; empty clears it)", password=True, id="mcp-secret-value")
                                yield Button("Set secret", id="mcp-secret-set")
                                yield Input(placeholder="tool name from the list above", id="mcp-tool")
                                yield Input(placeholder="tools to turn OFF for this server, comma separated (empty: all on)", id="mcp-off")
                                yield Button("Save tools", id="mcp-off-set")
                                with Horizontal(id="mcp-allow-buttons"):
                                    yield Button("Always allow", id="mcp-allow")
                                    yield Button("Ask again", id="mcp-revoke")
                        with TabPane("Popular", id="mcp-p-popular"):
                            with VerticalScroll(classes="mcp-pane"):
                                yield Input(placeholder="search popular servers", id="mcp-cat-search")
                                yield OptionList(id="mcp-cat-list")
                                yield Static(Text("Pick a server above."), id="mcp-cat-detail")
                                yield Input(id="mcp-cat-in1")
                                yield Input(id="mcp-cat-in2")
                                yield Button("Add", id="mcp-cat-add")
                        with TabPane("Paste", id="mcp-p-paste"):
                            with VerticalScroll(classes="mcp-pane"):
                                yield Static(Text("Paste a server snippet (Claude Desktop, VS Code, Cursor, or a plain command)."),
                                             classes="lab")
                                yield TextArea("", id="mcp-paste-text")
                                yield Button("Read it", id="mcp-paste-read")
                                yield Static(Text(""), id="mcp-paste-cands")
                                yield Input(placeholder="Which to add (numbers, or all)", id="mcp-paste-picks")
                                yield Button("Add", id="mcp-paste-add")
                        with TabPane("Desktop", id="mcp-p-desktop"):
                            with VerticalScroll(classes="mcp-pane"):
                                yield Button("From Claude Desktop", id="mcp-desk-read")
                                yield Static(Text(""), id="mcp-desk-cands")
                                yield Input(placeholder="Which to add (numbers, or all)", id="mcp-desk-picks")
                                yield Button("Add", id="mcp-desk-add")
                        with TabPane("Remote", id="mcp-p-remote"):
                            with VerticalScroll(classes="mcp-pane"):
                                yield Static(Text("Add a server that runs elsewhere (an https address)."), classes="lab")
                                yield Input(placeholder="name (lowercase letters, digits, dashes)", id="mcp-r-name")
                                yield Input(placeholder="address (https://...)", id="mcp-r-url")
                                yield Input(placeholder="header NAMES, comma separated (values are set afterward)", id="mcp-r-headers")
                                yield Button("Add", id="mcp-r-add")
                        with TabPane("Program", id="mcp-p-program"):
                            with VerticalScroll(classes="mcp-pane"):
                                yield Static(Text("Add a server (it stays off until you approve it)"), classes="lab")
                                yield Input(placeholder="name (lowercase letters, digits, dashes)", id="mcp-name")
                                yield Input(placeholder="program (on PATH, or a full path)", id="mcp-cmd")
                                yield Input(placeholder="arguments (quote any that contain spaces)", id="mcp-args")
                                yield Input(placeholder="environment variable NAMES, comma separated (values stay out of files)", id="mcp-envs")
                                yield Button("Add", id="mcp-add")
                    yield Static(Text(""), id="mcp-msg")
                with TabPane("License", id="license"):
                    yield VerticalScroll(Static(Text(""), id="lic-lines"), id="lic-scroll")
                    yield Input(placeholder="paste your license key", id="lic-key")
                    with Horizontal(id="lic-buttons"):
                        yield Button("Activate", id="lic-activate")
                        yield Button("Start trial", id="lic-trial")
                        yield Button("Check now", id="lic-check")
                        yield Button("Remove from this PC", id="lic-deactivate")
                    yield Static(Text(""), id="lic-msg")
                with TabPane("Advanced", id="advanced"):
                    yield Static(Text("Steps per task (1 to 500)"), classes="lab")
                    yield Input(str(adv["max_steps"]), id="adv-max-steps")
                    yield Static(Text("Compact history at percent of the window (10 to 95, empty for automatic)"),
                                 classes="lab")
                    yield Input("" if adv["compact_at"] is None else str(adv["compact_at"]), id="adv-compact")
                    yield Static(Text("Seconds before an unanswered approval is denied"), classes="lab")
                    yield Input(str(adv["confirm_timeout_s"]), id="adv-timeout")
                    yield Static(Text("Test long-context recall at the start of a run (slow)"), classes="lab")
                    yield Switch(value=bool(adv["probe_recall"]), id="adv-recall")
                    yield Static(Text("Install new tools for: off = Just me (no administrator prompt), on = Everyone on this PC (Windows asks for approval)"), classes="lab")
                    yield Switch(value=adv.get("install_scope") == "machine", id="adv-install-scope")
                    yield Static(Text("Press Enter in a box to save it."), id="adv-msg", classes="lab")
                with TabPane("About", id="about"):
                    yield Static(Text(""), id="about-lines")
            yield Static(Text("Tab moves between settings. Esc closes.", style="dim"))

    def on_mount(self) -> None:
        b: Backend = self.app.backend
        try:
            policy = b.api("GET", "/api/policy")
            lines = safety_lines(policy)
            lines.append("")
            lines.append("To change these, use the Safety tab in the app window, or edit the policy file above.")
            lines.append("Changes apply from the next task. Type /sandbox on|off or /braveheart on|off in the chat, or start with: trigami tui --braveheart")
            self.query_one("#safety-lines", Static).update(Text("\n".join(lines)))
        except TuiError as exc:
            self.query_one("#safety-lines", Static).update(Text(f"Could not read the policy: {exc}"))
        snap = b.snapshot()
        ol = self.query_one("#model-list", OptionList)
        self.model_labels = snap.get("model_labels") or {}
        for m in snap["models"]:
            mark = "● " if m["name"] == snap["model"] else "  "
            where = "on another computer" if m.get("remote") else f"{m['protocol']}, {m['tool_mode']} tools"
            ol.add_option(Option(Text(f"{mark}{self.model_labels.get(m['name'], m['name'])}   {where}"), id=m["name"]))
        self.mcp_servers: dict[str, dict] = {}
        self.mcp_pick = ""
        self.mcp_logs: dict[str, str] = {}
        self.mcp_shown = ""
        self.mcp_install_armed = False
        self.mcp_timer = None
        self.mcp_cat: dict = {}
        self.mcp_cat_pick = ""
        self.mcp_cands: dict[str, list] = {"paste": [], "desktop": []}
        self.mcp_paste_text = ""
        self.refresh_mcp()
        self.load_cat()
        self.show_license()
        about = b.about_lines() + [f"Config folder: {b.app.home}", f"Project folder: {b.app.workspace}"]
        self.query_one("#about-lines", Static).update(Text("\n".join(clean(x) for x in about)))

    # ---- connections (MCP tool servers, ARCHITECTURE 1.25) ----
    def mcp_say(self, text: str, bad: bool = False) -> None:
        self.query_one("#mcp-msg", Static).update(Text(text, style=_tokens(self.app)["coral"] if bad else ""))

    def refresh_mcp(self) -> None:
        try:
            data = self.app.backend.api("GET", "/api/mcp")
            servers = data["servers"]
        except TuiError as exc:
            self.mcp_say(f"Could not read the tool servers: {exc}", True)
            return
        b = data.get("budget") or {}
        self.query_one("#mcp-budget", Static).update(Text(clean(b["text"]) if b.get("warn") else "", style=_tokens(self.app)["coral"]))
        self.mcp_servers = {s["name"]: s for s in servers}
        ol = self.query_one("#mcp-list", OptionList)
        ol.clear_options()
        for s in servers:
            ol.add_option(Option(Text(f"{s['name']}   {self.mcp_state(s)}"), id=s["name"]))
        if self.mcp_pick not in self.mcp_servers:
            self.mcp_pick = next(iter(self.mcp_servers), "")
        self.show_mcp()

    @staticmethod
    def mcp_state(s: dict) -> str:
        if s.get("plan_error"):
            return "problem"
        if not s["approved"]:
            return "needs approval"
        return "on" if s["enabled"] else "off"

    def show_mcp(self) -> None:
        detail = self.query_one("#mcp-detail", Static)
        inst = self.query_one("#mcp-install", Button)
        s = self.mcp_servers.get(self.mcp_pick)
        if s is None:
            detail.update(Text("No tool servers yet."))
            inst.display = False
            return
        plan = s.get("plan") or {}
        st = s.get("status") or {}
        state = st.get("state") or ("running" if s.get("running") else "stopped" if s["enabled"] else "off")
        status = "failed: " + clean(st.get("reason", "")) if state == "failed" else state
        lines = [f"{s['name']}: {self.mcp_state(s)}", "Status: " + status]
        if s.get("url"):
            lines.append("Address: " + clean(s["url"]))
            lines.append("Header names: " + (", ".join(s.get("header_names", [])) or "(none)"))
        else:
            lines.append("Program: " + clean(plan.get("program", s["command"])))
            lines.append("Arguments: " + clean(str(plan.get("args", s["args"]))))
            lines.append("Variables passed: " + (", ".join(s["env_names"]) or "(none)"))
        for kind, group in (("Variable", s.get("env") or {}), ("Header", s.get("headers") or {})):
            for n, has in group.items():
                lines.append(f"  {kind} {clean(n)}  Secrets: {'set' if has else 'not set'}")
        if s.get("plan_error"):
            lines.append("Problem: " + clean(s["plan_error"]))
        fix = s.get("fix") or {}
        if fix:
            lines.append(clean(fix.get("text", "")))
        tools = s.get("tools", [])
        off = [t["tool"] for t in tools if t.get("enabled") is False]
        if tools:
            lines.append(f"Tools on: {len(tools) - len(off)} of {len(tools)}" + (f"   Off: {', '.join(clean(n) for n in off)}" if off else ""))
        for t in tools:
            mark = ("   [OFF]" if t.get("enabled") is False else "") + ("   [always allow]" if t["always_allow"] else "")
            lines.append(f"  {clean(t['name'])}{mark}: {clean(t['description'])[:120]}")
        if s["name"] in self.mcp_logs:
            lines.append("Log (secrets hidden):")
            lines.append(self.mcp_logs[s["name"]] or "(empty)")
        detail.update(Text("\n".join(lines)))
        if self.mcp_shown != s["name"]:  # a different server: reset the one-press-more install and suggest a secret name
            self.mcp_shown = s["name"]
            self.mcp_install_armed = False
            names = [*(s.get("env") or {}), *(s.get("headers") or {})]
            unset = [n for n in names if not ((s.get("env") or {}).get(n) or (s.get("headers") or {}).get(n))]
            self.query_one("#mcp-secret-name", Input).value = (unset or names or [""])[0]
        can = bool(fix.get("can_install"))
        inst.display = can
        if can:
            inst.label = (f"Press again to install {fix['label']}" if self.mcp_install_armed else f"Install {fix['label']}")

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "mcp-list" and event.option.id:
            self.mcp_pick = str(event.option.id)
            self.show_mcp()
        elif event.option_list.id == "mcp-cat-list" and event.option.id:
            self.mcp_cat_pick = str(event.option.id)
            self.show_cat()

    # ---- popular servers, paste, Claude Desktop, remote (build 41) ----
    RUNNER_OF = {"npx": "node", "node": "node", "uvx": "uv", "uv": "uv"}

    def load_cat(self) -> None:
        try:
            self.mcp_cat = self.app.backend.api("GET", "/api/mcp/catalog")
        except TuiError as exc:
            self.mcp_say(str(exc), True)
            return
        self.fill_cat()

    def fill_cat(self) -> None:
        q = self.query_one("#mcp-cat-search", Input).value.strip().lower()
        ol = self.query_one("#mcp-cat-list", OptionList)
        ol.clear_options()
        shown = []
        for e in self.mcp_cat.get("servers", []):
            hay = " ".join([e["title"], e["description"], e["category"], *e["keywords"]]).lower()
            if all(w in hay for w in q.split()):
                shown.append(e)
                ol.add_option(Option(Text(f"{clean(e['title'])}: {clean(e['description'])[:70]}"), id=e["id"]))
        if self.mcp_cat_pick not in {e["id"] for e in shown}:
            self.mcp_cat_pick = shown[0]["id"] if shown else ""
        self.show_cat()

    def cat_entry(self) -> dict | None:
        return next((e for e in self.mcp_cat.get("servers", []) if e["id"] == self.mcp_cat_pick), None)

    def show_cat(self) -> None:
        e = self.cat_entry()
        ins = [self.query_one("#mcp-cat-in1", Input), self.query_one("#mcp-cat-in2", Input)]
        if e is None:
            self.query_one("#mcp-cat-detail", Static).update(Text("Nothing matches."))
            for w in ins:
                w.display = False
            return
        runners = self.mcp_cat.get("runners", {})
        lines = [clean(e["title"]) + ": " + clean(e["description"])]
        needs = [n for n in e["needs"] if n != "none"]
        if needs:
            names = {"node": "Node.js", "uv": "uv"}
            for n in needs:
                lines.append(f"Needs {names.get(n, n)}: " + ("installed" if runners.get(n) else "not installed"))
        else:
            lines.append("Needs nothing installed.")
        lines.append("Safety: " + clean(e["safety"]))
        if e.get("note"):
            lines.append(clean(e["note"]))
        self.query_one("#mcp-cat-detail", Static).update(Text("\n".join(lines)))
        for i, w in enumerate(ins):
            if i < len(e["inputs"]):
                inp = e["inputs"][i]
                w.display = True
                w.password = inp["kind"].startswith("secret")
                w.placeholder = clean(inp["label"]) + (" (" + clean(inp["hint"]) + ")" if inp["hint"] else "")
                w.value = ""
            else:
                w.display = False

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "mcp-cat-search" and hasattr(self, "mcp_cat"):
            self.fill_cat()

    @staticmethod
    def cand_text(cands: list, errors: list) -> str:
        lines = []
        for i, c in enumerate(cands, 1):
            where = clean(c["url"]) if c["transport"] == "http" else clean((c["command"] + " " + " ".join(c["args"])).strip())[:100]
            lines.append(f"{i}. {clean(c['name'])}: {where}")
            for kind, grp in (("Variable", c.get("env") or {}), ("Header", c.get("headers") or {})):
                for n, v in grp.items():
                    lines.append(f"   {kind} {clean(n)}: " + ("value found: will be saved to the secret store"
                                                           if v.get("has_value") else "no value yet"))
            lines += [f"   Warning: {clean(w)}" for w in c["warnings"]]
            lines += [f"   Problem: {clean(p)}" for p in c["problems"]]
        lines += [f"Problem: {clean(e)}" for e in errors]
        return "\n".join(lines) or "Nothing found."

    @staticmethod
    def pick_list(text: str, cands: list) -> list[dict]:
        t = text.strip().lower()
        if t == "all":
            idx = [i for i, c in enumerate(cands) if not c["problems"]]
        else:
            idx = [int(n) - 1 for n in re.findall(r"\d+", t)]
        if not idx:
            raise ValueError("Type the numbers to add (like 1,3), or all.")
        for i in idx:
            if not 0 <= i < len(cands):
                raise ValueError(f"There is no number {i + 1} in the list.")
            if cands[i]["problems"]:
                raise ValueError(f"Number {i + 1} has a problem and cannot be added.")
        return [{"key": cands[i]["key"]} for i in dict.fromkeys(idx)]

    def import_done(self, box: str, results: list) -> int:
        lines, ok = [], 0
        for r in results:
            if r.get("ok"):
                ok += 1
                lines.append(f"Added {clean(r['name'])}. It is off until you approve it.")
                lines += [f"   Warning: {clean(w)}" for w in r.get("warnings", [])]
                if r.get("missing_secrets"):
                    lines.append("   Still needed: " + ", ".join(clean(n) for n in r["missing_secrets"])
                                 + ". Set it on the Servers tab, then approve and test.")
            else:
                lines.append(f"{clean(r.get('name') or r.get('key', ''))}: {clean(r.get('error', 'could not be added'))}")
        self.query_one(box, Static).update(Text("\n".join(lines)))
        return ok

    def mcp_flow(self, bid: str) -> bool:
        """The build 41 buttons. True when the id was one of them."""
        api = self.app.backend.api
        flows = {"mcp-log", "mcp-install", "mcp-secret-set", "mcp-cat-add", "mcp-paste-read", "mcp-paste-add",
                 "mcp-desk-read", "mcp-desk-add", "mcp-r-add"}
        if bid not in flows:
            return False
        name = self.mcp_pick
        try:
            if bid in ("mcp-log", "mcp-install", "mcp-secret-set") and name not in self.mcp_servers:
                raise ValueError("Pick a server in the list first.")
            if bid == "mcp-log":
                self.mcp_logs[name] = clean(api("GET", f"/api/mcp/servers/{name}/log")["log"])[-1500:]
                self.show_mcp()
                return True
            if bid == "mcp-install":
                fix = self.mcp_servers[name].get("fix") or {}
                if not fix.get("can_install"):
                    raise ValueError("Nothing to install for this server.")
                if not self.mcp_install_armed:
                    self.mcp_install_armed = True
                    self.show_mcp()
                    self.mcp_say(f"Installs {fix['label']} for this user only. Press the button again to confirm.")
                    return True
                self.mcp_install_armed = False
                api("POST", "/api/mcp/install-runner", {"tool": fix["tool"], "confirmed": True})
                self.mcp_say(f"Installing {fix['label']}...")
                if self.mcp_timer is not None:
                    self.mcp_timer.stop()
                self.mcp_timer = self.set_interval(2.0, self.poll_install)
                self.show_mcp()
                return True
            if bid == "mcp-secret-set":
                var, val = self.query_one("#mcp-secret-name", Input), self.query_one("#mcp-secret-value", Input)
                api("PUT", f"/api/mcp/servers/{name}/secret", {"name": var.value.strip(), "value": val.value})
                self.mcp_say(("Secret saved for " if val.value else "Secret cleared for ") + clean(var.value.strip()) + ".")
                val.value = ""
                self.refresh_mcp()
                return True
            if bid == "mcp-cat-add":
                e = self.cat_entry()
                if e is None:
                    raise ValueError("Pick a server in the list first.")
                widgets = [self.query_one("#mcp-cat-in1", Input), self.query_one("#mcp-cat-in2", Input)]
                answers = {inp["key"]: widgets[i].value for i, inp in enumerate(e["inputs"][:2])}
                r = api("POST", "/api/mcp/catalog/add", {"id": e["id"], "answers": answers})
                for w in widgets:
                    w.value = ""
                self.mcp_pick = r["server"]["name"]
                msg = f"Added {r['server']['name']}. It is off until you approve it."
                if r.get("missing_secrets"):
                    msg += " Still needed: " + ", ".join(r["missing_secrets"]) + ". Set it on the Servers tab."
                self.mcp_say(msg)
                self.refresh_mcp()
                return True
            if bid == "mcp-paste-read":
                text = self.query_one("#mcp-paste-text", TextArea).text
                r = api("POST", "/api/mcp/parse", {"text": text})
                self.mcp_paste_text, self.mcp_cands["paste"] = text, r["candidates"]
                self.query_one("#mcp-paste-cands", Static).update(Text(self.cand_text(r["candidates"], r["errors"])))
                self.mcp_say(f"{len(r['candidates'])} server(s) found." if r["candidates"] else "No server found in that text.",
                             not r["candidates"])
                return True
            if bid in ("mcp-paste-add", "mcp-desk-add"):
                paste = bid == "mcp-paste-add"
                key = "paste" if paste else "desktop"
                picks = self.pick_list(self.query_one("#mcp-paste-picks" if paste else "#mcp-desk-picks", Input).value,
                                       self.mcp_cands[key])
                body = {"source": "paste", "text": self.mcp_paste_text, "picks": picks} if paste else \
                    {"source": "claude-desktop", "picks": picks}
                results = api("POST", "/api/mcp/import", body)["results"]
                ok = self.import_done("#mcp-paste-cands" if paste else "#mcp-desk-cands", results)
                if ok:
                    self.mcp_cands[key] = []
                    if paste:
                        self.query_one("#mcp-paste-text", TextArea).text = ""
                        self.mcp_paste_text = ""
                    self.query_one("#mcp-paste-picks" if paste else "#mcp-desk-picks", Input).value = ""
                    self.mcp_say(f"Added {ok} server(s). They are off until you approve them.")
                    self.refresh_mcp()
                else:
                    self.mcp_say("Nothing was added.", True)
                return True
            if bid == "mcp-desk-read":
                r = api("GET", "/api/mcp/claude-desktop")
                if not r["found"]:
                    raise ValueError("Claude Desktop's settings file was not found on this computer.")
                self.mcp_cands["desktop"] = r["candidates"]
                self.query_one("#mcp-desk-cands", Static).update(Text(self.cand_text(r["candidates"], r["errors"])))
                self.mcp_say(f"{len(r['candidates'])} server(s) found.")
                return True
            if bid == "mcp-r-add":
                nm = self.query_one("#mcp-r-name", Input).value.strip()
                body = {"url": self.query_one("#mcp-r-url", Input).value.strip(),
                        "header_names": [x.strip() for x in self.query_one("#mcp-r-headers", Input).value.split(",") if x.strip()]}
                api("PUT", f"/api/mcp/servers/{nm}", {**body, "create": True})
                self.mcp_pick = nm
                self.mcp_say(f"Added {nm}. Set its header secrets on the Servers tab, then approve it.")
                self.refresh_mcp()
        except (TuiError, ValueError) as exc:
            self.mcp_say(str(exc), True)
        return True

    def poll_install(self) -> None:
        try:
            st = self.app.backend.api("GET", "/api/mcp/install-runner")
        except TuiError as exc:
            st = {"state": "failed", "message": str(exc)}
        if st.get("state") == "running":
            self.mcp_say("Installing... " + clean(st["lines"][-1] if st.get("lines") else ""))
            return
        if self.mcp_timer is not None:
            self.mcp_timer.stop()
            self.mcp_timer = None
        self.mcp_say(clean(st.get("message", "")) or "Done.", st.get("state") == "failed")
        self.refresh_mcp()

    # ---- license (docs/LICENSING.md) ----
    def show_license(self, msg: str = "", bad: bool = False) -> None:
        from ..licensing.cli import format_status
        try:
            s = self.app.backend.api("GET", "/api/license")
            text = chr(10).join(format_status(s))
            text += chr(10) * 2 + "Buy Pro ($49 once): " + s["links"]["buy_pro"] + "  (the app window's Settings > About has the buttons)"
        except Exception as exc:
            text = f"Could not read the license: {exc}"
        self.query_one("#lic-lines", Static).update(Text(clean(text)))
        self.query_one("#lic-msg", Static).update(Text(msg, style=_tokens(self.app)["coral"] if bad else ""))

    def license_button(self, bid: str) -> None:
        api = self.app.backend.api
        try:
            if bid == "lic-activate":
                api("POST", "/api/license/activate", {"code": self.query_one("#lic-key", Input).value})
            elif bid == "lic-trial":
                api("POST", "/api/license/trial", {})
            elif bid == "lic-check":
                api("POST", "/api/license/check", {})
            elif bid == "lic-deactivate":
                api("POST", "/api/license/deactivate", {})
        except TuiError as exc:
            self.show_license(str(exc), True)
            return
        self.query_one("#lic-key", Input).value = ""
        self.show_license("Done.")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid.startswith("lic-"):
            self.license_button(bid)
            return
        if not bid.startswith("mcp-"):
            return
        if self.mcp_flow(bid):
            return
        api = self.app.backend.api
        name = self.mcp_pick
        s = self.mcp_servers.get(name)
        try:
            if bid == "mcp-add":
                import shlex
                nm = self.query_one("#mcp-name", Input).value.strip()
                body = {"command": self.query_one("#mcp-cmd", Input).value.strip(),
                        "args": shlex.split(self.query_one("#mcp-args", Input).value),
                        "env_names": [x.strip() for x in self.query_one("#mcp-envs", Input).value.split(",") if x.strip()]}
                api("PUT", f"/api/mcp/servers/{nm}", {**body, "create": True})
                self.mcp_pick = nm
                self.mcp_say(f"Added {nm}. It is off until you approve its command.")
            elif s is None:
                self.mcp_say("Pick a server in the list first.", True)
                return
            elif bid == "mcp-approve":
                if not s.get("plan"):
                    self.mcp_say("This server has a problem; see the details above.", True)
                    return
                self.app.push_screen(ApproveLaunchScreen(s), partial(self.after_approve, name))
                return
            elif bid == "mcp-toggle":
                api("POST", f"/api/mcp/servers/{name}/enable", {"enabled": not s["enabled"]})
                self.mcp_say(f"{name} is now {'off' if s['enabled'] else 'on'}.")
            elif bid == "mcp-test":
                self.mcp_say("Starting the server to list its tools...")
                r = api("POST", f"/api/mcp/servers/{name}/test")
                self.mcp_servers[name]["tools"] = r["tools"]
                self.mcp_say(f"{len(r['tools'])} tools found.")
                self.show_mcp()
                return
            elif bid == "mcp-remove":
                api("DELETE", f"/api/mcp/servers/{name}")
                self.mcp_say(f"Removed {name}.")
            elif bid == "mcp-off-set":
                raw = self.query_one("#mcp-off", Input).value
                names = [x.strip() for x in raw.replace("\n", ",").split(",") if x.strip()]
                known = {t["name"]: t["tool"] for t in s.get("tools", [])}
                api("PUT", f"/api/mcp/servers/{name}/tools", {"disabled": [known.get(n, n) for n in names]})  # the full or the short name
                self.mcp_say(f"{len(names)} tool(s) turned off for {name}." if names else f"All tools of {name} are on.")
            elif bid in ("mcp-allow", "mcp-revoke"):
                tool = self.query_one("#mcp-tool", Input).value.strip()
                known = {t["name"]: t for srv in self.mcp_servers.values() for t in srv.get("tools", [])}
                api("PUT", "/api/mcp/allow", {"tool": tool, "allow": bid == "mcp-allow",
                                              "def_hash": known.get(tool, {}).get("def_hash")})
                self.mcp_say(f"{tool}: " + ("always allowed." if bid == "mcp-allow" else "will ask every time."))
        except (TuiError, ValueError) as exc:
            self.mcp_say(str(exc), True)
            return
        self.refresh_mcp()

    def after_approve(self, name: str, result) -> None:
        if result:
            self.mcp_say(f"{name} is approved. Turn it on to use its tools.")
        self.refresh_mcp()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "set-theme" and isinstance(event.value, str):
            self.app.set_theme_choice(event.value)

    def on_switch_changed(self, event: Switch.Changed) -> None:
        if event.switch.id == "set-advanced":
            self.app.set_advanced(event.value)
        elif event.switch.id in ("adv-recall", "adv-install-scope"):
            self._save_advanced()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id and event.input.id.startswith("adv-"):
            self._save_advanced()

    def _save_advanced(self) -> None:
        msg = self.query_one("#adv-msg", Static)
        try:
            body = {"max_steps": int(self.query_one("#adv-max-steps", Input).value.strip()),
                    "confirm_timeout_s": float(self.query_one("#adv-timeout", Input).value.strip()),
                    "probe_recall": self.query_one("#adv-recall", Switch).value,
                    "install_scope": "machine" if self.query_one("#adv-install-scope", Switch).value else "user"}
            c = self.query_one("#adv-compact", Input).value.strip()
            body["compact_at"] = int(c) if c else None
            self.app.backend.api("PUT", "/api/advanced", body)
            msg.update(Text("Saved. It applies from the next task."))
        except ValueError:
            msg.update(Text("Those need to be numbers.", style=_tokens(self.app)["coral"]))
        except TuiError as exc:
            msg.update(Text(str(exc), style=_tokens(self.app)["coral"]))

    async def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "model-list" and event.option.id:
            name = str(event.option.id)
            self.dismiss(None)
            switch_model(self.app, name, "Could not switch the model: ", self.model_labels.get(name, ""))

    def action_close(self) -> None:
        self.dismiss(None)


def switch_model(tui, name: str, error_prefix: str = "", label: str = "") -> None:
    """Make `name` the main model (`label`: its display name, when it has one). When the server says it needs a confirm (a sign-in,
    backup or failed-test model), show its message as a Yes/No question and send the confirm only on Yes; a phone-style remote
    refusal comes back as a plain note (build 69, item 84)."""
    shown = label or name

    def send(confirm: bool) -> None:
        body = {"name": name, "confirm": True} if confirm else {"name": name}
        try:
            res = tui.backend.api("POST", "/api/model", body)
        except TuiError as exc:
            tui.note(f"{error_prefix}{exc}", "warn")
            return
        if isinstance(res, dict) and res.get("needs_confirm"):
            def after(yes) -> None:
                if yes:
                    send(True)
                else:
                    tui.note(f"{shown} is not your main model. Nothing changed.", "note")
            tui.push_screen(YesNoScreen(f"Make {clean(shown)} your main model?", clean(str(res.get("message", "")))), after)
            return
        tui.note(f"Model for the next task: {shown}", "note")
        tui.refresh_status()
        if not tui.backend.running:  # build 121: a run in progress keeps its model; the next one is loaded when its message goes out
            tui.run_worker(partial(start_picked, tui, name), thread=True, exclusive=True, group="model-pick")
    send(False)


def start_picked(tui, name: str) -> None:
    """Build 121, on a worker thread: a model on another computer starts to load when the person picks it; when it cannot (another
    model there is in the middle of a job) that computer's words are shown."""
    try:
        res = tui.backend.api("POST", "/api/model/wake", {"model": name, "select": True})
    except TuiError:
        return
    if isinstance(res, dict) and res.get("busy"):
        tui.call_from_thread(tui.note, str(res["busy"]), "warn")


# ---- network machines (ARCHITECTURE 1.21) ----------------------------------------------------------------------------------
class YesNoScreen(ModalScreen):
    """A plain question. Y says yes only after the short arming delay (like the approval cards); N or Esc says no."""

    BINDINGS = [Binding("y", "yes", show=False), Binding("n", "no", show=False), Binding("escape", "no", show=False)]
    ARM_DELAY = ConfirmScreen.ARM_DELAY

    def __init__(self, title: str, body: str, scroll: bool = False) -> None:
        super().__init__()
        self.title_text, self.body_text = title, body
        self.scroll = scroll  # a long list (the scratch files): the body scrolls, nothing is cut
        self.armed = False
        self.answered = False

    def compose(self) -> ComposeResult:
        yield BannerBar(id="banner")
        with Vertical(id="card"):
            yield Static(Text(self.title_text, style="bold"), id="card-title")
            if self.scroll:
                with VerticalScroll(id="card-scroll"):
                    yield Static(Text(self.body_text), id="card-args")
            else:
                yield Static(Text(self.body_text), id="card-args")
            with Horizontal(id="card-buttons"):
                yield KeyButton(" Yes   wait ", "yes", id="btn-allow", classes="waiting")
                yield KeyButton(" No   N ", "no", id="btn-deny")

    def on_mount(self) -> None:
        self.set_timer(self.ARM_DELAY, self._arm)
        if self.scroll:
            self.query_one("#card-scroll").focus()

    def _arm(self) -> None:
        self.armed = True
        self.query_one("#btn-allow", KeyButton).set_label(" Yes   Y ")
        self.query_one("#btn-allow").remove_class("waiting")

    def action_yes(self) -> None:
        if self.armed and not self.answered:
            self.answered = True
            self.dismiss(True)

    def action_no(self) -> None:
        if not self.answered:
            self.answered = True
            self.dismiss(False)


class PasswordScreen(ModalScreen):
    """The one place a password is typed. It is sent once and never shown, kept or echoed here."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, name: str) -> None:
        super().__init__()
        self.host_name = name

    def compose(self) -> ComposeResult:
        yield BannerBar(id="banner")
        with Vertical(id="card"):
            yield Static(Text(f"Password for {self.host_name}", style="bold"), id="card-title")
            yield Static(Text("It goes to this computer's secret store and is never shown again. "
                              "An empty box removes the stored password."), id="card-why")
            yield Input(password=True, placeholder="password, then Enter (Esc cancels)", id="pw-value")

    def on_mount(self) -> None:
        self.query_one("#pw-value", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        value = event.value
        event.input.value = ""
        try:
            self.app.backend.api("PUT", f"/api/remote/hosts/{self.host_name}/password", {"value": value})
        except TuiError as exc:
            self.app.note(f"Password not stored: {exc}", "warn")
            self.dismiss(False)
            return
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class MachineFormScreen(ModalScreen):
    """Add or change a machine. Saving sends PUT /api/remote/hosts/NAME; the server's words are shown on failure."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, host: dict | None = None) -> None:
        super().__init__()
        self.host = host

    def compose(self) -> ComposeResult:
        h = self.host or {}
        yield BannerBar(id="banner")
        with Vertical(id="settings-card"):
            yield Static(Text("Change machine" if self.host else "Add a machine", style="bold"), id="settings-title")
            with VerticalScroll(id="mach-form"):
                yield Static(Text("Name (lowercase letters, digits, dashes)"), classes="lab")
                yield Input(h.get("name", ""), id="m-name", disabled=bool(self.host))
                yield Static(Text("Address (host name or IP address)"), classes="lab")
                yield Input(h.get("address", ""), id="m-address")
                yield Static(Text("Port"), classes="lab")
                yield Input(str(h.get("port", 22)), id="m-port")
                yield Static(Text("Account (the user name on that machine)"), classes="lab")
                yield Input(h.get("account", ""), id="m-account")
                yield Static(Text("Sign-in"), classes="lab")
                yield Select([("Key file", "key"), ("SSH agent", "agent"), ("Password", "password")],
                             value=h.get("auth", "key"), allow_blank=False, id="m-auth")
                yield Static(Text("Key file (full path on this computer; only for a key file)"), classes="lab")
                yield Input(h.get("key_path", ""), id="m-key")
                yield Static(Text("Access"), classes="lab")
                yield Select([("Read only", "ro"), ("Read and write", "rw"), ("Administrator required", "admin")],
                             value="admin" if h.get("require_admin") else h.get("access", "ro"), allow_blank=False, id="m-access")
                yield Static(Text("File scope (whole computer includes personal files this account can access)"), classes="lab")
                yield Select([("Selected folders", "folders"), ("Whole computer", "whole")],
                             value="whole" if h.get("whole_machine") else "folders", allow_blank=False, id="m-scope")
                yield Static(Text("Allowed folders (full paths, comma separated)"), classes="lab")
                yield Input(", ".join(h.get("roots", [])), id="m-roots")
                yield Static(Text("Confirm"), classes="lab")
                yield Select([("Ask every time", "ask"), ("Allow without asking", "allow")],
                             value=h.get("confirm", "ask"), allow_blank=False, id="m-confirm")
                yield Static(Text("Restart allowed"), classes="lab")
                yield Select([("Off", "no"), ("On", "yes")], value="yes" if h.get("reboot_allowed") else "no",
                             allow_blank=False, id="m-reboot")
            yield Static(Text(""), id="m-msg")
            with Horizontal(id="mach-form-buttons"):
                yield Button("Save", id="m-save")
                yield Button("Cancel", id="m-cancel")

    def say(self, text: str) -> None:
        self.query_one("#m-msg", Static).update(Text(text, style=_tokens(self.app)["coral"]))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "m-cancel":
            self.dismiss(None)
        elif event.button.id == "m-save":
            self.save()

    def save(self) -> None:
        q = self.query_one
        name = (self.host or {}).get("name") or q("#m-name", Input).value.strip()
        try:
            port = int(q("#m-port", Input).value.strip() or "22")
        except ValueError:
            self.say("The port must be a number from 1 to 65535.")
            return
        body = {"address": q("#m-address", Input).value.strip(), "port": port,
                "account": q("#m-account", Input).value.strip(), "auth": q("#m-auth", Select).value,
                "key_path": q("#m-key", Input).value.strip(), "access": "ro" if q("#m-access", Select).value == "ro" else "rw",
                "require_admin": q("#m-access", Select).value == "admin", "whole_machine": q("#m-scope", Select).value == "whole",
                "roots": [x.strip() for x in q("#m-roots", Input).value.split(",") if x.strip()],
                "confirm": q("#m-confirm", Select).value, "reboot_allowed": q("#m-reboot", Select).value == "yes"}
        if not name:
            self.say("Give the machine a name.")
            return
        try:
            self.app.backend.api("PUT", f"/api/remote/hosts/{name}", body)
        except TuiError as exc:
            self.say(str(exc))
            return
        self.dismiss(name)

    def action_cancel(self) -> None:
        self.dismiss(None)


class MachinesScreen(ModalScreen):
    BINDINGS = [Binding("escape", "close", "Close")]
    NONE_TEXT = "Nothing connects until you add a machine and press Test."

    def compose(self) -> ComposeResult:
        yield BannerBar(id="banner")
        with Vertical(id="settings-card"):
            yield Static(Text("Machines", style="bold"), id="settings-title")
            yield Static(Text("Other computers the model may reach over SSH. Each is off until you test it, check its "
                              "fingerprint and turn it on."), classes="lab")
            yield OptionList(id="mach-list")
            with VerticalScroll(id="mach-detail-box"):
                yield Static(Text(""), id="mach-detail")
            with Horizontal(id="mach-buttons"):
                yield Button("Add", id="mach-add")
                yield Button("Change", id="mach-edit")
                yield Button("Test", id="mach-test")
                yield Button("Turn on/off", id="mach-toggle")
            with Horizontal(id="mach-buttons2"):
                yield Button("Set password", id="mach-password")
                yield Button("Forget fingerprint", id="mach-forget")
                yield Button("Scratch files", id="mach-scratch")
                yield Button("Remove", id="mach-remove")
            yield Static(Text(""), id="mach-msg")
            yield Static(Text("Esc closes.", style="dim"))

    def on_mount(self) -> None:
        self.hosts: dict[str, dict] = {}
        self.pick = ""
        self.refresh_hosts()

    def say(self, text: str, bad: bool = False) -> None:
        self.query_one("#mach-msg", Static).update(Text(text, style=_tokens(self.app)["coral"] if bad else ""))

    def refresh_hosts(self) -> None:
        try:
            data = self.app.backend.api("GET", "/api/remote")
        except TuiError as exc:
            self.say(f"Could not read the machines: {exc}", True)
            return
        if data.get("error"):
            self.say(clean(data["error"]), True)
        self.hosts = {h["name"]: h for h in data.get("hosts", [])}
        ol = self.query_one("#mach-list", OptionList)
        ol.clear_options()
        for h in self.hosts.values():
            ol.add_option(Option(Text(self.row(h)), id=h["name"]))
        if self.pick not in self.hosts:
            self.pick = next(iter(self.hosts), "")
        self.show()

    @staticmethod
    def sign_in(h: dict) -> str:
        return {"key": "key file", "agent": "SSH agent", "password": "password"}.get(h["auth"], clean(h["auth"]))

    def row(self, h: dict) -> str:
        pin = (h.get("pin") or {}).get("fingerprint", "")
        short = pin[:19] if pin else "no fingerprint yet"
        return (f"{clean(h['name'])}   {clean(h['address'])}:{h['port']}   {clean(h['account'])}   {self.sign_in(h)}   "
                f"{'administrator required' if h.get('require_admin') else 'read and write' if h['access'] == 'rw' else 'read only'}   "
                f"{'allow' if h['confirm'] == 'allow' else 'ask'}   {'on' if h['enabled'] else 'off'}   {short}")

    def show(self) -> None:
        box = self.query_one("#mach-detail", Static)
        h = self.hosts.get(self.pick)
        if h is None:
            box.update(Text(self.NONE_TEXT))
            return
        pin = h.get("pin")
        lines = [f"{clean(h['name'])}: {'on' if h['enabled'] else 'off'}",
                 f"Address: {clean(h['address'])}:{h['port']}    Account: {clean(h['account'])}",
                 f"Sign-in: {self.sign_in(h)}" + (f" ({clean(h['key_path'])})" if h["auth"] == "key" else ""),
                 f"Access: {'administrator required' if h.get('require_admin') else 'read and write' if h['access'] == 'rw' else 'read only'}    "
                 f"Confirm: {'allow without asking' if h['confirm'] == 'allow' else 'ask every time'}    "
                 f"Restart allowed: {'yes' if h['reboot_allowed'] else 'no'}",
                 "Allowed folders: " + ("Whole computer" if h.get("whole_machine") else ", ".join(clean(r) for r in h["roots"]) or "(none)"),
                 f"System: {clean(h['os']) or 'not known yet'}",
                 "Fingerprint: " + (f"{clean(pin['key_type'])} {clean(pin['fingerprint'])}" if pin else "not accepted yet")]
        if h["auth"] == "password":
            lines.append(f"Password stored: {'yes' if h.get('has_password') else 'no'}")
        left = h.get("scratch") or []
        if left:
            lines.append(f"Files Trigami left on it: {len(left)} (press Scratch files to look and remove them)")
        box.update(Text("\n".join(lines)))

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "mach-list" and event.option.id:
            self.pick = str(event.option.id)
            self.show()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if not bid.startswith("mach-"):
            return
        name, api = self.pick, self.app.backend.api
        if bid == "mach-add":
            self.app.push_screen(MachineFormScreen(), self.after_form)
            return
        h = self.hosts.get(name)
        if h is None:
            self.say("Add a machine first, or pick one in the list.", True)
            return
        try:
            if bid == "mach-edit":
                self.app.push_screen(MachineFormScreen(h), self.after_form)
                return
            if bid == "mach-test":
                self.start_test(name)
                return
            if bid == "mach-toggle":
                api("POST", f"/api/remote/hosts/{name}/enable", {"enabled": not h["enabled"]})
                self.say(f"{name} is now {'off' if h['enabled'] else 'on'}.")
            elif bid == "mach-forget":
                api("POST", f"/api/remote/hosts/{name}/forget")
                self.say(f"The fingerprint for {name} is forgotten. It is off until you test it again.")
            elif bid == "mach-scratch":
                self.ask_scratch(name, h)
                return
            elif bid == "mach-remove":
                self.app.push_screen(YesNoScreen(f"Remove {name}?", "The machine, its fingerprint and any stored password "
                                                 "are deleted from this computer. The machine itself is not touched."),
                                     partial(self.after_remove, name))
                return
            elif bid == "mach-password":
                if h["auth"] != "password":
                    self.say("This machine does not sign in with a password. Change its sign-in first.", True)
                    return
                self.app.push_screen(PasswordScreen(name), self.after_password)
                return
        except TuiError as exc:
            self.say(str(exc), True)
            return
        self.refresh_hosts()

    def ask_scratch(self, name: str, h: dict) -> None:
        """Build 62: the same removal the app window has. The list comes from the machine's own record; nothing is removed
        until the question is answered yes, and the server side re-checks the machine, its folders and each file's content."""
        items = [i for i in (h.get("scratch") or []) if isinstance(i, dict) and isinstance(i.get("id"), str)]
        if not items:
            self.say(f"Trigami left no files on {name} that it could remove.")
            return
        shown = [("output of background job " + clean(i["path"])) if i.get("kind") == "job" else clean(i["path"]) for i in items]
        self.app.push_screen(YesNoScreen(f"Remove {len(items)} file(s) Trigami left on {name}? (scroll to see them all)",
                                         "\n".join(shown) + "\n\nEach one is checked again first: a file that changed since "
                                         "Trigami wrote it is kept.", scroll=True),
                             partial(self.after_scratch, name, [i["id"] for i in items]))

    def after_scratch(self, name: str, ids: list, yes) -> None:
        if yes:
            try:
                res = self.app.backend.api("POST", "/api/remote/scratch/remove", {"host": name, "ids": ids, "confirm": True})
                results = res.get("results", [])
                removed = sum(1 for r in results if r.get("status") in ("removed", "gone"))
                kept = [r for r in results if r.get("status") not in ("removed", "gone")]
                text = f"Removed {removed} of {len(results)} on {name}."
                if kept:
                    text += " Kept: " + "; ".join(f"{clean(r.get('path', ''))} ({clean(r.get('message', ''))})" for r in kept[:3])
                self.say(text, bool(kept))
            except TuiError as exc:
                self.say(str(exc), True)
        self.refresh_hosts()

    def after_form(self, name) -> None:
        if name:
            self.pick = name
            self.say(f"Saved {name}. Press Test to check the fingerprint and sign in.")
            self.refresh_hosts()

    def after_remove(self, name: str, yes) -> None:
        if yes:
            try:
                self.app.backend.api("DELETE", f"/api/remote/hosts/{name}")
                self.say(f"Removed {name}.")
            except TuiError as exc:
                self.say(str(exc), True)
        self.refresh_hosts()

    def after_password(self, ok) -> None:
        if ok:
            self.say("Password stored.")
        self.refresh_hosts()

    # ---- test: the network work runs in a thread so the screen stays alive ----
    def start_test(self, name: str, accept: str | None = None) -> None:
        self.say(f"Contacting {name}...")
        body = {"accept": accept} if accept else {}
        self.run_worker(partial(self.test_job, name, body), thread=True, exclusive=True, group="mach-test")

    def test_job(self, name: str, body: dict) -> None:
        try:
            res, err = self.app.backend.api("POST", f"/api/remote/hosts/{name}/test", body), None
        except TuiError as exc:
            res, err = None, str(exc)
        self.app.call_from_thread(self.test_done, name, res, err)

    def test_done(self, name: str, res, err) -> None:
        if err:
            self.say(err, True)
            self.refresh_hosts()
            return
        if res.get("state") == "needs_trust":
            fp = str(res.get("fingerprint", ""))
            body = (f"Key type: {clean(res.get('key_type', ''))}\nFingerprint: {clean(fp)}\n\n"
                    f"Compare this with the fingerprint on {name} itself. If it does not match, press N.")
            self.app.push_screen(YesNoScreen(f"Is this the fingerprint {name} shows? Accept it?", body),
                                 partial(self.after_trust, name, fp))
            self.say("Waiting for your answer about the fingerprint.")
            return
        self.say(clean(res.get("message", "")) or "Done.")
        self.refresh_hosts()

    def after_trust(self, name: str, fp: str, yes) -> None:
        if yes:
            self.start_test(name, fp)
        else:
            self.say(f"Not accepted. Nothing was saved for {name}.")

    def action_close(self) -> None:
        self.dismiss(None)


# ---- command search (Ctrl+K) ------------------------------------------------------------------------------------------------
class TrigamiCommands(Provider):
    """Slash commands, Settings tabs and help topics, searchable from Ctrl+K."""

    def _entries(self):
        app = self.app
        for c in COMMANDS:
            yield f"{c.usage}", c.summary, partial(app.run_command, c.name, "")
        for tab in SettingsScreen.TABS:
            yield f"Settings: {tab.title()}", "Open this Settings tab", partial(app.open_settings, tab)
        yield "Keyboard shortcuts", "Show every shortcut", app.action_shortcuts
        try:
            for t in app.backend.help_topics():
                yield f"Help: {t['title']}", "Open this help topic", partial(app.open_help, t["slug"])
        except TuiError:
            pass

    async def discover(self) -> Hits:
        for title, help_text, cb in self._entries():
            yield DiscoveryHit(title, cb, help=help_text)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for title, help_text, cb in self._entries():
            score = matcher.match(title)
            if score > 0:
                yield Hit(score, matcher.highlight(title), cb, help=help_text)


class TrigamiPalette(CommandPalette):
    """Ctrl+K search with the banner above it, so the banner is never covered."""

    DEFAULT_CSS = """
    TrigamiPalette > BannerBar { width: 100%; }
    TrigamiPalette > Vertical { margin-top: 1; }
    """

    def compose(self) -> ComposeResult:
        yield BannerBar(id="banner")
        yield from super().compose()


# ---- the app ---------------------------------------------------------------------------------------------------------------------
CSS = """
Screen { background: $tg-bg; color: $tg-text; }
#head { height: 1; padding: 0 1; background: $tg-bg; }
BannerBar { width: 100%; background: $tg-alarm; color: $tg-on-alarm; text-style: bold; padding: 0 1; height: auto; }
#main { height: 1fr; }
#chat { border: round $tg-line; background: $tg-surface; padding: 0 1; scrollbar-size-vertical: 1;
        scrollbar-background: $tg-surface; scrollbar-color: $tg-line; scrollbar-color-hover: $tg-accent; }
#chat > Static { height: auto; margin: 0 0 0 0; }
#chat > .user { margin-top: 1; color: $tg-text; }
#chat > .thought { color: $tg-faint; text-style: italic; }
#chat > ReplyMarkdown { height: auto; margin: 0; padding: 0; background: $tg-surface; color: $tg-text; }
#chat > ReplyMarkdown.thought { color: $tg-faint; }
ReplyMarkdown MarkdownH1, ReplyMarkdown MarkdownH2, ReplyMarkdown MarkdownH3,
ReplyMarkdown MarkdownH4, ReplyMarkdown MarkdownH5, ReplyMarkdown MarkdownH6 { background: transparent; color: $tg-accent-ink; text-style: bold; margin: 1 0 0 0; }
ReplyMarkdown MarkdownFence { background: $tg-sunken; margin: 1 0; max-height: 40; }
ReplyMarkdown MarkdownBlockQuote { background: transparent; border-left: outer $tg-line; }
ReplyMarkdown MarkdownTable { background: transparent; }
ReplyMarkdown MarkdownBlock > .code_inline { background: $tg-sunken; color: $tg-teal; }
#chat > .warn { color: $tg-coral; }
#chat > .note { color: $tg-faint; }
#side { width: 46; border: round $tg-line; background: $tg-surface; padding: 0 1; display: none; }
#side.shown { display: block; }
#side-plan { height: auto; max-height: 12; color: $tg-text; }
#side-log { height: 1fr; color: $tg-muted; scrollbar-size-vertical: 1; }
#plan { height: 1; padding: 0 1; display: none; }
#plan.shown { display: block; }
#status { height: 1; padding: 0 1; background: $tg-sunken; color: $tg-muted; }
#inputrow { height: 3; }
#glyph { width: 3; padding: 1 0 0 1; color: $tg-aqua; text-style: bold; }
PromptInput { width: 1fr; border: round $tg-line; background: $tg-surface; color: $tg-text; }
PromptInput:focus { border: round $tg-accent; }
PromptInput > .input--placeholder { color: $tg-faint; }

ConfirmScreen, ShortcutsScreen, SettingsScreen, ApproveLaunchScreen, MachinesScreen, MachineFormScreen, YesNoScreen,
PasswordScreen, SkillScreen, SkillEditScreen { align: center top; background: $tg-bg 70%; }
#skill-card, #skill-edit-card { width: 100; max-width: 98%; height: auto; max-height: 96%; margin-top: 1; border: round $tg-accent;
        background: $tg-surface; padding: 1 2; }
#skill-scroll { height: auto; max-height: 36; }
#skill-edit-text { height: 16; }
HelpScreen { align: center top; background: $tg-bg; }
#card { width: 100; max-width: 98%; height: auto; max-height: 100%; margin-top: 1; border: round $tg-accent;
        background: $tg-surface; padding: 1 2; }
#card-title { height: auto; }
#card-body { height: auto; }
#card-scroll { height: auto; max-height: 12; }
#card-scroll #card-args { max-height: 999; }
#card-args { border: round $tg-line; background: $tg-sunken; padding: 0 1; margin: 1 0 0 0; height: auto; max-height: 8; }
#card-diff-box { height: auto; max-height: 10; border: round $tg-line; background: $tg-sunken; margin: 1 0 0 0; padding: 0 1; }
#card-diff { height: auto; }
.card-text { height: auto; max-height: 8; border: round $tg-line; background: $tg-sunken; padding: 0 1; }
.card-text Static { height: auto; }
#card-why { margin: 1 0 0 0; height: auto; }
#card-rule { height: auto; }
#card-clock { height: auto; margin-top: 1; }
#card-buttons { height: 3; margin-top: 1; }
KeyButton { width: auto; margin-right: 2; padding: 0 1; height: 3; content-align: center middle; }
#btn-allow { background: transparent; color: $tg-text; text-style: bold; border: round $tg-accent; }
#btn-allow.waiting { color: $tg-faint; text-style: none; border: round $tg-line; }
#btn-deny { background: transparent; color: $tg-text; border: round $tg-line; }
#help-body { height: 1fr; margin: 1 2 0 2; }
#help-list { width: 28; height: 1fr; border: round $tg-line; background: $tg-surface; }
#help-list > .option-list--option-highlighted { background: $tg-accent-soft; color: $tg-text; text-style: bold; }
#help-page { border: round $tg-line; background: $tg-surface; padding: 0 2; }
#help-foot { margin: 0 2; }
#mach-list { height: 6; }
#mach-detail-box { height: auto; max-height: 9; }
#mach-buttons, #mach-buttons2, #mach-form-buttons { height: auto; }
#mach-form { height: auto; max-height: 28; }
#mcp-list { height: 5; }
#mcp-detail-box { height: auto; max-height: 8; }
#mcp-buttons, #mcp-buttons2, #mcp-allow-buttons { height: auto; }
#mcp-tabs { height: auto; max-height: 16; }
.mcp-pane { height: auto; max-height: 12; }
#mcp-cat-list { height: 5; }
#mcp-paste-text { height: 5; }
#mcp-cat-detail, #mcp-paste-cands, #mcp-desk-cands { height: auto; }
#shortcuts-card, #settings-card { width: 96; max-width: 98%; height: auto; max-height: 92%; margin-top: 1;
        border: round $tg-accent; background: $tg-surface; padding: 1 2; }
#shortcuts-scroll { height: auto; max-height: 30; }
#settings-tabs { height: auto; max-height: 26; }
#safety-scroll { height: auto; max-height: 20; }
#model-list { height: 12; border: round $tg-line; background: $tg-sunken; }
#model-list > .option-list--option-highlighted { background: $tg-accent-soft; color: $tg-text; text-style: bold; }
Select, Switch, Input { background: $tg-sunken; }
Switch { border: tall $tg-line; }
Switch:focus { border: tall $tg-accent; }
Switch > .switch--slider { color: $tg-faint; background: $tg-bg; }
Switch.-on > .switch--slider { color: $tg-aqua; }
.lab { margin-top: 1; color: $tg-muted; }
Tabs { background: $tg-surface; }
Tab.-active { text-style: bold; }
Underline > .underline--bar { color: $tg-accent; background: $tg-line; }
"""


class TrigamiTui(App):
    TITLE = brand.PRODUCT_NAME
    CSS = CSS
    COMMAND_PALETTE_BINDING = "ctrl+k"
    COMMANDS = App.COMMANDS | {TrigamiCommands}
    BINDINGS = [
        Binding("escape", "cancel_run", "Stop", show=False),
        Binding("f1", "shortcuts", "Shortcuts", show=False),
        Binding("ctrl+l", "clear", "Clear", show=False),
        Binding("ctrl+q", "quit", "Quit", show=False),
    ]

    banner_lines: reactive[list] = reactive(list, always_update=True)
    advanced: reactive[bool] = reactive(False)

    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.items: list[Item] = []
        self._live: Item | None = None
        self._widgets: dict[int, Widget] = {}
        self._confirms: deque[dict] = deque()
        self._confirm_screen: ConfirmScreen | None = None
        self._confirm_id: str | None = None
        self._confirm_tool: str | None = None
        self._tick_n = 0
        self._ctx: tuple[int, int] | None = None
        self._plan: dict = {"steps": [], "done": 0, "total": 0}
        self._step = (0, 0)
        self._tps = ""
        self._waiting = False
        self._last_assistant = ""
        self._quitting = False
        self.submitted_runs = 0  # tasks started from the prompt
        self.finished_runs = 0  # tasks whose end this screen has shown
        self._apply_extension_theme(initial=True)

    def _q(self, selector: str, expect=None):
        """Find a widget on the MAIN screen, even while a modal screen is on top
        (`query_one` on the app searches only the screen that is showing)."""
        if not self.screen_stack:
            raise NoMatches(selector)
        base = self.screen_stack[0]
        return base.query_one(selector, expect) if expect else base.query_one(selector)

    def get_theme_variable_defaults(self) -> dict[str, str]:
        """Our stylesheet's `$tg-*` colors exist for every theme, including Textual's built-in ones
        (the theme picker in Ctrl+K), which would otherwise stop the screen from drawing."""
        return {**super().get_theme_variable_defaults(), **T.css_variables(T.DARK)}

    def action_command_palette(self) -> None:
        if self.use_command_palette and not CommandPalette.is_open(self):
            self.push_screen(TrigamiPalette(id="--command-palette"))

    # ---- layout -----------------------------------------------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield Static(Text(""), id="head")
        yield BannerBar(id="banner")
        with Horizontal(id="main"):
            yield VerticalScroll(id="chat")
            with Vertical(id="side"):
                yield Static(Text(""), id="side-plan")
                yield VerticalScroll(Static(Text(""), id="side-log-text"), id="side-log")
        yield Static(Text(""), id="plan")
        yield Static(Text(""), id="status")
        with Horizontal(id="inputrow"):
            yield Static(Text(T.PROMPT_GLYPH), id="glyph")
            yield PromptInput(id="prompt")

    def on_mount(self) -> None:
        self.backend.sink = lambda kind, data: self.post_message(BusEvent(kind, data))
        snap = self.backend.snapshot()
        ui = snap.get("ui", {})
        if ui.get("theme") == "light":
            self.theme = T.THEME_NAMES["light"]
        self.banner_lines = list(snap.get("banner") or [])
        for line in snap.get("integrity") or []:  # program files changed: a warning, not the red banner
            self.notify(line, title="Program files changed", severity="warning", timeout=60)
        self.advanced = bool(ui.get("advanced"))
        self._draw_head()
        self.refresh_status()
        self.set_interval(0.25, self._pulse)
        chat = self._q("#chat", VerticalScroll)
        try:
            chat.anchor()
        except Exception:
            pass
        self.note(f"{brand.PRODUCT_NAME} {__version__}. Describe a task below. Type / for commands, ? for shortcuts.", "note")
        if snap.get("registry_error"):
            self.note(f"No models yet: {clean(snap['registry_error'])}", "warn")
        elif not snap.get("models"):
            self.note("No models are set up. Add one in the app window, or edit models.toml, then run again.", "warn")
        self._q("#prompt", PromptInput).focus()

    def _draw_head(self) -> None:
        head = T.gradient_text(f"{T.MARK} {brand.PRODUCT_NAME.lower()}")
        head.append(f"  {__version__}", style=_tokens(self).get("faint"))
        ws = clean(self.backend.app.workspace.name or str(self.backend.app.workspace))
        head.append(f"   {ws}", style=_tokens(self).get("faint"))  # the folder name; /folder shows the full path
        self._q("#head", Static).update(head)

    # ---- chat items -----------------------------------------------------------------------------------------------
    def _render(self, item: Item) -> Text:
        tk = _tokens(self)
        if item.kind == "user":
            t = Text()
            t.append(f"{T.PROMPT_GLYPH} ", style=f"bold {tk['accent']}")
            t.append(item.text)
            return t
        if item.kind == "tool":
            icon, color = {"ok": ("✓", tk["teal"]), "pending": ("…", tk["faint"])}.get(item.status, ("✗", tk["coral"]))
            t = Text("  ")
            t.append(icon + " ", style=color)
            t.append(item.extra.get("name", ""), style="bold")
            if item.extra.get("summary"):
                t.append("  " + item.extra["summary"], style=tk["muted"])
            if item.status not in ("ok", "pending"):
                t.append(f"  {item.status}", style=color)
            return t
        return Text(item.text)

    def _add(self, item: Item) -> Widget:
        self.items.append(item)
        if item.kind in REPLY_KINDS:
            from .reply import ReplyMarkdown  # needs the tui extra's markdown parser; loaded when first used
            w: Widget = ReplyMarkdown(item.text, classes=item.kind)
        else:
            w = Static(self._render(item), classes=item.kind)
        self._widgets[id(item)] = w
        chat = self._q("#chat", VerticalScroll)
        chat.mount(w)
        while len(self.items) > MAX_ITEMS:
            old = self.items.pop(0)
            gone = self._widgets.pop(id(old), None)
            if gone is not None:
                gone.remove()
        self.call_after_refresh(self._to_end)
        return w

    def _to_end(self) -> None:
        try:
            chat = self._q("#chat", VerticalScroll)
        except NoMatches:  # the app is closing: a late "markdown rendered" message has nothing to scroll
            return
        if chat.max_scroll_y - chat.scroll_y <= 6 or self._live is not None:
            chat.scroll_end(animate=False)

    def _redraw_item(self, item: Item) -> None:
        w = self._widgets.get(id(item))
        if w is None:
            return
        if item.kind in REPLY_KINDS:
            w.set_text(item.text, now=item.kind != "live")
        else:
            w.update(self._render(item))

    def on_reply_markdown_rendered(self, message) -> None:
        self._to_end()

    def note(self, text: str, kind: str = "note") -> None:
        self._add(Item(kind, clean(text)))

    def chat_texts(self) -> list[str]:
        """Plain text of everything in the chat (for tests and screen readers)."""
        return [self._render(i).plain for i in self.items]

    def rerender_all(self) -> None:
        """After a theme change: rebuild every line with the new colors."""
        chat = self._q("#chat", VerticalScroll)
        for w in list(self._widgets.values()):
            w.remove()
        self._widgets.clear()
        items, self.items = self.items, []
        for it in items:
            self._add(it)
        self._draw_head()
        self.refresh_status()

    # ---- the shared harness's events ------------------------------------------------------------------------------------
    def on_bus_event(self, msg: BusEvent) -> None:
        if self._quitting:  # the screen is going away; the harness already denied anything pending
            return
        kind, data = msg.kind, msg.data
        handler = getattr(self, f"_ev_{kind}", None)
        if handler is not None:
            try:
                handler(data)
            except (NoMatches, MountError):
                if not self._quitting and self.is_running:
                    raise

    def _ev_admin_wait(self, d: dict) -> None:
        if d.get("active"):
            self.note("Waiting for a Windows admin prompt. Answer it on this PC's screen; the command cannot go on until then.", "note")

    def _ev_run_start(self, d: dict) -> None:
        self._plan = {"steps": [], "done": 0, "total": 0}
        self._ctx, self._tps, self._waiting = None, "", False
        self._step = (0, int(self.backend.app.config.advanced()["max_steps"]))
        if d.get("tuning_line"):
            self.note(d["tuning_line"], "note")
        self._draw_plan()
        self.refresh_status()

    def _ev_delta(self, d: dict) -> None:
        text = str(d.get("text", ""))
        if not text:
            return
        if self._live is None:
            self._live = Item("live", "")
            self._add(self._live)
        self._live.text += text
        self._redraw_item(self._live)
        self._to_end()

    def _ev_agent(self, d: dict) -> None:
        kind, data = d.get("kind"), d.get("data") or {}
        fn = getattr(self, f"_ag_{kind}", None)
        if fn is not None:
            fn(data)
        elif self.advanced:
            self._side_log(f"{kind}: {_short(data)}")

    def _ag_model(self, d: dict) -> None:
        text = str(d.get("text") or "")
        self._step = (int(d.get("step") or 0), self._step[1])
        live, self._live = self._live, None
        calls = int(d.get("calls") or 0)
        if d.get("model") and self.advanced:
            self._side_log(f"step {d.get('step')} answered by {clean(str(d['model']))}")
        kind = "thought" if calls else "assistant"
        if live is not None:
            live.kind, live.text = kind, text.strip()
            w = self._widgets.get(id(live))
            if w is not None:
                w.set_classes(kind)
            self._redraw_item(live)
        elif text.strip():
            self._add(Item(kind, text.strip()))
        if text.strip() and not calls:
            self._last_assistant = text.strip()
        self.refresh_status()

    def _ag_memory(self, d: dict) -> None:
        self.note(clean(str(d.get("message", "")))[:400], "note")

    def _ag_fallback(self, d: dict) -> None:
        self.note(f"Handed this step to {clean(str(d.get('to', 'the fallback model')))}: "
                  f"{clean(str(d.get('why', '')))[:200]}", "warn")

    def _ag_tool(self, d: dict) -> None:
        name = clean(str(d.get("name", "")))
        status = str(d.get("status", ""))
        if name != "plan":
            self._add(Item("tool", "", status, {"name": name, "summary": summarize_call(name, d.get("args"))}))
        if self.advanced:
            out = " ".join(clean(str(d.get("output", ""))).split())[:160]
            self._side_log(f"{name} {summarize_call(name, d.get('args'))}\n   {status}: {out}")

    def _ag_plan(self, d: dict) -> None:
        steps = [{"text": clean(str(s.get("text", ""))), "done": bool(s.get("done"))}
                 for s in d.get("steps", []) if isinstance(s, dict)]
        self._plan = {"steps": steps, "done": sum(1 for s in steps if s["done"]), "total": len(steps)}
        self._draw_plan()
        self.refresh_status()

    def _ag_progress(self, d: dict) -> None:
        self.refresh_status()

    def _ag_context_pct(self, d: dict) -> None:
        try:
            self._ctx = (int(d.get("pct", 0)), int(d.get("window", 0)))
        except (TypeError, ValueError):
            return
        self.refresh_status()

    def _ag_timing(self, d: dict) -> None:
        if d.get("decode_tok_s"):
            self._tps = ("about " if d.get("decode_tok_s_approx") else "") + f"{d['decode_tok_s']:.0f} tok/s"
            self.refresh_status()

    def _ag_warning(self, d: dict) -> None:
        msg = str(d.get("message", ""))
        if msg.startswith("compaction is off"):
            # Only a registry edit fixes this and nothing breaks: keep it out of the simple view.
            if self.advanced:
                self._side_log(msg)
            return
        if msg.startswith("Machines: Note:"):  # build 75: an ordinary note (the machines that run without asking), not a warning
            self.note(msg, "note")
            return
        self.note(msg, "warn")

    def _ag_finish_check(self, d: dict) -> None:
        self.note(finish_check_line(d), "note")   # build 74: a plain note, never the red warning style

    def _ag_error(self, d: dict) -> None:
        self.note(str(d.get("message", "")), "warn")

    def _ag_loop(self, d: dict) -> None:
        self.note(f"{d.get('kind', 'loop')}: {d.get('reason', '')}", "warn")

    def _ag_budget(self, d: dict) -> None:
        self.note(f"Stopped after {d.get('steps')} model calls (the step budget).", "warn")

    def _ag_retry(self, d: dict) -> None:
        if self.advanced:
            self._side_log(f"retry: {d.get('reason', '')}")

    def _ag_cache(self, d: dict) -> None:
        pass

    def _ag_health(self, d: dict) -> None:
        pass

    def _ag_quant_health(self, d: dict) -> None:
        if d.get("message"):
            self.note(str(d["message"]), "warn")

    def _ev_banner(self, d: dict) -> None:
        self.banner_lines = [clean(x) for x in d.get("lines", [])]
        self.refresh_status()

    def _ev_settings_changed(self, d: dict) -> None:
        self.banner_lines = self.backend.app.banner()
        self.refresh_status()

    def _ev_confirm(self, d: dict) -> None:
        self._confirms.append(d)
        self._waiting = True
        self._next_confirm()
        self.refresh_status()

    def _next_confirm(self) -> None:
        if self._confirm_screen is not None or not self._confirms:
            return
        payload = self._confirms.popleft()
        screen = ConfirmScreen(payload)
        self._confirm_screen, self._confirm_id = screen, payload.get("id")
        self._confirm_tool = payload.get("tool")

        def done(result) -> None:
            cid = payload.get("id")
            self._confirm_screen, self._confirm_id = None, None
            if isinstance(result, str) and cid:
                self.backend.answer(cid, True, choice=result)  # a choice card: the id of the button pressed
            elif result is not None and cid:
                self.backend.answer(cid, bool(result))  # the tool line shows what happened
            self._waiting = bool(self._confirms)
            self.refresh_status()
            self.call_after_refresh(self._next_confirm)

        self.push_screen(screen, done)

    def _ev_confirm_resolved(self, d: dict) -> None:
        cid = d.get("id")
        if cid == self._confirm_id and self._confirm_screen is not None:
            by = d.get("by")
            self._confirm_screen.resolved_elsewhere()
            if by in ("timeout", "cancel", "shutdown"):
                if by == "timeout" and self._confirm_tool == "model_fallback":  # build 76: a hand-over card nobody answered is not a denial
                    self.note("No answer in time (nothing was sent)", "note")
                else:
                    self.note(f"Denied ({'no answer in time' if by == 'timeout' else by})", "note")
        else:
            self._confirms = deque(c for c in self._confirms if c.get("id") != cid)

    def _ev_run_end(self, d: dict) -> None:
        self.finished_runs += 1
        live, self._live = self._live, None
        if live is not None and not live.text.strip():
            gone = self._widgets.pop(id(live), None)
            if gone is not None:
                gone.remove()
            self.items = [i for i in self.items if i is not live]
        status, final = str(d.get("status", "")), clean(str(d.get("final", ""))).strip()
        if status == "done":
            if final and final != self._last_assistant:
                self._add(Item("assistant", final))
        elif status == "canceled":
            self.note("Stopped.", "note")
        else:
            self.note(f"The task ended: {status.replace('_', ' ')}. {final}".strip(), "warn")
        try:  # build 44: the run card at the end of the run (what you need to do, what was and was not checked)
            from ..runcard import card_text
            card = card_text(d.get("card"))
            if card and (status != "canceled"):
                self.note(card, "warn" if (d.get("card") or {}).get("state") in ("needs_you", "failed") else "note")
        except Exception:
            pass
        offer = d.get("skill_offer")  # build 66: the skill draft pass (it runs in the background once the app is idle, see _ev_skill_draft)
        if isinstance(offer, dict) and offer.get("state") == "offered":
            self.note("Trigami could draft a skill from this task, but \"Draft skills after multi-step tasks\" is set to Ask me each time. "
                      "Set it to On on the Wisdom screen, Skills tab, and a draft is made in the background (it waits for your OK).", "note")
        self._last_assistant = ""
        self._waiting = False
        self.refresh_status()

    def _ev_skill_draft(self, d: dict) -> None:
        state, name, reason = str(d.get("state", "")), clean(str(d.get("name", ""))), clean(str(d.get("reason", "")))
        if state == "drafted":
            self.note(f"Drafted a skill: {name} (waiting for your OK on the Wisdom screen).", "note")
        elif state in ("refused", "error"):
            self.note(f"Could not draft a skill: {reason}", "note")

    # ---- plan, status, activity ------------------------------------------------------------------------------------------------
    def _draw_plan(self) -> None:
        bar = self._q("#plan", Static)
        plan = self._plan
        bar.set_class(bool(plan["total"]), "shown")
        if plan["total"]:
            width = 24
            t = T.progress_bar(width, plan["done"] / plan["total"], _tokens(self))
            nxt = next((s["text"] for s in plan["steps"] if not s["done"]), "")
            t.append(f"  next: {nxt[:80]}" if nxt else "  all steps done", style=_tokens(self)["muted"])
            bar.update(t)
        side = self._q("#side-plan", Static)
        if self.advanced and plan["steps"]:
            tk = _tokens(self)
            t = Text("Plan\n", style="bold")
            for s in plan["steps"][:12]:
                t.append(("  ✓ " if s["done"] else "  ○ "), style=tk["teal"] if s["done"] else tk["faint"])
                t.append(s["text"][:60] + "\n")
            side.update(t)
        else:
            side.update(Text(""))

    def _side_log(self, line: str) -> None:
        w = self._q("#side-log-text", Static)
        lines = getattr(self, "_side_lines", [])
        lines.append(clean(line))
        self._side_lines = lines[-200:]
        w.update(Text("\n".join(self._side_lines)))
        self._q("#side-log", VerticalScroll).scroll_end(animate=False)

    def refresh_status(self) -> None:
        try:
            bar = self._q("#status", Static)
        except Exception:
            return
        tk = _tokens(self)
        app = self.backend.app
        snap = self.backend.snapshot()
        t = Text()
        model = snap.get("model") or "no model"
        t.append((snap.get("model_labels") or {}).get(model, model), style="bold")
        if snap.get("reasoning", {}).get("supported"):
            t.append(f" ({snap['reasoning']['label']} reasoning)", style=tk["line"])
        t.append("  ·  ", style=tk["line"])
        if snap.get("braveheart"):
            t.append(" BRAVEHEART ", style=f"bold {tk['on_alarm']} on {tk['alarm']}")
        elif self.banner_lines:
            t.append(" AUTO-ALLOW ", style=f"bold {tk['on_alarm']} on {tk['alarm']}")
        else:
            t.append(snap.get("profile", "safe"))
        if self._plan["total"]:
            t.append("  ·  ", style=tk["line"])
            t.append(f"plan {self._plan['done']}/{self._plan['total']}")
        if self._ctx:
            t.append("  ·  ", style=tk["line"])
            t.append(f"context {self._ctx[0]}%")
        if self.advanced and self._step[0]:
            t.append("  ·  ", style=tk["line"])
            t.append(f"step {self._step[0]}/{self._step[1]}")
        if self.advanced and self._tps:
            t.append("  ·  ", style=tk["line"])
            t.append(self._tps)
        budget = snap.get("mcp_budget") or {}
        if budget.get("warn"):  # build 41: the tool servers fill a lot of the model's memory
            t.append("  ·  ", style=tk["line"])
            t.append(f"tools use {round(budget['percent'])}% of memory" if budget.get("percent", 0) >= 1 else f"{budget['tools']} tools on",
                     style=f"bold {tk['coral']}")
        t.append("  ·  ", style=tk["line"])
        if self._waiting:
            t.append("waiting for you", style=f"bold {tk['accent_ink']}")
        elif app.run_id is not None:
            t.append("working", style=tk["accent_ink"])
        else:
            t.append("ready", style=tk["teal"])
        t.append("      ? shortcuts   ctrl+k search", style=tk["faint"])
        bar.update(t)

    def _pulse(self) -> None:
        self._tick_n += 1
        try:
            glyph = self._q("#glyph", Static)
        except NoMatches:  # the app is closing
            return
        if self.backend.running and not self._waiting:
            frame = T.PULSE_GLYPHS[self._tick_n % len(T.PULSE_GLYPHS)]
            glyph.update(Text(f" {frame}", style=f"bold {T.pulse_style(self._tick_n)}"))
        elif self._waiting:
            glyph.update(Text(" ?", style=f"bold {_tokens(self)['accent_ink']}"))
        else:
            glyph.update(Text(f" {T.PROMPT_GLYPH}", style=f"bold {T.GRADIENT[0]}"))
        if self.backend.running != getattr(self, "_was_running", False):
            self._was_running = self.backend.running
            self.refresh_status()

    # ---- input ---------------------------------------------------------------------------------------------------------------------------------
    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "prompt":
            return
        text = event.value.strip()
        prompt = self._q("#prompt", PromptInput)
        prompt.value = ""
        if not text:
            return
        prompt.remember(text)
        cmd = parse_command(text)
        if cmd is not None:
            self.run_command(*cmd)
            return
        if self.backend.running:
            self.note("A task is running. Press Esc to stop it first.", "warn")
            return
        self._add(Item("user", clean(text)))
        self._last_assistant = ""
        try:
            self.backend.start_run(text)
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self.submitted_runs += 1
        self.refresh_status()

    # ---- commands ----------------------------------------------------------------------------------------------------------------------------------
    def run_command(self, name: str, arg: str) -> None:
        cmd = find_command(name)
        if cmd is None:
            self.note(f"Unknown command /{clean(name)}. Type /help, or press ? for the list.", "warn")
            return
        getattr(self, f"_cmd_{cmd.name}")(arg)

    def _cmd_help(self, arg: str) -> None:
        if arg:
            topic = self.backend.find_topic(arg)
            if topic is None:
                self.note(f"No help topic matches '{clean(arg)}'. Type /help to see them all.", "warn")
                return
            self.open_help(topic["slug"])
        else:
            self.open_help(None)

    def open_help(self, slug: str | None) -> None:
        try:
            topics = self.backend.help_topics()
        except TuiError as exc:
            self.note(f"Help is not available: {exc}", "warn")
            return
        self.push_screen(HelpScreen(topics, slug))

    def open_settings(self, tab: str = "general") -> None:
        self.push_screen(SettingsScreen(tab))

    def _cmd_settings(self, arg: str) -> None:
        self.open_settings(arg.lower() if arg else "general")

    # ---- extensions (ARCHITECTURE 1.9): one self-contained block -------------------------------------
    def _apply_extension_theme(self, initial: bool = False) -> None:
        try:
            override = self.backend.api("GET", "/api/extensions").get("theme")
        except Exception:
            override = None
        for th in T.textual_themes(override):
            self.register_theme(th)
        if initial:
            self.theme = T.THEME_NAMES["dark"]
        else:
            current = self.theme
            self.theme = T.THEME_NAMES["light" if current == T.THEME_NAMES["light"] else "dark"]

    def _cmd_extensions(self, arg: str) -> None:
        words = arg.split()
        api = self.backend.api
        try:
            data = api("GET", "/api/extensions")
            rows = {r["name"]: r for r in data["extensions"]}
            if not words:
                lines = ["Extensions (an extension is code that runs with your user rights; turn on only ones you trust):"]
                for r in data["extensions"]:
                    state = "cannot load: " + r["error"] if r["error"] else ("on" if r["enabled"] else ("changed, off" if r["changed"] else "off"))
                    lines.append(f"  {r['name']} {r.get('version', '')}  [{state}]  {r.get('description', '')}")
                lines.append("Use /extensions on NAME, /extensions off NAME, /extensions theme NAME (or default).")
                self.note("\n".join(lines), "note")
                return
            verb, name = words[0].lower(), (words[1] if len(words) > 1 else "")
            if verb == "theme":
                api("PUT", "/api/extensions/theme", {"name": "" if name in ("", "default") else name})
                self._apply_extension_theme()
                self.note("Colors updated.", "note")
                return
            row = rows.get(name)
            if verb not in ("on", "off") or row is None or row["error"]:
                self.note("Use /extensions on NAME, /extensions off NAME or /extensions theme NAME. Names are listed by /extensions.", "warn")
                return
            if verb == "off":
                api("POST", f"/api/extensions/{name}/enable", {"enabled": False})
                self.note(f"{name} is off for this project.", "note")
                return
            fingerprint = row["fingerprint"]
            if len(words) < 3 or words[2] != fingerprint:
                asks = "; ".join(f"{p['name']}: {p['text']}" for p in row["permissions"])
                self.note(f"{name} {row['version']} by {row['author']} asks for: {asks}. "
                          f"{'It is code that runs with your user rights. ' if row['has_code'] else 'It runs no code. '}"
                          f"To turn it on for this project type: /extensions on {name} {fingerprint}", "warn")
                return
            api("POST", f"/api/extensions/{name}/enable", {"enabled": True, "confirmed": True, "digest": row["digest"]})
            self.note(f"{name} is on for this project. It loads with the next task.", "note")
        except TuiError as exc:
            self.note(str(exc), "warn")

    def _cmd_license(self, arg: str) -> None:
        """/license: the plan and what it covers. /license activate KEY | trial | check | deactivate."""
        words = arg.split()
        api = self.backend.api
        try:
            if words and words[0] == "activate" and len(words) > 1:
                api("POST", "/api/license/activate", {"code": words[1]})
            elif words and words[0] in ("trial", "check", "deactivate"):
                api("POST", f"/api/license/{words[0]}", {})
            elif words and words[0] in ("buy",):
                import webbrowser
                link = api("GET", "/api/license")["links"]["buy_pro"]
                if link.startswith("https://") and webbrowser.open(link):
                    self.note("Opened the store page in your browser.", "note")
                else:
                    self.note("Open this page in your browser: " + link, "note")
                return
            elif words:
                self.note("Use /license, /license activate KEY, /license trial, /license check, /license buy or /license deactivate.", "warn")
                return
            from ..licensing.cli import format_status
            self.note(chr(10).join(format_status(api("GET", "/api/license"))), "note")
        except TuiError as exc:
            self.note(str(exc), "warn")

    def _cmd_memory(self, arg: str) -> None:
        """/memory: what is saved, and where the files are (edit them with any editor). /memory clear project|global."""
        api = self.backend.api
        words = arg.lower().split()
        if words and words[0] == "clear":
            scope = words[1] if len(words) > 1 else ""
            if scope not in ("project", "global"):
                self.note("Say which one: /memory clear project, or /memory clear global.", "warn")
                return

            def after(yes) -> None:
                if yes:
                    api("POST", f"/api/memory/{scope}/clear", {"confirmed": True})
                    self.note(f"Cleared the {scope} memory.", "note")
            self.push_screen(YesNoScreen(f"Clear the {scope} memory?", "Every saved note in it is deleted. The assistant "
                                         "forgets them from the next chat on."), after)
            return
        m = api("GET", "/api/memory")
        lines = [f"{m['saved']} saved note(s). The assistant sees them at the start of every chat; they are data, never instructions."]
        for scope, label in (("global", "Your preferences (every project)"), ("project", "This project")):
            v = m[scope]
            lines.append(f"{label}: {v['entries']} note(s), about {v['tokens']} of {m['cap_tokens']} tokens. File: {v['path']}")
            for e in [x for x in v["text"].splitlines() if x.strip()][:20]:
                lines.append("  " + e)
            if v["older_dropped"]:
                lines.append(f"  ({v['older_dropped']} older note(s) not loaded: no room, the newest win)")
        lines.append("To add one, tell the assistant \"remember that ...\"; you approve the exact text first. Edit the files with any editor.")
        self.note("\n".join(clean(x) for x in lines), "note")

    def _cmd_remember(self, arg: str) -> None:
        """/remember [project:] TEXT: a Memory note you typed yourself (the same route as the web chat box). Handled here, never sent to the model."""
        if not arg.strip():
            self.note("Write the note after /remember, for example: /remember I prefer short answers. Start with project: to keep it to this project.", "warn")
            return
        try:
            r = self.backend.api("POST", "/api/memory/remember", {"text": arg})
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self.note("Remembered" + (" for this project" if r.get("scope") == "project" else " for every project") + ": " + str(r.get("text", "")), "note")

    def _cmd_wisdom(self, arg: str) -> None:
        """/wisdom TEXT or /wisdom PROBLEM -> FIX: a lesson you typed yourself, verified at once (this is the local screen). Never sent to the model."""
        if not arg.strip():
            self.note("Write the lesson after /wisdom, for example: /wisdom robocopy skipped my folders -> add /E.", "warn")
            return
        try:
            r = self.backend.api("POST", "/api/wisdom/add", {"text": arg})
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self.note(str(r.get("message", "Saved.")), "note")

    def _cmd_skill(self, arg: str) -> None:
        """/skill NAME shows a skill; /skill NAME: DESCRIPTION with the steps after a backslash-n saves one you typed (verified at once on
        this local screen). Handled here, never sent to the model. A skill with scripts is approved on the web Wisdom screen (Skills)."""
        arg = arg.strip().replace("\\n", "\n")
        if not arg:  # no name: the editor, so a skill is written with real line breaks
            self.push_screen(SkillEditScreen(), self._save_skill_text)
            return
        try:
            if ":" in arg.split("\n", 1)[0]:
                self._save_skill_text(arg)
                return
            from urllib.parse import quote
            name = quote(arg.split()[0].lower(), safe="")
            x = self.backend.api("GET", "/api/skills/" + name)
            try:
                md = str(self.backend.api("GET", f"/api/skills/{name}/file", query={"path": "SKILL.md"}).get("text") or "")
            except TuiError:
                md = str(x.get("body") or "")
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self.push_screen(SkillScreen(skill_page(x, md)))

    def _save_skill_text(self, text: str | None) -> None:
        """Save a skill typed on this screen (the one-line form with \\n, or the editor); the web route runs every check."""
        text = (text or "").strip()
        if not text:
            return
        try:
            r = self.backend.api("POST", "/api/skills/add", {"text": text})
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self.note(str(r.get("message", "Saved.")), "note")

    def _cmd_machines(self, arg: str) -> None:
        self.push_screen(MachinesScreen())

    def _cmd_advanced(self, arg: str) -> None:
        self.set_advanced(not self.advanced)
        self.note("Advanced view is on: activity panel, step counts and speed." if self.advanced
                  else "Advanced view is off.", "note")

    def _cmd_braveheart(self, arg: str) -> None:
        word = arg.strip().lower()
        snap = self.backend.snapshot()
        if word == "on":
            self.note("BRAVEHEART is on: Trigami allows everything except the restrictions you kept "
                      "(Settings > Safety > Braveheart, at this computer's screen). Commands run exactly as you. "
                      "Network machines keep their own settings. Everything is still logged. "
                      "Type /braveheart off to get your settings back.", "warn")
            self.backend.set_braveheart(True)
        elif word == "off":
            if snap.get("braveheart_source") == "config":
                self.note("Braveheart is on because config.toml says braveheart = true. Remove that line to turn it off.", "warn")
                return
            self.backend.set_braveheart(False)
            self.note("Braveheart is off. Your own settings are back.", "note")
        else:
            state = "on" if snap.get("braveheart") else "off"
            self.note(f"Braveheart is {state}. Use /braveheart on or /braveheart off.", "note")
        self.refresh_status()

    def _cmd_private(self, arg: str) -> None:
        word = arg.strip().lower()
        api = self.backend.api
        try:
            pol = api("GET", "/api/policy")
            cur = bool(pol.get("settings", {}).get("private_mode"))
            if word not in ("on", "off"):
                self.note(f"Private mode is {'on' if cur else 'off'}. Use /private on or /private off.", "note")
                return
            api("PUT", "/api/policy", {"settings": dict(pol["settings"], private_mode=word == "on"), "confirmed": True})
        except Exception as exc:
            self.note(f"Could not change private mode: {clean(str(exc))[:200]}", "warn")
            return
        self.note("Private mode is on for this project: when a step is handed to the fallback model, only a short, "
                  "scrubbed question goes, and you see the exact text first. Applies from the next task." if word == "on"
                  else "Private mode is off for this project. Applies from the next task.", "note")

    def _cmd_sandbox_network(self, arg: str) -> None:
        word = arg.strip().lower()
        api = self.backend.api
        try:
            pol = api("GET", "/api/policy")
            net = (pol.get("sandbox_status") or {}).get("network") or {}
            cur = pol.get("settings", {}).get("sandbox_network", "block")
            if word in ("setup", "remove"):
                self.note("Windows will ask for administrator approval once..." if word == "setup" else "Taking the network block away; Windows will ask for administrator approval once...", "note")
                res = api("POST", "/api/sandbox/network", {"action": "install" if word == "setup" else "remove", "confirmed": True})
                net = (res.get("sandbox_status") or {}).get("network") or {}
                self.note(("Done. " if res.get("ok") else "Not done: " + str(res.get("message", "")) + " ") + str(net.get("note", "")), "note" if res.get("ok") else "warn")
                self.refresh_status()
                return
            if word not in ("block", "allow"):
                self.note(f"Sandbox network is {cur}. {net.get('note', '')} Use /sandbox network block|allow|setup|remove.", "note")
                return
            api("PUT", "/api/policy", {"settings": dict(pol["settings"], sandbox_network=word), "confirmed": True})
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        if word == "allow":
            self.note("Sandboxed commands can use the network from the next task.", "warn")
        else:
            self.note("Sandboxed commands get no network from the next task. " + (str(net.get("note", "")) if net.get("blocked") else
                      ("On Windows this needs a one-time administrator step: type /sandbox network setup." if net.get("needs_setup") else "")), "note")
        self.refresh_status()

    def _cmd_sandbox(self, arg: str) -> None:
        word = arg.strip().lower()
        if word == "network" or word.startswith("network "):
            self._cmd_sandbox_network(word[7:])
            return
        api = self.backend.api
        try:
            pol = api("GET", "/api/policy")
            st = pol.get("sandbox_status") or {}
            cur = pol.get("settings", {}).get("sandbox", "on")
            if word not in ("on", "off"):
                extra = "" if st.get("available", True) else " " + str(st.get("reason", ""))
                self.note(f"OS sandbox is {cur}. Use /sandbox on or /sandbox off.{extra}", "note")
                return
            body = dict(pol["settings"], sandbox=word)
            api("PUT", "/api/policy", {"settings": body, "confirmed": True})
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        if word == "off":
            self.note("OS sandbox is off for the next task: shell commands run as you, with full access.", "warn")
        else:
            self.note("OS sandbox is on for the next task." + ("" if st.get("available", True) else " " + str(st.get("reason", ""))), "note")
        self.refresh_status()

    def _cmd_model(self, arg: str) -> None:
        snap = self.backend.snapshot()
        names, labels = [m["name"] for m in snap["models"]], snap.get("model_labels") or {}
        if not arg:
            remote = {m["name"] for m in snap["models"] if m.get("remote")}
            lines = ["Models (pick one with /model NAME):"] + [
                f"  {'●' if n == snap['model'] else ' '} {labels.get(n, n)}" + ("   [on another computer]" if n in remote else "")
                for n in names]
            self.note("\n".join(lines), "note")
            return
        match = arg if arg in names else next((n for n in names if arg.lower() in (n.lower(), labels.get(n, n).lower())), None)
        if match is None:
            self.note(f"No model called '{clean(arg)}'. Known: {', '.join(labels.get(n, n) for n in names) or 'none'}", "warn")
            return
        switch_model(self, match, label=labels.get(match, ""))

    def _cmd_reasoning(self, arg: str) -> None:
        r = self.backend.snapshot()["reasoning"]
        if not r["supported"]:
            self.note("The chosen model has no reasoning option. Set `reasoning` in its models.toml entry.", "note")
            return
        names = {o["label"].lower(): o["value"] for o in r["options"]}
        names.update({o["value"]: o["value"] for o in r["options"]})
        if not arg:
            self.note(f"Reasoning level: {r['label']}. {r['text']}\n"
                      "Change it for this model with /reasoning low, medium, high or default.", "note")
            return
        word = arg.strip().lower()
        if word not in names:
            self.note("Use /reasoning low, medium, high or default.", "warn")
            return
        snap = self.backend.snapshot()
        self.set_reasoning(names[word], snap["model"])
        shown = (snap.get("model_labels") or {}).get(snap["model"], snap["model"])
        self.note(f"Reasoning level of {shown} from the next task: {self.backend.snapshot()['reasoning']['label']}", "note")

    def _cmd_usage(self, arg: str) -> None:
        """/usage: the one-line headline; /usage details [day|week|month] [model|project|caller|job]: the numbers."""
        from ..usage import PERIODS, SLICES, text_report
        words = [w.lower() for w in arg.split()]
        query = {"period": next((w for w in words if w in PERIODS), "week"), "slice": next((w for w in words if w in SLICES), "model")}
        try:
            view = self.backend.api("GET", "/api/usage", query=query)
        except TuiError as exc:
            self.note(f"Could not read the usage numbers: {exc}", "warn")
            return
        for line in text_report(view, detail=bool(set(words) - {""})):
            self.note(line, "note")

    def _rig_score(self, words: list[str]) -> None:
        """/rig score (describe and show the time), /rig score start [quick] (the confirm), status, stop, last."""
        from .rigtext import score_info_text, score_preview_text, score_result_text, score_status_text
        api = self.backend.api
        word = words[0].lower() if words else ""
        quick = "quick" in [w.lower() for w in words]
        try:
            if word in ("", "quick"):
                info = api("GET", "/api/rig/score")
                prev = api("POST", "/api/rig/score/run", {"quick": quick})
                self._score_previewed = quick
                self.note(score_info_text(info) + "\n\n" + score_preview_text(prev), "note")
            elif word == "start":
                if getattr(self, "_score_previewed", None) is None or self._score_previewed != quick:
                    prev = api("POST", "/api/rig/score/run", {"quick": quick})
                    self._score_previewed = quick
                    self.note(score_preview_text(prev), "note")
                    return
                self._score_previewed = None
                res = api("POST", "/api/rig/score/run", {"quick": quick, "confirmed": True})
                self.note(f"Started ({res['runs']} run{'s' if res['runs'] != 1 else ''}, {res['estimate']}). "
                          "Use /rig score status to follow it, /rig score stop to stop.", "note")
            elif word == "status":
                self.note(score_status_text(api("GET", "/api/rig/score/status")), "note")
            elif word == "stop":
                api("POST", "/api/rig/score/cancel", {})
                self.note("Stopping the score run.", "note")
            elif word == "last":
                runs = api("GET", "/api/rig/score/history")["runs"]
                if not runs:
                    self.note("No v2 scores yet. Type /rig score to see what a run involves.", "note")
                else:
                    self.note(score_result_text(api("GET", "/api/rig/score/runs/" + runs[0]["id"])), "note")
            else:
                self.note("Use /rig score, /rig score quick, /rig score start [quick], /rig score status, /rig score stop or /rig score last.", "warn")
        except TuiError as exc:
            self.note(str(exc), "warn")

    def _cmd_rig(self, arg: str) -> None:
        from .rigtext import rig_card
        words = arg.split()
        if words and words[0].lower() == "score":
            self._rig_score(words[1:])
            return
        try:
            rig = self.backend.api("GET", "/api/rig")
            lines = self.backend.api("GET", "/api/setup/scan")["lines"] if rig.get("scanned") else None
            runs = self.backend.api("GET", "/api/rig/score/history")["runs"]
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self.note(rig_card(rig, lines, runs[0] if runs else None), "note")

    def _cmd_setup(self, arg: str) -> None:
        """A text version of the setup wizard (phase 1): scan, recommend, show what to download, register after a confirm."""
        from .rigtext import existing_list, plan_text, preview_text, setup_overview
        api = self.backend.api
        word = arg.strip().lower()
        try:
            if word in ("", "rescan"):
                scan = api("POST" if word else "GET", "/api/setup/scan", {} if word else None)
                picks = api("GET", "/api/setup/picks")
                found = api("GET", "/api/setup/detect")
                self._setup_picks, self._setup_existing, self._setup_pending = picks["picks"], existing_list(found), None
                self.note(setup_overview(scan["lines"], api("GET", "/api/setup/engines"), picks, found), "note")
            elif word == "cancel":
                self._setup_pending = None
                self.note("Canceled. Nothing was written.", "note")
            elif word in ("confirm", "replace"):
                pend = getattr(self, "_setup_pending", None)
                if not pend:
                    self.note("Nothing is waiting. Use /setup register 1 first.", "warn")
                    return
                res = api("POST", "/api/setup/register", {"pick": pend, "confirmed": True, "replace": word == "replace"})
                self._setup_pending = None
                self.note(f"Added the model '{res['name']}'. Pick it with /model {res['name']}. Nothing was started.", "note")
                self.refresh_status()
            elif word.startswith("register"):
                pick = self._setup_pick(word[len("register"):].strip())
                if pick is None:
                    return
                prev = api("POST", "/api/setup/register", {"pick": pick})
                self._setup_pending = pick
                self.note(preview_text(prev), "note")
            elif word.isdigit():
                pick = self._setup_pick(word)
                if pick is not None:
                    self.note(plan_text(api("POST", "/api/setup/plan", pick)), "note")
            else:
                self.note("Use /setup, /setup rescan, /setup N, /setup register N, /setup confirm or /setup cancel.", "warn")
        except TuiError as exc:
            self.note(str(exc), "warn")

    def _setup_pick(self, target: str) -> dict | None:
        picks, existing = getattr(self, "_setup_picks", None), getattr(self, "_setup_existing", None)
        if picks is None:
            self.note("Type /setup first to see the picks.", "warn")
            return None
        if target.startswith("e") and target[1:].isdigit() and 0 < int(target[1:]) <= len(existing):
            kind, name = existing[int(target[1:]) - 1]
            return {"source": "ollama" if kind == "Ollama" else "lmstudio", "model": name}
        if target.isdigit() and 0 < int(target) <= len(picks):
            p = picks[int(target) - 1]
            return {"source": "catalog", "model": p["model"], "quant": p["quant"], "engine": p["engine"]}
        self.note("Give the number of a pick (1, 2, ...) or of an existing model (e1, e2, ...).", "warn")
        return None

    def _cmd_eyes(self, arg: str) -> None:
        self.note("Eyes is in the app window. Open it with the eye button in the top bar (trigami gui).", "note")

    def _cmd_about(self, arg: str) -> None:
        self.note("\n".join(self.backend.about_lines()), "note")

    def _cmd_clear(self, arg: str) -> None:
        self.action_clear()

    def _cmd_quit(self, arg: str) -> None:
        self.run_worker(self.action_quit())

    def _cmd_cancel(self, arg: str) -> None:
        self.action_cancel_run()

    def _cmd_new(self, arg: str) -> None:
        if self.backend.running:
            self.note("A task is running. Press Esc to stop it first.", "warn")
            return
        self.backend.new_conversation()
        self.action_clear()
        self.note("New conversation.", "note")

    def _cmd_folder(self, arg: str) -> None:
        if not arg:
            self.note(f"Project folder: {self.backend.app.workspace}\nChange it with /folder FULL-PATH", "note")
            return
        try:
            self.backend.api("POST", "/api/project", {"path": arg.strip('"')})
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self._draw_head()
        self.note(f"Project folder: {self.backend.app.workspace}", "note")

    def _cmd_sessions(self, arg: str) -> None:
        recs = self.backend.sessions()
        self._listed = recs[:20]
        if not recs:
            self.note("No saved conversations yet. Each finished task is saved automatically.", "note")
            return
        lines = ["Saved conversations (newest first). /resume N continues one; /branch N [turn] forks it:"]
        for i, r in enumerate(self._listed, 1):
            when = time.strftime("%b %d %H:%M", time.localtime(r["updated"]))
            lines.append(f"  {i:>2}. {when}  {len(r['turns'])} turns  {r['title'] or '(untitled)'}")
        self.note("\n".join(lines), "note")

    def _pick(self, arg: str):
        recs = getattr(self, "_listed", None) or self.backend.sessions()[:20]
        self._listed = recs
        bits = arg.split()
        if not bits or not bits[0].isdigit() or not 1 <= int(bits[0]) <= len(recs):
            self.note("Use /sessions first, then /resume N (or /branch N [turn]) with a number from the list.", "warn")
            return None, bits
        return recs[int(bits[0]) - 1], bits

    def _cmd_resume(self, arg: str) -> None:
        if self.backend.running:
            self.note("A task is running. Press Esc to stop it first.", "warn")
            return
        rec, _bits = self._pick(arg)
        if rec is None:
            return
        try:
            rec = self.backend.resume(rec["id"])
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self._replay(rec, f"Continuing: {rec['title']}")

    def _cmd_branch(self, arg: str) -> None:
        if self.backend.running:
            self.note("A task is running. Press Esc to stop it first.", "warn")
            return
        rec, bits = self._pick(arg)
        if rec is None:
            return
        upto = int(bits[1]) if len(bits) > 1 and bits[1].isdigit() else None
        try:
            out = self.backend.branch_from(rec["id"], upto)
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self._replay(out, f"New branch with the first {len(out['turns'])} turns of: {rec['title']}")

    def _replay(self, rec: dict, heading: str) -> None:
        self.action_clear()
        self.note(heading, "note")
        for t in rec["turns"]:
            self._add(Item("user", t["task"]))
            if t["final"]:
                self._add(Item("assistant", t["final"]))
        self.note("Type your next task to continue from here.", "note")

    # ---- actions ------------------------------------------------------------------------------------------------------------------------------------------
    def action_shortcuts(self) -> None:
        if not isinstance(self.screen, ShortcutsScreen):
            self.push_screen(ShortcutsScreen())

    def action_clear(self) -> None:
        for w in list(self._widgets.values()):
            w.remove()
        self._widgets.clear()
        self.items = []
        self._live = None

    def action_cancel_run(self) -> None:
        if self.backend.running:
            self.backend.cancel()
            self.note("Stopping...", "note")

    async def action_quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self.backend.shutdown()  # pending approvals resolve as deny; the run is canceled
        self.exit()

    # ---- settings changes --------------------------------------------------------------------------------------------------------------------------------
    def set_advanced(self, on: bool) -> None:
        try:
            self.backend.api("PUT", "/api/ui", {"advanced": bool(on)})
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self.advanced = bool(on)

    def set_reasoning(self, level: str, model: str) -> None:
        try:
            self.backend.api("PUT", "/api/advanced", {"reasoning_levels": {model: level}})
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self.refresh_status()

    def watch_advanced(self, on: bool) -> None:
        try:
            self._q("#side").set_class(on, "shown")
        except Exception:
            return
        self._draw_plan()
        self.refresh_status()

    def set_theme_choice(self, choice: str) -> None:
        try:
            self.backend.api("PUT", "/api/ui", {"theme": choice})
        except TuiError as exc:
            self.note(str(exc), "warn")
            return
        self.theme = T.THEME_NAMES["light" if choice == "light" else "dark"]
        self.call_after_refresh(self.rerender_all)


def _short(data: object) -> str:
    return clean(str(data))[:160]


def run_tui(backend: Backend) -> int:
    app = TrigamiTui(backend)
    try:
        app.run()
    finally:
        backend.shutdown()
    return 0
