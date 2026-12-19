"""GUI routes for Wisdom, the lessons bank (build 61, item 11): list with counts and search, edit, delete, restore from the
archive, export, the on/off switch, and switching a built-in lesson off. A lesson is advice and changes no rule, so these
are allowed from any signed-in screen; each change is written to the audit log."""

from __future__ import annotations

import re
import threading

from ..cli import clean
from ..wisdom import AUTO_MODES, SIZE_CAPS, _pending, content_hash
from . import localaccess
from .localonly import PHONE_GOTO, PHONE_HINT
from .mcp_api import _audit as _mcp_audit
from .mcp_api import _local_only
from .. import outcomes
from .store import ApiError

MAX_QUERY = 80
MAX_BATCH = 20  # most lessons one phone confirmation may cover
APPROVAL_S = 120.0  # how long the phone has to answer; no answer means no
_lock = threading.Lock()
_waiting: set[str] = set()
CARD_MAX = 3500  # the phone card's lesson list; phone.MAX_TEXT is 4000 with the explanation line


def _wisdom(app):
    """A fresh view of the files on every call: a run writes to the same files from its own Wisdom object."""
    from ..wisdom import Wisdom
    return Wisdom(app.home)


def _audit(app, what: str, args: dict, *, verdict: str = "allow", confirmed: bool = True, reason: str = "") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"wisdom_{what}", args, verdict=verdict, auto_allowed=False, confirmed=confirmed, reason=reason)
    except Exception:
        pass


def _outside(app) -> dict:
    """{lesson id: why} added or changed outside Trigami (the tripwire's held list; HOLD_ALL counts for every id). Never raises; when
    the check itself errors every lesson counts as flagged (fails closed, build 67 review L6)."""
    try:
        from .. import tripwire
        return tripwire.held(app.home, "lesson")
    except Exception:
        from .. import tripwire
        return tripwire._Held({tripwire.HOLD_ALL: "error"})


def _marks(x: dict) -> dict:
    """Build 69 (items 70 and 90): what the page needs to sort by what helped and to mark what is worth cleaning up. judged = showings
    that were followed by a next step (helped + did not help); the rate is None until a lesson was judged enough times to mean something."""
    import time
    from .. import wisdom_tuning as T
    h, u = int(x.get("helped", 0)), int(x.get("unhelped", 0))
    judged = h + u
    rate = round(h / judged, 3) if judged >= T.MIN_JUDGED else None
    age_days = (time.time() - float(x.get("created") or 0)) / 86400 if x.get("created") else 0
    builtin = str(x.get("id", "")).startswith("builtin:")
    scope = str(x.get("scope", "global"))
    return {"judged": judged, "helped_rate": rate, "last_helped": float(x.get("last_helped") or 0), "last_used": float(x.get("last_used") or 0),
            "flag": str(x.get("flag") or ""), "needs_rewrite": bool(x.get("flag")),
            "never_used": (not builtin) and int(x.get("shown", 0)) == 0 and age_days >= T.NEVER_USED_DAYS,
            "unhelpful": (not builtin) and judged >= T.UNHELPFUL_MIN_JUDGED and h / max(1, judged) <= T.FLAG_MAX_RATE,
            "only_project": scope.startswith("project:"), "repaired": bool(x.get("trigger_fix"))}


def _view(x: dict, outside=None) -> dict:
    t = x.get("trigger") or {}
    return {**_marks(x), "outside": bool(outside is not None and x["id"] in outside), "one_at_a_time": _holds_a_command(x), "id": x["id"], "scope": x.get("scope", "global"), "wrong": clean(x.get("wrong", ""))[:300], "works": clean(x.get("works", ""))[:300],
            "source": x.get("source", ""), "pack_id": clean(str(x.get("pack_id") or ""))[:60], "untrusted": bool(x.get("untrusted")), "shown": int(x.get("shown", 0)), "helped": int(x.get("helped", 0)), "unhelped": int(x.get("unhelped", 0)),
            "archived": x.get("status") in ("archived", "retired") or bool(x.get("archived")), "status": x.get("status", ""), "hash": content_hash(x), "pending": _pending(x), "disabled": bool(x.get("disabled")), "created": x.get("created", 0),
            "trigger": clean(", ".join(f"{k}: {v if not isinstance(v, list) else ' / '.join(v)}" for k, v in t.items()))[:200],
            # build 64 (Wisdom 2): retirement, where the OK came from, pins, the optional search fields and the thumbs
            "retired": x.get("status") == "retired", "verified_by": clean(str(x.get("verified_by", "")))[:20], "pinned": bool(x.get("pinned")),
            "tags": clean(str(x.get("tags", "")))[:120], "software": clean(str(x.get("software", "")))[:40], "version": clean(str(x.get("version", "")))[:20],
            "error": clean(str(x.get("error", "")))[:300], "thumbs_up": int(x.get("thumbs_up", 0)), "thumbs_down": int(x.get("thumbs_down", 0)),
            # build 69 round 2: may a cloud model be shown it (typed or widened by the user, or learned in this project), and which help it came from
            "cloud_ok": x.get("source") in ("builtin", "user", "correction") or bool(x.get("user_edited")) or str(t.get("learned_in") or "") == "*",
            "learned_in": clean(str(t.get("learned_in") or ""))[:80], "help_source": str(t.get("help") or "") if str(t.get("help") or "") in ("web", "fallback") else ""}


def _project_key(app) -> str:
    try:
        from ..config import project_key
        return project_key(app.workspace) if app.workspace else ""
    except Exception:
        return ""


def get_run_used(app, req, rid: str):
    """Build 69: every lesson AND skill put in front of the model in one run, in one list, oldest first. Each row is
    {kind: "lesson" | "skill", id, name, run_id, step, when, why, mode, next_ok}: `when` is start, command, failure or stuck; `why` says what
    matched and how well; `next_ok` is true, false or null (the step after it, whether it worked; null when not known)."""
    if not _RUN_ID.fullmatch(rid):
        raise ApiError(400, "run id must be letters, digits, dashes and underscores")
    rows = []
    try:
        rows += _wisdom(app).run_records(rid)
    except Exception:
        raise ApiError(500, "The lesson records could not be read.") from None
    try:
        from ..skills import SkillStore
        rows += [{k: clean(str(v))[:300] if isinstance(v, str) else v for k, v in r.items()} for r in SkillStore(app.home).run_records(rid)]
    except Exception:
        pass  # a home with no skills yet has no table
    rows.sort(key=lambda r: (int(r.get("step") or 0), float(r.get("at") or 0)))
    from .. import wisdom as _w
    for r in rows:
        r["name"] = clean(str(r.get("name", "")))[:160]
        r["why"] = clean(str(r.get("why", "")))[:300]
        r["stage"] = _w.stage_of(r.get("when"))  # preload | failure | before_command | no_progress
    stages: dict[str, dict] = {}
    for r in rows:
        st = stages.setdefault(r["stage"], {"shown": 0, "next_ok": 0, "next_failed": 0})
        st["shown"] += 1
        if r.get("next_ok") is True:
            st["next_ok"] += 1
        elif r.get("next_ok") is False:
            st["next_failed"] += 1
    try:
        answered = _wisdom(app).answered_help(run_id=rid)
    except Exception:
        answered = {"answered": 0, "shown": 0, "web": 0, "fallback": 0}
    return 200, {"run_id": rid, "used": rows, "lessons": sum(1 for r in rows if r["kind"] == "lesson"), "skills": sum(1 for r in rows if r["kind"] == "skill"),
                 "stages": stages, "answered_instead_of_help": answered}


def get_wisdom(app, req):
    rid = str(req.query.get("run", "") or "")
    if rid:  # build 69: GET /api/wisdom?run=<run id> lists what that run used (lessons and skills together)
        return get_run_used(app, req, rid)
    w = _wisdom(app)
    q = str(req.query.get("q", ""))[:MAX_QUERY]
    from .. import wisdom as _w
    _w.wisdom_key()  # makes the key note (where the approval key lives, when it is not an OS secret store) known
    from ..remote.store import read_wisdom_setting
    # Build 67: "remote" is what the page uses to pick the approve buttons, so it is false when this request may approve without the
    # phone (this computer's screen, or the home network with the switch on). "physically_remote" and "home_trust" say which it is
    # (edit, pin and the other strict buttons still need the screen).
    out = _outside(app)
    extra = {}
    if not localaccess.physically_remote(app):  # build 69 (W2, item 82): the one-time offer is for this computer's own screen only
        o = w.scope_offer(show=not q)
        extra["scope_offer"] = {"n": o["n"], "show": o["show"], "lessons": [
            {"id": x["id"], "wrong": clean(x["wrong"])[:300], "works": clean(x["works"])[:300], "project": "this project" if x["scope"] == "project:" + _project_key(app) else "another project"} for x in o["lessons"]]}
    return 200, {**extra, "enabled": w.enabled, "counts": w.counts(), "lessons": [_view(x, out) for x in w.all(q)], "key_note": _w.KEY_NOTE,
                 "allow_remote_approve": read_wisdom_setting(app.home), "remote": not localaccess.shows_local(app, "wisdom_approve"),
                 "physically_remote": localaccess.physically_remote(app), "home_trust": localaccess.on_home(app), "max_batch": MAX_BATCH,
                 "project_key": _project_key(app),  # build 63 preview: lets the page say "this project" instead of a code
                 **_numbers(w)}


def _numbers(w) -> dict:
    """Build 64: the settings, the size on disk and the "right on the first try" share (last 7 and 30 days)."""
    s = w.settings()
    return {"settings": {"auto_approve": s["auto_approve"], "size_cap": s["size_cap"], "tampered": bool(s.get("tampered")), "origin_tampered": bool(s.get("origin_tampered")), "origin_redirected": bool(s.get("origin_redirected")), "origin_changed": bool(s.get("origin_changed"))}, "size_caps": list(SIZE_CAPS), "auto_modes": list(AUTO_MODES),
            "size_bytes": w.size_bytes(), "first_try": {"7": w.first_try_share(7), "30": w.first_try_share(30)},
            # build 69 round 2: how often a lesson learned from web or fallback help answered a failure again, and the next step worked
            "answered_instead_of_help": {"7": w.answered_help(days=7), "30": w.answered_help(days=30)}}


def get_export(app, req):
    return 200, {"lessons": [_view(x) for x in _wisdom(app).export()]}


def _id(b: dict) -> str:
    lid = b.get("id")
    if not isinstance(lid, str) or not lid or len(lid) > 40:
        raise ApiError(400, "id must be the lesson's id")
    return lid


def post_edit(app, req, b: dict):
    _local_only(app, "wisdom_edit", {"id": str(b.get("id"))[:40]})  # text that reaches the model's prompt: this computer's screen only, like memory
    if "scope_offer" in b:  # build 69 (W2, item 82): the answer to the one-time "use them in every project?" question
        answer = b.get("scope_offer")
        if answer not in ("all", "some", "later"):
            raise ApiError(400, "scope_offer must be all, some or later")
        ids = b.get("ids")
        if answer == "some" and (not isinstance(ids, list) or not ids or len(ids) > 500 or not all(isinstance(i, str) and 0 < len(i) <= 40 for i in ids)):
            raise ApiError(400, "choose at least one lesson")
        res = _wisdom(app).scope_offer_answer(answer, ids if answer == "some" else None)
        _audit(app, "scope_offer", {"answer": answer, "widened": res["widened"], "skipped": res["skipped"]})
        return 200, {"ok": True, **res}
    if "scope" in b and "wrong" not in b and "works" not in b:  # build 69 (item 82): "Only in this project" / "In every project", no text change
        scope = _scope_for(app, b)
        why = _wisdom(app).set_scope(_id(b), scope)
        if why:
            raise ApiError(400, why)
        _audit(app, "scope", {"id": _id(b), "scope": scope[:80]})
        return 200, {"ok": True, "scope": scope}
    extra = {k: str(b[k]) for k in ("tags", "software", "version", "error") if isinstance(b.get(k), str)}  # build 64: left as they are when absent
    why = _wisdom(app).edit(_id(b), str(b.get("wrong") or ""), str(b.get("works") or ""), **extra)
    if why:
        raise ApiError(400, why)
    _audit(app, "edit", {"id": _id(b)})
    return 200, {"ok": True}


def _phone_says_delete(app, lid: str) -> None:
    """Build 66 (item 13): deleting a lesson from another device goes the way approving one does: the setting "Allow approving
    lessons from other devices" (switched on from this computer's own screen), a connected phone and one tap on it. Raises
    otherwise, with the lesson untouched."""
    from ..remote.store import read_wisdom_setting
    args = {"id": lid[:40]}
    if not read_wisdom_setting(app.home):
        _audit(app, "delete", args, verdict="deny", confirmed=False, reason="refused over a remote GUI: deleting lessons from other devices is off")
        from .localonly import home_hint
        raise ApiError(403, ("Deleting a lesson from another device is off. Delete it from this computer's own screen, or turn on "
                             "'Allow approving lessons from other devices' there (it also needs a tap on your phone). " + home_hint(app)).strip())
    from .phone_api import bridge
    ph = bridge(app)
    if not ph.active() or ph.blocked_reason():
        _audit(app, "delete", args, verdict="deny", confirmed=False, reason="no connected phone to confirm")
        raise ApiError(409, PHONE_HINT + " Deleting a lesson from another device needs a tap on your phone.", PHONE_GOTO)
    now = {x["id"]: x for x in _wisdom(app).all()}
    if lid not in now:
        raise ApiError(404, "no such lesson")
    x = now[lid]
    def one(t) -> str:
        return " ".join(clean(str(t or "")).split())  # one line, nothing cut

    what = f"Delete this lesson for good:\n- {one(x.get('wrong'))} -> {one(x.get('works'))} [for: {one(x.get('scope')) or 'every project'}]"
    if len(what) > CARD_MAX:
        raise ApiError(400, "This lesson is too long to show on one phone card. Delete it from this computer instead.")
    key = "delete:" + lid
    with _lock:
        if key in _waiting:
            raise ApiError(409, "A request to delete this lesson is already waiting for your phone.")
        _waiting.add(key)
    try:
        _audit(app, "delete_request", args, confirmed=False, reason="asked the phone")
        ok = app.broker.ask_phone_only(
            "wisdom-approve", "delete_lesson", what,
            "Someone asked from another device (not this computer) to delete this lesson. Approve only if it was you.",
            "wisdom.approve_device", "", APPROVAL_S)
    finally:
        with _lock:
            _waiting.discard(key)
    if not ok:
        _audit(app, "delete", args, verdict="deny", confirmed=False, reason="the phone did not approve (denied, no answer or timed out)")
        raise ApiError(403, "Your phone did not approve it, so the lesson stays.")
    if not read_wisdom_setting(app.home):
        _audit(app, "delete", args, verdict="deny", confirmed=False, reason="the setting changed while waiting")
        raise ApiError(409, "The setting changed while waiting. Try again.")


def post_delete(app, req, b: dict):
    """From this computer's screen: right away. From a device on the home network with the switch on (build 67): right away too.
    From any other device (build 66): only through the phone, like remote approval."""
    how = localaccess.via(app, "wisdom_delete")  # "screen", "home" or "remote"
    if how == "remote":
        _phone_says_delete(app, _id(b))
    if not _wisdom(app).delete(_id(b)):
        raise ApiError(404, "no such lesson")
    _audit(app, "delete", {"id": _id(b), "via": "phone" if how == "remote" else how})
    return 200, {"ok": True}


def post_restore(app, req, b: dict):
    _local_only(app, "wisdom_restore", {"id": str(b.get("id"))[:40]})
    if not _wisdom(app).restore(_id(b)):
        raise ApiError(404, "that lesson is not archived or held back")
    _audit(app, "restore", {"id": _id(b)})
    return 200, {"ok": True}


def _batch(b: dict) -> list[tuple[str, str]]:
    """[(id, content hash), ...] from a request that names the lessons and what it showed of each."""
    raw = b.get("lessons")
    if not isinstance(raw, list) or not raw:
        raise ApiError(400, "Name the lessons to approve, each with its id and hash.")
    if len(raw) > MAX_BATCH:
        raise ApiError(400, f"At most {MAX_BATCH} lessons can be approved at once.")
    out, seen = [], set()
    for it in raw:
        if not isinstance(it, dict) or not isinstance(it.get("id"), str) or not it["id"] or len(it["id"]) > 40 \
                or not isinstance(it.get("hash"), str) or not 8 <= len(it["hash"]) <= 64:
            raise ApiError(400, "Each lesson needs its id and hash.")
        if it["id"] not in seen:
            seen.add(it["id"])
            out.append((it["id"], it["hash"]))
    return out


def _refuse_if_off(app, args: dict) -> None:
    from ..remote.store import read_wisdom_setting
    if not read_wisdom_setting(app.home):
        _audit(app, "approve", args, verdict="deny", confirmed=False, reason="refused over a remote GUI: approving lessons from other devices is off")
        from .localonly import refusal_message
        raise ApiError(403, refusal_message(app, "wisdom_approve"))


def _phone_says_yes(app, items: list[tuple[str, str]]) -> None:
    """Needs the setting (switched on from this computer's own screen), a connected phone and one tap on it. Raises otherwise."""
    from ..remote.store import read_wisdom_setting
    args = {"ids": ",".join(i for i, _h in items)[:900], "count": len(items)}
    _refuse_if_off(app, args)
    from .phone_api import bridge
    ph = bridge(app)
    if not ph.active() or ph.blocked_reason():
        _audit(app, "approve", args, verdict="deny", confirmed=False, reason="no connected phone to approve")
        raise ApiError(409, PHONE_HINT + " Approving a lesson from another device needs a tap on your phone.", PHONE_GOTO)
    # Review M2 and L2: ask only about lessons that exist, still wait for an OK, and have exactly the text the request
    # names, so the card always shows what the hash covers. Then the hash is checked again when signing.
    from ..wisdom import _pending, content_hash
    now = {x["id"]: x for x in _wisdom(app).all()}
    live = [(i, h) for i, h in items if i in now and _pending(now[i]) and content_hash(now[i]) == h]
    if not live:
        _audit(app, "approve", args, verdict="deny", confirmed=False, reason="nothing to ask: changed, gone or not waiting")
        raise ApiError(409, "These lessons changed or are no longer waiting. Reload the Wisdom screen and try again.")
    items[:] = live
    args = {"ids": ",".join(f"{i}:{h}" for i, h in items)[:1800], "count": len(items)}
    with _lock:
        if _waiting:  # one request at a time across all devices (review L2)
            _audit(app, "approve", args, verdict="deny", confirmed=False, reason="another approval is already waiting for the phone")
            raise ApiError(409, "A request to approve lessons is already waiting for your phone.")
        keys = {i for i, _h in items}
        _waiting.update(keys)
    try:
        def flat(t) -> str:
            return " ".join(clean(str(t or "")).split())  # one line per lesson (review L4)
        def when(x) -> str:
            t = x.get("trigger") if isinstance(x.get("trigger"), dict) else {}
            return flat("; ".join(f"{k}: {v if not isinstance(v, list) else ' / '.join(map(str, v))}" for k, v in t.items()))
        lines = [f"- {flat(now[i].get('wrong'))} -> {flat(now[i].get('works'))} [for: {flat(now[i].get('scope')) or 'every project'}"
                 + (f"; when {when(now[i])}" if when(now[i]) else "") + "]" for i, _h in items]  # the whole text and its scope (review M1), never cut
        what = f"Approve {len(items)} lesson{'s' if len(items) != 1 else ''} for the assistant:\n" + "\n".join(lines)
        if len(what) > CARD_MAX:
            _audit(app, "approve", args, verdict="deny", confirmed=False, reason="too long for one phone card")
            raise ApiError(400, "These lessons are too long to show on one phone card. Approve fewer at once.")
        _audit(app, "approve_request", args, confirmed=False, reason="asked the phone")
        ok = app.broker.ask_phone_only(
            "wisdom-approve", "approve_lessons", what,
            "Someone asked from another device (not this computer) to approve these lessons. Once approved, the assistant is shown them as advice. Approve only if it was you and you read them.",
            "wisdom.approve_device", "", APPROVAL_S)
    finally:
        with _lock:
            _waiting.difference_update(keys)
    if not ok:
        _audit(app, "approve", args, verdict="deny", confirmed=False, reason="the phone did not approve (denied, no answer or timed out)")
        raise ApiError(403, "Your phone did not approve it, so the lessons stay waiting.")
    if not read_wisdom_setting(app.home):  # the world may have changed while waiting
        _audit(app, "approve", args, verdict="deny", confirmed=False, reason="the setting changed while waiting")
        raise ApiError(409, "The setting changed while waiting. Try again.")


def _holds_a_command(x: dict) -> bool:
    """True when a lesson names a command or a script file (the tripwire's own test). Such a lesson is approved one at a time, never in
    a bulk or home-network approval (build 67, ruling 6)."""
    from ..wisdom import _COMMANDISH, _SCRIPTFILE
    text = f"{x.get('wrong', '')} {x.get('works', '')} {x.get('problem', '')} {x.get('fix', '')}"
    return bool(_COMMANDISH.search(text) or _SCRIPTFILE.search(text))


def _approve_batch(app, items: list[tuple[str, str]], *, by: str, how: str, bulk: bool) -> dict:
    """Approve [(id, hash)] with the user's OK from this screen (`by` user) or from the home network (`by` home). A lesson whose text no
    longer matches its hash, or that is gone or not waiting, is skipped (the store re-checks under its lock). With `bulk` (a bulk
    request, and always for home) a lesson that holds a command or a script file name is skipped too and listed in `one_at_a_time`."""
    w = _wisdom(app)
    now = {x["id"]: x for x in w.all()} if bulk else {}
    outside = _outside(app) if (bulk or by == "home") else {}  # review M1: never approve what the tripwire flagged
    done, held = [], []
    for i, hs in items:
        if (bulk or by == "home") and i in outside:
            held.append(i)
            continue
        if bulk and i in now and _holds_a_command(now[i]):
            held.append(i)
            continue
        if w.approve(i, hs, by=by):
            done.append(i)
    skipped = [i for i, _h in items if i not in done]
    _audit(app, "approve", {"ids": ",".join(f"{i}:{h}" for i, h in items if i in done)[:1800], "count": len(done),
                            "skipped": ",".join(skipped)[:900], "via": how, "one_at_a_time": len(held)},
           reason="approved from the home network" if by == "home" else "")
    return {"approved": done, "skipped": skipped, "one_at_a_time": held}


def post_approve(app, req, b: dict):
    """The user's OK for a lesson the assistant learned: only after it a lesson is shown to the model. From this computer's
    screen a body of {id} (or {lessons}) approves right away. From another device (build 62) the body must be {lessons: [{id,
    hash}]}, the setting must be on, and the paired phone must confirm; only lessons whose text still matches what was shown
    and that are still waiting are approved."""
    how = localaccess.via(app, "wisdom_approve")  # "screen", "home" or "remote"
    if how == "screen":
        if isinstance(b.get("lessons"), list):
            items = _batch(b)
            return 200, _approve_batch(app, items, by="user", how=how, bulk=b.get("bulk") is True)
        if not _wisdom(app).approve(_id(b)):
            raise ApiError(404, "that lesson is not waiting for an OK")
        _audit(app, "approve", {"id": _id(b), "via": how})
        return 200, {"ok": True}
    if how == "home":
        # Build 67: from a device on the home network (switch on) only the hash-bound body is accepted: the lessons the page showed,
        # each with the hash of its text. The bare {id} body stays this computer's screen only. Same checks as the phone path, minus the tap.
        if not isinstance(b.get("lessons"), list):
            _audit(app, "approve", {"id": str(b.get("id"))[:40], "via": how}, verdict="deny", confirmed=False,
                   reason="a bare id is not accepted from another device; send the lessons with their hashes")
            from .localonly import refusal_message
            raise ApiError(403, refusal_message(app))
        return 200, _approve_batch(app, _batch(b), by="home", how=how, bulk=True)
    _refuse_if_off(app, {"id": str(b.get("id"))[:40]})
    items = _batch(b)
    held: list[str] = []
    if b.get("bulk") is True:
        # Build 67 (ruling 6): a bulk request never covers a lesson that holds a command or a script file name, so it is not even
        # put on the phone card; those are approved one at a time.
        now = {x["id"]: x for x in _wisdom(app).all()}
        outside = _outside(app)
        held = [i for i, _h in items if i in outside or (i in now and _holds_a_command(now[i]))]
        items = [(i, h) for i, h in items if i not in held]
        if not items:
            _audit(app, "approve", {"ids": "", "count": 0, "skipped": ",".join(held)[:900], "via": "remote", "one_at_a_time": len(held)},
                   verdict="deny", confirmed=False, reason="every lesson holds a command or a script file name; approve them one at a time")
            return 200, {"approved": [], "skipped": held, "one_at_a_time": held}
    _phone_says_yes(app, items)
    w = _wisdom(app)
    done = [i for i, hs in items if w.approve(i, hs, by="phone")]  # re-checked under the lock: text unchanged and still waiting
    skipped = [i for i, _h in items if i not in done] + held
    _audit(app, "approve", {"ids": ",".join(f"{i}:{h}" for i, h in items if i in done)[:1800], "count": len(done),
                            "skipped": ",".join(skipped)[:900], "one_at_a_time": len(held)}, reason="approved from the phone")
    return 200, {"approved": done, "skipped": skipped, "one_at_a_time": held}


def post_remote_setting(app, req, b: dict):
    """Build 62: the switch "Allow approving lessons from other devices". On only from this computer's own screen; off from anywhere."""
    from ..remote.store import read_wisdom_setting, write_wisdom_setting
    on = b.get("enabled")
    if not isinstance(on, bool):
        raise ApiError(400, "enabled must be true or false")
    if on:
        _local_only(app, "wisdom_remote_setting", {"enabled": True})
    if on != read_wisdom_setting(app.home):
        write_wisdom_setting(app.home, on)
    _audit(app, "remote_setting", {"enabled": on})
    return 200, {"allow_remote_approve": read_wisdom_setting(app.home)}


def post_enable(app, req, b: dict):
    on = b.get("enabled")
    if not isinstance(on, bool):
        raise ApiError(400, "enabled must be true or false")
    if on:  # switching it on gives the model more to read; switching it off is allowed from anywhere
        _local_only(app, "wisdom_enable", {})
    _wisdom(app).set_enabled(on)
    _audit(app, "enable", {"enabled": on})
    return 200, {"enabled": on}


def post_builtin(app, req, b: dict):
    on = b.get("enabled")
    if not isinstance(on, bool):
        raise ApiError(400, "enabled must be true or false")
    if on:
        _local_only(app, "wisdom_builtin_on", {"id": str(b.get("id"))[:40]})
    if not _wisdom(app).set_builtin(_id(b), on):
        raise ApiError(404, "no such built-in lesson")
    _audit(app, "builtin", {"id": _id(b), "enabled": on})
    return 200, {"ok": True}


# ---- build 64 (Wisdom 2): typed lessons, corrections, thumbs, pins, settings, changes and packs -----------------------------------
# Anything that makes a lesson the model will read, and every setting, is for this computer's own screen. From another device a
# typed lesson is saved WAITING (the build 62 phone tap can approve it); thumbs are accepted (they only move a score) but count
# once per run.
_RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_ARROW = re.compile(r"\s*(?:->|=>|→)\s*")
MAX_TYPED = 700  # a typed field is cut well before the lesson rules (300 together) say no, so the reason shown is theirs
MAX_PACK_IDS = 500


def _is_local(app) -> bool:
    from .remote_api import _is_remote_request
    return not _is_remote_request(app)


def split_lesson(text: str) -> tuple[str, str]:
    """(problem, fix) from "problem -> fix". One line with no arrow is the fix, and the problem is then empty (Wisdom uses the
    same words for both)."""
    parts = _ARROW.split(str(text or "").strip(), maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    return "", " ".join(parts).strip()


def _text(b: dict, key: str, *, required: bool = False) -> str:
    v = b.get(key, "")
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ApiError(400, f"{key} must be text")
    if len(v) > MAX_TYPED:
        raise ApiError(400, f"{key} is too long")
    if required and not v.strip():
        raise ApiError(400, f"{key} is required")
    return v


def _scope_for(app, b: dict) -> str:
    sc = b.get("scope", "global")
    if sc in (None, "", "global"):
        return "global"
    if sc == "project":
        key = _project_key(app)
        if not key:
            raise ApiError(400, "There is no open project to save this lesson for.")
        return f"project:{key}"
    raise ApiError(400, "scope must be 'global' or 'project'")


def _saved(app, why: str, x, *, local: bool, how: str) -> dict:
    if why or x is None:
        raise ApiError(400, why or "The lesson could not be saved.")
    from ..wisdom import is_verified
    verified = is_verified(x)
    _audit(app, how, {"id": x["id"], "scope": str(x.get("scope", ""))[:80]}, reason="typed on this computer's screen" if local else "from another device: saved waiting")
    msg = "Saved. The assistant can use it from now on." if verified else "Saved, but it is waiting for your OK: approve it on this computer's Wisdom screen, or with your phone if that is set up."
    return {"ok": True, "id": x["id"], "verified": verified, "pending": not verified, "message": msg}


def post_add(app, req, b: dict):
    """/wisdom <text> (the chat box and the terminal view). Body: {text} (with "problem -> fix") or {problem, fix}, and optionally
    {tags, software, version, scope: "global" | "project"}."""
    local = _is_local(app)
    if isinstance(b.get("text"), str):
        problem, fix = split_lesson(_text(b, "text"))
    else:
        problem, fix = _text(b, "problem").strip(), _text(b, "fix").strip()
    if not fix:
        raise ApiError(400, "Write the lesson after /wisdom: what works, or \"what went wrong -> what works\".")
    why, x = _wisdom(app).add_user(problem, fix, scope=_scope_for(app, b), tags=_text(b, "tags"), software=_text(b, "software"),
                                   version=_text(b, "version"), source="user", pending=not local)
    return 200, _saved(app, why, x, local=local, how="add")


def _run_id(b: dict, *, required: bool) -> str:
    rid = b.get("run_id")
    if rid in (None, ""):
        if required:
            raise ApiError(400, "run_id must be the id of the answer")
        return ""
    if not isinstance(rid, str) or not _RUN_ID.fullmatch(rid):
        raise ApiError(400, "run_id is not a valid run id")
    return rid


def post_correction(app, req, b: dict):
    """Save correction (a button on an answer or a failed step): what was wrong and what is right, optionally software, version and
    tags. Saved verified from this computer's screen, waiting from another device. With a run_id the lessons that run was shown get a
    thumbs down (once per run)."""
    local = _is_local(app)
    wrong, right = _text(b, "wrong", required=True).strip(), _text(b, "right", required=True).strip()
    rid = _run_id(b, required=False)
    w = _wisdom(app)
    why, x = w.add_user(wrong, right, scope=_scope_for(app, b), tags=_text(b, "tags"), software=_text(b, "software"), version=_text(b, "version"),
                        source="correction", pending=not local)
    out = _saved(app, why, x, local=local, how="correction")
    if rid:
        out["thumbs"] = w.vote(rid, False)
        outcomes.feedback(app.home, rid, "correction")
    return 200, out


def post_feedback(app, req, b: dict):
    """Thumbs up or down on an answer: every lesson shown in that run gets the thumb; one vote per run id. Allowed from any device."""
    up = b.get("up")
    if not isinstance(up, bool):
        raise ApiError(400, "up must be true or false")
    rid = _run_id(b, required=True)
    res = _wisdom(app).vote(rid, up)
    outcomes.feedback(app.home, rid, "up" if up else "down")
    _audit(app, "feedback", {"run": rid[:40], "up": up, "counted": res["counted"], "touched": res["touched"]})
    return 200, {"ok": True, **res}


def post_pin(app, req, b: dict):
    _local_only(app, "wisdom_pin", {"id": str(b.get("id"))[:40]})
    on = b.get("on")
    if not isinstance(on, bool):
        raise ApiError(400, "on must be true or false")
    why = _wisdom(app).pin(_id(b), on)
    if why:
        raise ApiError(400, why)
    _audit(app, "pin", {"id": _id(b), "on": on})
    return 200, {"ok": True}


def get_settings(app, req):
    w = _wisdom(app)
    return 200, {**_numbers(w), "local": _is_local(app), "home_trust": localaccess.on_home(app)}


def post_settings(app, req, b: dict):
    keys = [k for k in ("auto_approve", "size_cap") if k in b]
    args = {k: str(b.get(k))[:20] for k in keys}
    w = _wisdom(app)
    if keys and _only_tightens(w, b, keys):
        # Build 67: a change that cannot make Trigami approve more by itself may come from the home network (switch on)
        how = localaccess.require_local(app, "wisdom_settings_tighten", args, audit=_mcp_audit)
    else:
        # anything looser, and an empty request: since build 73 the same check (this screen, or a trusted home device)
        how = localaccess.require_local(app, localaccess.strict("mcp", "wisdom_settings"), args, audit=_mcp_audit)
    if not keys:
        raise ApiError(400, "Send auto_approve or size_cap.")
    try:
        for k in keys:
            w.set_setting(k, b[k])
    except ValueError as exc:
        raise ApiError(400, str(exc)) from None
    _audit(app, "settings", {**{k: str(b[k])[:20] for k in keys}, "via": how})
    return 200, {**_numbers(w), "local": how == "screen"}


def _only_tightens(w, b: dict, keys: list[str]) -> bool:
    """True when every value in this request leaves the setting no looser than it is now: any size_cap, and an auto_approve value the
    tripwire does not call looser (ruling 5). Anything it cannot judge is not a tightening."""
    from .. import tripwire
    try:
        for k in keys:
            if k == "auto_approve":
                if not isinstance(b[k], str) or tripwire.looser("auto_approve", b[k], w.settings()["auto_approve"]):
                    return False
        return True
    except Exception:
        return False


def get_changes(app, req):
    """The newest automatic changes (auto-approvals, tidy-ups, archives) with the text they touched, each with its Undo id."""
    try:
        limit = max(1, min(int(req.query.get("limit", 50)), 200))
    except (TypeError, ValueError):
        limit = 50
    w = _wisdom(app)
    now = {x["id"]: x for x in w.all()}
    out = []
    for c in w.changes(limit):
        row = now.get(c["lesson_id"]) or (c.get("before") if isinstance(c.get("before"), dict) else {}) or {}
        out.append({"id": c["id"], "at": c["at"], "kind": clean(str(c["kind"]))[:30], "lesson_id": clean(str(c["lesson_id"]))[:40], "undone": c["undone"],
                    "why": clean(str(c.get("why", "")))[:300], "wrong": clean(str(row.get("wrong") or row.get("problem") or ""))[:300],
                    "works": clean(str(row.get("works") or row.get("fix") or ""))[:300]})
    return 200, {"changes": out}


def post_undo(app, req, b: dict):
    _local_only(app, "wisdom_undo", {"id": str(b.get("id"))[:20]})
    cid = b.get("id")
    if isinstance(cid, bool) or not isinstance(cid, int) or cid < 1:
        raise ApiError(400, "id must be the number of a change")
    if not _wisdom(app).undo(cid):
        raise ApiError(404, "that change cannot be undone (it was already undone, or it is gone)")
    _audit(app, "undo", {"id": cid})
    return 200, {"ok": True}


def post_export_pack(app, req, b: dict):
    """A pack of the chosen verified lessons: text only (no ids, scope, counters, approvals or Memory)."""
    ids = b.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > MAX_PACK_IDS or not all(isinstance(i, str) and 0 < len(i) <= 40 for i in ids):
        raise ApiError(400, f"Choose 1 to {MAX_PACK_IDS} lessons.")
    pack = _wisdom(app).export_pack(ids)
    _audit(app, "export_pack", {"asked": len(ids), "lessons": len(pack["lessons"])})
    return 200, {"pack": pack, "count": len(pack["lessons"])}


def post_import_pack(app, req, b: dict):
    """Import a pack file's text (this computer's screen only). Every lesson arrives waiting for your OK; the answer says how many
    arrived and how many were refused."""
    _local_only(app, "wisdom_import_pack", {})
    from ..wisdom import PACK_MAX_BYTES
    pack = b.get("pack")
    if isinstance(pack, str) and len(pack.encode("utf-8", "replace")) > PACK_MAX_BYTES:
        raise ApiError(400, "The pack is over 1 MB.")
    if not isinstance(pack, (dict, str)):
        raise ApiError(400, "pack must be the pack file's contents")
    res = _wisdom(app).import_pack(pack)
    if not res["ok"]:
        raise ApiError(400, res["reason"] or "That is not a Wisdom pack.")
    _audit(app, "import_pack", {"added": res["added"], "skipped": res["skipped"]})
    return 200, {"ok": True, "added": res["added"], "skipped": res["skipped"], "problems": [clean(str(p))[:200] for p in res["problems"]]}


def purge(app, kind: str, what) -> None:
    """Lessons for a machine or a project go when it is deleted. Never raises: a problem here must not block the delete."""
    try:
        if kind == "machine":
            _wisdom(app).purge_scope(f"machine:{what}")
        elif kind == "project" and isinstance(what, dict) and what.get("path"):
            from ..config import project_key
            _wisdom(app).purge_scope(f"project:{project_key(what['path'])}")
    except Exception:
        pass
