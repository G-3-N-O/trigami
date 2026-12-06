"""Routes for the tripwire (build 66, D2): the "Changed outside Trigami" list.

GET  /api/tripwire                  the notice: items, the restore question, the older-version question
POST /api/tripwire/approve {id, hash}   trust this item as it is now (only if it still has the hash that was shown)
POST /api/tripwire/delete {id, hash}    remove it (a setting goes back to its last value), same rule
POST /api/tripwire/trust-restore        {what: "restore"} the one question for a restored backup, or {what: "older", items: [{id, hash}]}
                                        for changes an older version made (only the items shown, only if unchanged). This computer only.

Approve and delete for settings, cameras, own_hardware, machines and anything with scripts or commands are this computer's screen only.
The rest (text-only lessons and skills, notes, pictures) may come from another device the way remote approval of lessons works: the
setting "Allow approving lessons from other devices" and a tap on the paired phone."""
from __future__ import annotations

import threading

from .. import tripwire
from .mcp_api import _local_only
from .localonly import PHONE_GOTO, PHONE_HINT
from .store import ApiError

APPROVAL_S = 120.0
_lock = threading.Lock()
_waiting: set[str] = set()


def _audit(app, what: str, args: dict, *, verdict: str = "allow", reason: str = "") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"tripwire_{what}", args, verdict=verdict, auto_allowed=False, confirmed=verdict == "allow", reason=reason)
    except Exception:
        pass


def get_tripwire(app, req):
    return 200, tripwire.notice(app.home)


def _hash(b: dict) -> str:
    h = b.get("hash")
    if not isinstance(h, str) or not (8 <= len(h) <= 128):
        raise ApiError(400, "send the hash of the item as it was shown")
    return h


def _item(app, b: dict) -> dict:
    iid = b.get("id")
    if not isinstance(iid, str) or not iid or len(iid) > 200:
        raise ApiError(400, "id must be the id of an item in the list")
    item = tripwire.find(app.home, iid)
    if item is None:
        raise ApiError(404, "that item is not in the list (any more)")
    if item["why"] != "removed" and item.get("hash") != _hash(b):
        raise ApiError(409, "that item changed since you looked at it; the list is reloaded")
    return item


def _from_this_computer_or_phone(app, item: dict, what: str) -> None:
    from .remote_api import _is_remote_request
    args = {"id": item["id"][:100]}
    if tripwire._local_only(app.home, item):
        _local_only(app, f"tripwire_{what}", args)
        return
    if not _is_remote_request(app):
        return
    from ..remote.store import read_wisdom_setting
    if not read_wisdom_setting(app.home):
        _audit(app, what, args, verdict="deny", reason="refused over a remote GUI: approving from other devices is off")
        from .localonly import refusal_message
        raise ApiError(403, refusal_message(app))
    from .phone_api import bridge
    ph = bridge(app)
    if not ph.active() or ph.blocked_reason():
        raise ApiError(409, PHONE_HINT + " This needs a tap on your phone.", PHONE_GOTO)
    with _lock:
        if item["id"] in _waiting:
            raise ApiError(409, "A request about this item is already waiting for your phone.")
        _waiting.add(item["id"])
    try:
        text = tripwire.describe(app.home, item)[:600]
        verb = "Trust this change" if what == "approve" else "Delete this"
        ok = app.broker.ask_phone_only(
            "tripwire", f"tripwire_{what}", f"{verb} (it was made outside Trigami):\n{text}",
            "Someone asked from another device (not this computer). Approve only if it was you.", "wisdom.approve_device", "", APPROVAL_S)
    finally:
        with _lock:
            _waiting.discard(item["id"])
    if not ok:
        _audit(app, what, args, verdict="deny", reason="the phone did not approve")
        raise ApiError(403, "Your phone did not approve it, so nothing changed.")


def post_approve(app, req, b: dict):
    item = _item(app, b)
    _from_this_computer_or_phone(app, item, "approve")
    if not tripwire.approve(app.home, item["id"], item.get("hash") or None):
        raise ApiError(409, "that item changed since you looked at it; the list is reloaded")
    _audit(app, "approve", {"id": item["id"][:100]})
    return 200, tripwire.notice(app.home)


def post_delete(app, req, b: dict):
    item = _item(app, b)
    _from_this_computer_or_phone(app, item, "delete")
    if not tripwire.delete(app.home, item["id"], item.get("hash") or None):
        raise ApiError(400, "that could not be removed here; use its own screen")
    _audit(app, "delete", {"id": item["id"][:100]})
    return 200, tripwire.notice(app.home)


def post_trust_restore(app, req, b: dict):
    _local_only(app, "tripwire_trust", {"what": str(b.get("what") or "restore")[:10]})
    what = str(b.get("what") or "restore")
    if what == "older":
        items = b.get("items")
        if not isinstance(items, list) or len(items) > 500 or not all(isinstance(i, dict) and isinstance(i.get("id"), str)
                                                                      and isinstance(i.get("hash"), str) for i in items):
            raise ApiError(400, "send the items as they were shown, each with its id and hash")
        n = tripwire.approve_group(app.home, [(i["id"], i["hash"]) for i in items])
        _audit(app, "trust_older", {"items": n})
    elif what == "restore":
        if not tripwire.trust_restore(app.home):
            raise ApiError(500, "could not reset the record; try again")
        _audit(app, "trust_restore", {})
    else:
        raise ApiError(400, "what must be restore or older")
    return 200, tripwire.notice(app.home)
