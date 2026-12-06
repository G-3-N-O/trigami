"""GUI routes for end-of-task offers (build 69, package A7, item 77). Plug-in module: see PLUGIN_MODULES in api.py.

GET  /api/offers?chat=<id>        the offer or question at the end of the chat's LAST answer (buttons for the page)
GET  /api/offers/check-first      {"on": bool}: is "Check with me first" set for the next task
PUT  /api/offers/check-first      {"on": bool}: set it (it turns itself off when the next task starts)

All three are open to a signed-in phone (remote_ok): they only read a saved answer and change how careful the next task is."""

from __future__ import annotations

import re

from .. import offers
from .store import ApiError

_CHAT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def get_offer(app, req):
    chat = str((req.query or {}).get("chat") or "").strip()
    if chat and not _CHAT_ID.fullmatch(chat):
        raise ApiError(400, "that chat id is not valid")
    chats = app.chats
    rec = chats.get(chat) if chat else chats.record
    turns = (rec or {}).get("turns") or []
    if not turns:
        return 200, {"offer": None}
    turn = turns[-1]  # an older answer is old news: once the person answers, the last turn is their reply
    found = offers.detect(turn.get("final")) if str(turn.get("status", "")) == "done" else None
    return 200, {"offer": found, "run": str(turn.get("run_id") or ""), "turn": len(turns)}


def get_check_first(app, req):
    return 200, {"on": offers.check_first()}


def put_check_first(app, req):
    body = req.body if isinstance(req.body, dict) else {}
    if not isinstance(body.get("on"), bool):
        raise ApiError(400, "send {\"on\": true} or {\"on\": false}")
    return 200, {"on": offers.set_check_first(body["on"])}


ROUTES = [
    ("GET", r"/api/offers", get_offer, ("remote_ok",)),
    ("GET", r"/api/offers/check-first", get_check_first, ("remote_ok",)),
    ("PUT", r"/api/offers/check-first", put_check_first, ("remote_ok",)),
]
