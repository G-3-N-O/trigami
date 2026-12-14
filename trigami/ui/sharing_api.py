"""GUI routes for PC sync (Pro) and QuantLink sharing (build 104). Plug-in module: see PLUGIN_MODULES in api.py. Every route is this
computer's own screen only (the plug-in default): the switch, the folder and "delete what I sent" are never changed from a phone.
Logic lives in trigami/quantlink.py and trigami/pcsync.py (both import-guarded here: a copy without them answers "not available").

QuantLink sharing (Free and Pro; collect-only in this release)
  GET    /api/quantlink          {available, share: "on"|"off"|null, needs_notice, region_default, count, sent: [...], coming}
  PUT    /api/quantlink          {share: bool}: the Settings switch / "Stop sharing" (turning it off drops anything queued)
  POST   /api/quantlink/notice   the one-time first-start line was shown: records that, and sets the starting choice (on, or off where the
                                 region rule says off) when nothing was decided yet. Nothing is sent before this has been called once.
  POST   /api/quantlink/review   preview scrubbed lessons or confirm a matching digest and selected indices
  POST   /api/quantlink/delete   "Delete what I sent": asks the server to remove this install's submissions
PC sync (Pro)
  GET    /api/pcsync             {available, pro, line, folder, status...}
  POST   /api/pcsync/folder      {path}: pick the sync folder (turns sync on)
  POST   /api/pcsync/sync        Sync now
  DELETE /api/pcsync             Turn off
"""

from __future__ import annotations

from .store import ApiError

COMING = "QuantLink lessons are coming to Pro; sharing now helps build the library."
PRO_LINE = "PC sync is part of Trigami Pro. See Settings > About."
SENT_LIMIT = 50


def _body(req) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def _ql():
    try:
        from .. import quantlink
        return quantlink
    except Exception:
        return None


def _sync():
    try:
        from .. import pcsync
        return pcsync
    except Exception:
        return None


def _clip(v, n: int = 400):
    if isinstance(v, dict):
        return {str(k)[:40]: _clip(x, n) for k, x in list(v.items())[:20]}
    if isinstance(v, (list, tuple)):
        return [_clip(x, n) for x in list(v)[:20]]
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    return str(v)[:n]


def _state(app) -> dict:
    q = _ql()
    if q is None:
        return {"available": False, "share": None, "needs_notice": False, "region_default": "off", "count": 0, "sent": [], "coming": COMING}
    st = {}
    try:
        st = q.consent_state(app.home) or {}
    except Exception:
        st = {}
    share = st.get("quantlink_share", st.get("share"))
    share = share if share in ("on", "off") else None
    try:
        needs = bool(q.needs_notice(app.home))
    except Exception:
        needs = False
    try:
        sent = list(q.sent(app.home) or [])
    except Exception:
        sent = []
    region = st.get("quantlink_region_default", st.get("region_default"))
    if region not in ("on", "off"):
        # Not decided yet (no installer page): the region rule says what the first-start line offers.
        try:
            region = q.region_default_for(q.region_iso2())
        except Exception:
            region = "off"
    return {"available": True, "share": share, "needs_notice": needs, "region_default": "on" if region == "on" else "off",
            "count": len(sent), "sent": [_clip(x) for x in sent[:SENT_LIMIT]], "coming": COMING}


def _require_sharing_screen(app) -> None:
    # The general plug-in gate can permit writes from a trusted home device.
    from . import localaccess
    if localaccess.physically_remote(app):
        raise ApiError(403, "Manage lesson sharing on the computer running Trigami.")


def get_quantlink(app, req):
    _require_sharing_screen(app)
    return 200, _state(app)


def put_quantlink(app, req):
    _require_sharing_screen(app)
    q = _ql()
    if q is None:
        raise ApiError(404, "QuantLink sharing is not in this copy of Trigami")
    want = _body(req).get("share")
    if not isinstance(want, bool):
        raise ApiError(400, "share must be true or false")
    # set_share records that the person has seen the choice (so a later start does not show the line again). mark_notice_shown is NOT called first:
    # for an undecided person outside the EU it would briefly save share=on, which a sender thread could read (review L2).
    try:
        q.set_share(app.home, want, "settings")
    except (OSError, ValueError):
        raise ApiError(409, "Could not save your choice. Check the local sharing history before trying again.") from None
    return 200, _state(app)


def post_notice(app, req):
    _require_sharing_screen(app)
    q = _ql()
    if q is None:
        return 200, _state(app)
    # First start without the installer page: mark_notice_shown applies the region rule when nothing was decided yet
    # (on elsewhere; off for EU/EEA, UK, Switzerland and unknown regions, where the line offers an active yes).
    q.mark_notice_shown(app.home)
    return 200, _state(app)


def post_review(app, req):
    """Local screen only. The request carries decision indices, never lesson text."""
    _require_sharing_screen(app)
    q = _ql()
    if q is None:
        raise ApiError(404, "QuantLink is unavailable")
    body = _body(req)
    if body and (set(body) != {"digest", "selected"} or not isinstance(body["digest"], str)
                 or len(body["digest"]) != 64 or not isinstance(body["selected"], list)
                 or len(body["selected"]) > q.BATCH):
        raise ApiError(400, "Review the current lessons and try again.")
    result = q.share_pending_sync(app.home, approval=body.get("digest", ""), selected=body.get("selected"))
    return 200, result


def post_delete(app, req):
    _require_sharing_screen(app)
    q = _ql()
    if q is None:
        raise ApiError(404, "QuantLink sharing is not in this copy of Trigami")
    try:
        r = q.delete_sent(app.home)
    except Exception:
        raise ApiError(502, "Could not reach QuantLink just now. Nothing was changed; try again later.") from None
    if isinstance(r, dict) and r.get("ok") is False:
        raise ApiError(502, str(r.get("error") or "Could not reach QuantLink just now. Try again later.")[:200])
    out = _state(app)
    out["deleted"] = int(r.get("deleted", 0)) if isinstance(r, dict) else (int(r) if isinstance(r, int) else 0)
    return 200, out


# ---- PC sync -----------------------------------------------------------------------------------------------------------
def _pro() -> bool:
    try:
        from .. import licensing
        return bool(licensing.allows("pc_sync"))
    except Exception:
        return False


def _sync_state(app) -> dict:
    s = _sync()
    pro = _pro()
    if s is None:
        return {"available": False, "pro": pro, "line": PRO_LINE if not pro else "PC sync is not in this copy of Trigami.", "folder": ""}
    if not pro:
        return {"available": True, "pro": False, "line": PRO_LINE, "folder": ""}
    try:
        st = s.status(app.home)
    except Exception:
        st = {}
    out = _clip(st if isinstance(st, dict) else {"line": st}, 300)
    out.update({"available": True, "pro": True})
    out.setdefault("folder", "")
    return out


def _need_pro():
    if not _pro():
        raise ApiError(403, PRO_LINE)
    s = _sync()
    if s is None:
        raise ApiError(404, "PC sync is not in this copy of Trigami")
    return s


def get_pcsync(app, req):
    return 200, _sync_state(app)


def post_folder(app, req):
    s = _need_pro()
    path = _body(req).get("path")
    if not isinstance(path, str) or not path.strip() or len(path) > 1000 or "\x00" in path:
        raise ApiError(400, "pick a folder")
    try:
        s.set_folder(app.home, path.strip())
    except Exception as exc:
        raise ApiError(400, str(exc)[:200] or "That folder cannot be used.") from None
    return 200, _sync_state(app)


def post_sync(app, req):
    s = _need_pro()
    try:
        s.sync_now(app.home)
    except Exception as exc:
        raise ApiError(400, str(exc)[:200] or "Sync did not work. Try again.") from None
    return 200, _sync_state(app)


def delete_pcsync(app, req):
    s = _need_pro()
    try:
        s.disable(app.home)
    except Exception:
        pass
    return 200, _sync_state(app)


ROUTES = [
    ("GET", r"/api/quantlink", get_quantlink),
    ("PUT", r"/api/quantlink", put_quantlink),
    ("POST", r"/api/quantlink/notice", post_notice),
    ("POST", r"/api/quantlink/delete", post_delete),
    ("POST", r"/api/quantlink/review", post_review),
    ("GET", r"/api/pcsync", get_pcsync),
    ("POST", r"/api/pcsync/folder", post_folder),
    ("POST", r"/api/pcsync/sync", post_sync),
    ("DELETE", r"/api/pcsync", delete_pcsync),
]
