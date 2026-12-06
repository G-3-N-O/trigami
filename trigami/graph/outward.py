"""What leaves the person's hands: the Microsoft 365 actions that reach other people (an email, a reply, a forward, an invitation, a
cancellation, a Teams message, a share link). No network, no state: given the tool name and its arguments this says what the action
would do, in plain words, or "" when the call stays between the person and Microsoft (a read, a draft, a calendar entry with nobody
invited). The policy turns a non-empty answer into a LOCKED confirm that no profile, auto-allow list, remembered answer or Braveheart
can answer for the person; the tools send exactly the arguments the card showed (nothing is looked up between the OK and the send)."""

from __future__ import annotations

import re

from .untrusted import neutralize, one_line

OUTWARD_TOOLS = frozenset({"mail_send", "calendar_update", "calendar_cancel", "teams_post", "graph_share_link"})
CONDITIONAL_TOOLS = frozenset({"calendar_create"})            # outward only when somebody is invited
MAX_BODY = 12000                                              # a body longer than this is refused, so the card can show all of it
_ADDR = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~\-]{1,64}@[A-Za-z0-9.\-]{1,255}\.[A-Za-z]{2,63}")   # plain ASCII addresses only: no hidden or reordering characters


def parse_addrs(raw: object, what: str = "recipients") -> list[str]:
    """A list or a comma/semicolon separated text of email addresses -> a clean list. Raises ValueError with a plain sentence."""
    if raw in (None, "", []):
        return []
    items = re.split(r"[;,\s]+", raw.strip()) if isinstance(raw, str) else raw
    if not isinstance(items, list) or len(items) > 50:
        raise ValueError(f"{what}: a list of at most 50 email addresses")
    out: list[str] = []
    for it in items:
        if not isinstance(it, str):
            raise ValueError(f"{what}: each one is an email address")
        a = it.strip()
        if not a:
            continue
        m = re.fullmatch(r"(?:.*<)?\s*(" + _ADDR.pattern + r")\s*>?", a)
        if not m:
            raise ValueError(f"{what}: '{one_line(a, 60)}' is not an email address")
        addr = m.group(1)
        if addr.lower() not in [x.lower() for x in out]:
            out.append(addr)
    return out


def attachment_paths(raw: object) -> list[str]:
    """The workspace paths named in `attachments` (text separated by ;, or a list), as the tool reads them."""
    if raw in (None, "", []):
        return []
    items = [x.strip() for x in raw.split(";") if x.strip()] if isinstance(raw, str) else raw
    return [p for p in items if isinstance(p, str)][:10] if isinstance(items, list) else []


def _names(paths: object, resolved: dict | None = None) -> str:
    return ", ".join(one_line(p, 100) + (f" (= {one_line(resolved[p], 200)})" if resolved and resolved.get(p) else "") for p in attachment_paths(paths))


def _txt(v: object, n: int = 4000) -> str:
    s = neutralize(str(v or ""))
    return s[:n] + (f" ... ({len(s) - n} more characters; the whole text is in the arguments below)" if len(s) > n else "")


def _addrs(v: object) -> str:
    try:
        return ", ".join(parse_addrs(v)) or "(nobody)"
    except ValueError:
        return one_line(v, 200)          # the tool refuses it; the card still shows what was asked


def reason(tool: str, args: dict, display: str = "", resolved: dict | None = None) -> str:
    """The sentence for the card, or "" when `tool` with these arguments does not reach anybody. `display` is extra text read from
    Microsoft for the card (the original sender and subject of a reply); it is display only and never decides anything."""
    a = args if isinstance(args, dict) else {}
    extra = f" [untrusted text read from Microsoft 365: {display}]" if display else ""
    if tool == "mail_send":
        if a.get("reply_to"):
            who = "everyone on" if a.get("reply_all") is True else "the sender of"
            return f"SEND A REPLY to {who} the email {one_line(a.get('reply_to'), 60)}{extra}. Text: {_txt(a.get('body'))}"
        if a.get("forward"):
            return (f"FORWARD the email {one_line(a.get('forward'), 60)} (with its attachments) to {_addrs(a.get('to'))}{extra}. "
                    f"Added text: {_txt(a.get('body'))}")
        att = _names(a.get("attachments"), resolved)
        return (f"SEND AN EMAIL to {_addrs(a.get('to'))}; cc {_addrs(a.get('cc'))}; bcc {_addrs(a.get('bcc'))}; subject '{one_line(a.get('subject'), 200)}'; "
                f"{'attachments: ' + att if att else 'no attachments'}. Text: {_txt(a.get('body'))}")
    if tool == "mail_draft":
        att = _names(a.get("attachments"), resolved)
        return f"UPLOAD LOCAL FILES to Outlook as attachments of a draft ({att}); nothing is sent" if att else ""
    if tool == "calendar_create":
        try:
            who = parse_addrs(a.get("attendees"), "attendees")
        except ValueError:
            who = ["(invalid)"]
        if not who:
            return ""
        return (f"SEND CALENDAR INVITATIONS for '{one_line(a.get('subject'), 200)}' ({one_line(a.get('start'), 40)} to {one_line(a.get('end'), 40)}) "
                f"to {', '.join(who)}. Text: {_txt(a.get('body'))}")
    if tool == "calendar_update":
        who = (f" The guest list becomes EXACTLY: {_addrs(a.get('attendees'))}. Anyone invited now who is not named is removed and told."
               if "attendees" in a else "")
        when = "".join(f" {k}: {one_line(a.get(k), 40)}." for k in ("start", "end", "timezone") if a.get(k))
        return (f"CHANGE the calendar event {one_line(a.get('event_id'), 60)}{extra}; people invited to it are told.{who}{when} "
                f"Subject: {one_line(a.get('subject'), 200)}. Text: {_txt(a.get('body'), 1500)}")
    if tool == "calendar_cancel":
        return f"CANCEL the calendar event {one_line(a.get('event_id'), 60)}{extra}; people invited to it are told. Message: {_txt(a.get('message'))}"
    if tool == "teams_post":
        if a.get("chat_id"):
            where = f"the Teams chat {one_line(a.get('chat_id'), 80)}"
        else:
            where = f"the Teams channel {one_line(a.get('channel_id'), 80)} of team {one_line(a.get('team_id'), 80)}"
            if a.get("reply_to"):
                where = f"a reply to message {one_line(a.get('reply_to'), 60)} in " + where
        return f"POST A TEAMS MESSAGE in {where}{extra}. Text: {_txt(a.get('text'))}"
    if tool == "graph_share_link":
        return (f"CREATE A SHARE LINK ({one_line(a.get('type') or 'view', 10)}, anyone in your organization who has it) for the item "
                f"{one_line(a.get('item_id'), 80)}{extra}")
    return ""
