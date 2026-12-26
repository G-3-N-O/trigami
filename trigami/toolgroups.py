"""Per-run tool list (2.0.0): send only the optional tool groups a run needs.

Every tool definition is read by the model on every call. Four groups are large and needed by few tasks: the Office tools,
page viewing, Microsoft 365 (Graph) and network machines (remote). At the start of a run `decide` looks at the task (and the
earlier turns of the chat) once and leaves a group out only when nothing in that text points at it. The choice is fixed for
the whole run, so the tool list stays byte-identical from step to step and the prompt cache is not disturbed (the same pattern
as the packaging help, agent.py `_PACKAGING_TASK`).

When unsure, the group is in: the patterns are generous on purpose, a job (milestones, the worker) always gets every group,
and a call to a tool that was left out still runs (the executor and the policy are unchanged; only the list sent is smaller). The one
exception is a project on another machine (build 125): there the executor refuses the tools of this computer.
Nothing here touches the network or the disk.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

OFFICE = frozenset({"make_spreadsheet", "make_document", "make_slides", "view_document"})
PAGES = frozenset({"view_page"})
M365 = frozenset({"mail_folders", "mail_search", "mail_read", "mail_draft", "mail_send", "calendar_list", "calendar_free",
                  "calendar_create", "calendar_update", "calendar_cancel", "teams_list", "teams_read", "teams_post"})

_WORD = r"(?<![a-z0-9])(?:{})(?![a-z0-9])"
_OFFICE_RE = re.compile(_WORD.format(
    r"excel|xlsx|xlsm|xls|csv|spreadsheets?|workbooks?|worksheets?|docx?|documents?|word (?:documents?|files?|docs?)|ms word|"
    r"microsoft word|powerpoint|pptx?|slides?|slide ?decks?|decks?|presentations?|pdfs?|invoices?|memos?|letters?|letterhead|"
    r"resumes?|résumés?|cover letters?|brochures?|flyers?|office files?|odt|ods|odp|charts?|pivot|ledger|budget"), re.I)
_PAGES_RE = re.compile(_WORD.format(
    r"html?|css|scss|web ?pages?|pages?|websites?|web ?sites?|sites?|web ?apps?|webapp|browsers?|front[- ]?end|ui|ux|layout|dom|"
    r"javascript|js|typescript|ts|jsx|tsx|react|vue|svelte|angular|vite|node|npm|canvas|buttons?|click(?:s|ed|ing)?|forms?|"
    r"screenshots?|screens?|localhost|flask|django|fastapi|express|server|landing|dashboards?|responsive|mobile|phones?|styles?|"
    r"stylesheets?|widgets?|games?|animations?|svg|images?|pictures?|look(?:s)? like|design|colou?rs?|fonts?|url|http|https"), re.I)
_GRAPH_RE = re.compile(_WORD.format(
    r"onedrive|one drive|sharepoint|outlook|e-?mails?|mails?|inbox|calendars?|meetings?|teams|microsoft 365|m365|office 365|o365|"
    r"graph|appointments?|invites?|schedul(?:e|es|ed|ing)|my files|cloud files?"), re.I)
_REMOTE_RE = re.compile(_WORD.format(
    r"remote(?:ly)?|ssh|machines?|servers?|hosts?|vms?|virtual machines?|network|lan|deploy(?:s|ed|ing|ment)?|computers?|pcs?|"
    r"nas|raspberry|linux|mac|macbook|boxes|box|cluster|nodes?|sandbox"), re.I)

GROUPS = ("office", "pages", "graph", "remote")


def group_of(name: str) -> str | None:
    """The optional group a tool belongs to, or None for a tool that is always sent."""
    if name in OFFICE:
        return "office"
    if name in PAGES:
        return "pages"
    if name.startswith("graph_") or name in M365:
        return "graph"
    if name.startswith("remote_"):
        return "remote"
    return None


def _host_names(specs: dict) -> list[str]:
    """The names of the network machines that are on, read from the remote tools' `host` description (`one of: A (Windows), ...`)."""
    names: list[str] = []
    for spec in specs.values():
        if not str(getattr(spec, "name", "")).startswith("remote_"):
            continue
        try:
            desc = str(spec.parameters["properties"]["host"]["description"])
        except (AttributeError, KeyError, TypeError):
            continue
        tail = desc.split("one of:", 1)[-1]
        for part in tail.split(","):
            n = re.sub(r"\(.*?\)", "", part).strip()
            if n and n not in names:
                names.append(n)
    return names


def decide(specs: dict, text: str, *, all_groups: bool = False) -> frozenset[str]:
    """The tool names to leave out of this run's list. `text`: the task plus the earlier turns of the chat. `all_groups`: keep every
    group (a job, or anything that must not change). Only groups that have a tool in `specs` are considered."""
    if all_groups:
        return frozenset()
    text = str(text or "")
    present = {g for g in (group_of(n) for n in specs) if g}
    if not present:
        return frozenset()
    wanted = set()
    if _OFFICE_RE.search(text) or re.search(r"\.(?:xlsx|xlsm|docx|pptx|pdf|csv)\b", text, re.I):
        wanted.add("office")
    if _PAGES_RE.search(text) or re.search(r"\.(?:html?|css|js|jsx|tsx|svg|png|jpe?g)\b", text, re.I):
        wanted.add("pages")
    if _GRAPH_RE.search(text):
        wanted.add("graph")
    if _REMOTE_RE.search(text) or any(re.search(rf"(?<![\w-]){re.escape(h)}(?![\w-])", text, re.I) for h in _host_names(specs)):
        wanted.add("remote")
    out = present - wanted
    return frozenset(n for n in specs if group_of(n) in out)


def view(toolbox, skip: frozenset[str]):
    """What the prompt builders read: the toolbox itself when nothing is left out, else a stand-in whose `specs` and `schemas()` leave
    out the skipped tools (sorted by name, as Toolbox.schemas is, so the list stays byte-identical)."""
    if not skip:
        return toolbox
    specs = {n: s for n, s in toolbox.specs.items() if n not in skip}
    return SimpleNamespace(specs=specs, schemas=lambda: [specs[n].schema() for n in sorted(specs)])


def saved_chars(toolbox, skip: frozenset[str]) -> int:
    """Characters of tool definitions left out (for the run's event and the report)."""
    import json
    total = 0
    for n in skip:
        spec = toolbox.specs.get(n)
        if spec is None:
            continue
        try:
            total += len(json.dumps(spec.schema()))
        except Exception:  # noqa: BLE001
            pass
    return total
