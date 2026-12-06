"""GUI routes for skills (build 65, 1.12.0): list, open, edit, approve, retire, delete, pin, import, export, restore and undo.

A skill's text is advice; a skill's scripts are code that Trigami never runs. Every write here is for this computer's own screen
(the same test the Wisdom edit routes use). Two things are allowed from another device: saving a typed skill (it is saved WAITING),
and approving a TEXT-ONLY skill that was not imported, with the build 62 phone tap. A skill with scripts or commands, and any
imported skill, can only be approved at the computer Trigami runs on; the store refuses it as well, and nothing here works around
that. Files are returned as plain text for the page to show with textContent: never rendered."""

from __future__ import annotations

import base64
import binascii
import os
import re
import threading
import uuid
from pathlib import Path

from ..cli import clean
from . import localaccess
from .localonly import PHONE_GOTO, PHONE_HINT
from .mcp_api import _audit as _mcp_audit
from .mcp_api import _local_only
from .store import ApiError

MAX_UPLOAD = 4 * 1024 * 1024  # bytes of a zip, after decoding
MAX_UPLOAD_BODY = 6 * 1024 * 1024  # the request body that carries it (base64 plus the JSON around it); server.py allows this for the import route only
MAX_FILE_VIEW = 24_000
MAX_NAME = 64
MAX_TYPED = 24_000
APPROVAL_S = 120.0
CARD_MAX = 3500
REFUSE_REMOTE = "Approve this at the computer Trigami runs on."
_lock = threading.Lock()
_waiting: set[str] = set()
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}")


def _store(app):
    from ..skills import SkillStore
    return SkillStore(app.home)


def _audit(app, what: str, args: dict, *, verdict: str = "allow", confirmed: bool = True, reason: str = "") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"skill_{what}", args, verdict=verdict, auto_allowed=False, confirmed=confirmed, reason=reason)
    except Exception:
        pass


def _is_local(app) -> bool:
    from .remote_api import _is_remote_request
    return not _is_remote_request(app)


def _name_arg(b: dict) -> str:
    n = b.get("name")
    if not isinstance(n, str) or not _NAME.fullmatch(n.strip()):
        raise ApiError(400, "name must be the skill's name")
    return n.strip().lower()


def _flag(b: dict, key: str) -> bool:
    v = b.get(key)
    if not isinstance(v, bool):
        raise ApiError(400, f"{key} must be true or false")
    return v


def _line(x, n: int) -> str:
    return " ".join(clean(str(x or "")).split())[:n]


def _view(x: dict) -> dict:
    """What the list shows. The signature, the model and engine names and file paths on disk never leave the server."""
    reasons = [_line(r, 160) for r in (x.get("code_reasons") or [])][:12]
    code = bool(x.get("has_code"))
    scripts = x.get("has_scripts")
    cmds = x.get("has_commands")
    if scripts is None and cmds is None:  # worker A's keys are optional: with only has_code, say "scripts"
        scripts, cmds = code, False
    findings = [_line(f.get("text") or f.get("why") or "" if isinstance(f, dict) else f, 200) for f in (x.get("findings") or [])][:12]
    return {"name": _line(x.get("name"), MAX_NAME), "description": _line(x.get("description"), 200), "tags": _line(x.get("tags"), 120),
            "version": _line(x.get("version"), 30), "status": _line(x.get("status"), 20), "source": _line(x.get("source"), 20),
            "trust": _line(x.get("trust"), 20), "scope": _line(x.get("scope"), 80), "has_code": code, "has_scripts": bool(scripts),
            "has_commands": bool(cmds), "code_reasons": reasons, "findings": findings, "pinned": bool(x.get("pinned")),
            "verified": bool(x.get("verified")), "approved_how": _line(x.get("approved_how"), 12), "tainted_origin": bool(x.get("tainted_origin")),
            "pack_id": _line(x.get("pack_id"), 60), "untrusted": bool(x.get("untrusted")),
            "builtin": x.get("builtin") is True, "shadows_builtin": bool(x.get("shadows_builtin")),  # build 72: ships with the program, read only
            "shown": int(x.get("shown") or 0), "viewed": int(x.get("viewed") or 0), "helped": int(x.get("helped") or 0),
            "unhelped": int(x.get("unhelped") or 0), "score": round(float(x.get("score") or 0), 2),
            "created": x.get("created", 0), "updated": x.get("updated", 0), "last_used": x.get("last_used", 0)}


def get_skills(app, req):
    st = _store(app)
    include = str(req.query.get("archived", "")) in ("1", "true")
    try:
        rows = st.list(include_archived=True if include else False)
    except Exception:
        raise ApiError(500, "The skills could not be read.") from None
    from ..remote.store import read_wisdom_setting
    from .remote_api import _is_remote_request
    q = str(req.query.get("q", ""))[:80].strip().lower()
    out = [_view(x) for x in rows]
    try:  # build 72: the program's own skills, apart from the user's list (never in `skills`, never in the counts of the user's)
        built = [_view(x) for x in st.builtin_list()]
        from .. import builtin_skills
        shadowed = {r["name"] for r in builtin_skills.rows()} & {x["name"] for x in out}
        for x in out:
            x["shadows_builtin"] = x["name"] in shadowed
    except Exception:
        built = []
    auto = st.auto_loaded_counts()  # build 69: times the steps were loaded into a task without being asked for
    for x in out:
        x["auto_loaded"] = int(auto.get(x["name"], 0))
    try:
        from .. import tripwire
        flagged = tripwire.held(app.home, "skill")
        for x in out:
            x["outside"] = x["name"] in flagged  # changed or added outside Trigami: never part of Approve all
    except Exception:
        for x in out:
            x["outside"] = True
    if q:
        out = [x for x in out if q in x["name"] or q in x["description"].lower() or q in x["tags"].lower()]
        built = [x for x in built if q in x["name"] or q in x["description"].lower() or q in x["tags"].lower()]
    counts = {"verified": 0, "pending": 0, "retired": 0, "archived": 0}
    for x in out:
        counts[x["status"]] = counts.get(x["status"], 0) + 1
    counts["builtin"] = len(built)  # build 72: counted apart, never as the user's
    try:
        from .. import builtin_skills
        modified = builtin_skills.tampered()  # a shipped skill whose files changed is not shown; the screen says so
    except Exception:
        modified = []
    try:
        from ..config import project_key
        pk = project_key(app.workspace) if app.workspace else ""
    except Exception:
        pk = ""
    # Build 67: "remote" is false when this request may approve a text-only skill without the phone (this computer's screen, or the home
    # network with the switch on); "physically_remote", "home_trust" and "can_bulk_skills" let the page tell which, and whether "Approve
    # all" is offered (only where the phone tap is not needed: the phone card is one skill at a time).
    can_here = localaccess.shows_local(app, "skill_approve")
    return 200, {"skills": out, "builtin": built, "counts": counts, "remote": not can_here, "allow_remote_approve": read_wisdom_setting(app.home),
                 "physically_remote": _is_remote_request(app), "home_trust": localaccess.on_home(app), "can_bulk_skills": can_here,
                 "project_key": pk, "size_bytes": st.size_bytes(), "builtin_modified": modified}


def _live_hash(st, x: dict) -> str:
    from ..skills import folder_hash
    base = st.archive_root if x.get("status") == "archived" else st.root
    p = st._path(x) if x.get("builtin") is True else base / x["name"]
    try:
        return folder_hash(p) if p.is_dir() else ""
    except Exception:
        return ""


def get_skill(app, req, name):
    st = _store(app)
    x = st.get(str(name).lower())
    if not x:
        raise ApiError(404, "no such skill")
    out = _view(x)
    out["hash"] = _live_hash(st, x)
    out["files"] = [{"path": _line(f.get("path"), 200), "size": int(f.get("size") or 0), "is_code": bool(f.get("is_code"))} for f in (x.get("files") or [])][:80]
    body = ""
    try:
        from ..skills import front_info
        text = st.read_file(x["name"], "SKILL.md", MAX_FILE_VIEW)
        body = front_info(text)["body"]
    except Exception:
        body = ""
    out["body"] = body[:MAX_FILE_VIEW]  # the text after the front matter: what Edit changes
    out["note"] = ("Contains scripts or commands: approve only after reading them. Trigami never runs a skill's scripts by itself."
                   if out["has_code"] else "")
    return 200, out


def get_file(app, req, name):
    path = req.query.get("path", "SKILL.md")
    if not isinstance(path, str) or not path or len(path) > 300:
        raise ApiError(400, "path must be a file of the skill")
    st = _store(app)
    try:
        text = st.read_file(str(name).lower(), path, MAX_FILE_VIEW)
    except ValueError as exc:
        raise ApiError(404, str(exc)) from None
    return 200, {"name": str(name).lower(), "path": path, "text": text, "binary": text.startswith("binary file,")}


def get_export(app, req, name):
    from .api import Raw
    try:
        data = _store(app).export_zip(str(name).lower())
    except ValueError:
        raise ApiError(404, "no such skill") from None
    safe = re.sub(r"[^a-z0-9-]", "", str(name).lower()) or "skill"
    _audit(app, "export", {"name": safe})
    return Raw(200, data, "application/zip", {"Content-Disposition": f'attachment; filename="{safe}.zip"'})


# ---- writes ---------------------------------------------------------------------------------------------------------------
def parse_command(text: str) -> tuple[str, str, str]:
    """`name: description` then more lines -> (name, description, body). Raises ApiError with a plain message."""
    lines = str(text or "").strip().splitlines()
    first = lines[0] if lines else ""
    if ":" not in first:
        raise ApiError(400, "Write it as: /skill name: one-line description, then the steps on the lines after it.")
    name, desc = first.split(":", 1)
    body = "\n".join(lines[1:]).strip()
    if not body:
        raise ApiError(400, "Put the steps on the lines after the first line (use Shift+Enter in the chat box).")
    return name.strip().lower(), desc.strip(), body


def post_add(app, req, b: dict):
    """A skill you typed. From this computer's screen it is verified at once when it is text only (scripts or commands still need
    the Approve click); from another device it is saved waiting. Body: {text} (the /skill form) or {name, description, body, tags?, scope?}."""
    local = _is_local(app)
    if isinstance(b.get("text"), str):
        if len(b["text"]) > MAX_TYPED:
            raise ApiError(400, "That is too long.")
        name, desc, body = parse_command(b["text"])
        tags = ""
    else:
        for k in ("name", "description", "body"):
            if not isinstance(b.get(k), str):
                raise ApiError(400, f"{k} must be text")
        name, desc, body, tags = b["name"].strip().lower(), b["description"].strip(), b["body"], str(b.get("tags") or "")
        if len(body) > MAX_TYPED or len(desc) > 400 or len(tags) > 300:
            raise ApiError(400, "That is too long.")
    if not _NAME.fullmatch(name):
        raise ApiError(400, "A skill name is 2 to 64 lowercase letters, digits or hyphens.")
    from .wisdom_api import _scope_for
    st = _store(app)
    ok, why = st.add_user(name, desc, body, tags, scope=_scope_for(app, b), local=local)
    if not ok:
        raise ApiError(400, why or "The skill could not be saved.")
    x = st.get(name) or {}
    verified = bool(x.get("verified"))
    _audit(app, "add", {"name": name}, reason="typed on this computer's screen" if local else "from another device: saved waiting")
    msg = ("Saved. The assistant can offer it from now on." if verified
           else why or "Saved, but it is waiting for your OK: approve it on this computer's Wisdom screen (Skills).")
    return 200, {"ok": True, "name": name, "verified": verified, "pending": not verified, "message": msg}


def post_edit(app, req, b: dict):
    name = _name_arg(b)
    _local_only(app, "skill_edit", {"name": name})
    kw = {}
    for k in ("body", "description", "tags"):
        if k in b and b[k] is not None:
            if not isinstance(b[k], str) or len(b[k]) > MAX_TYPED:
                raise ApiError(400, f"{k} must be text")
            kw[k] = b[k]
    if not kw:
        raise ApiError(400, "Send body, description or tags.")
    ok, why = _store(app).edit(name, local=True, **kw)
    if not ok:
        raise ApiError(400, why or "The skill could not be changed.")
    _audit(app, "edit", {"name": name})
    x = _store(app).get(name) or {}
    return 200, {"ok": True, "verified": bool(x.get("verified")), "pending": x.get("status") == "pending"}


def post_retire(app, req, b: dict):
    name = _name_arg(b)
    _local_only(app, "skill_retire", {"name": name})
    ok, why = _store(app).retire(name)
    if not ok:
        raise ApiError(404 if why == "no such skill" else 400, why)
    _audit(app, "retire", {"name": name})
    return 200, {"ok": True}


def post_delete(app, req, b: dict):
    name = _name_arg(b)
    _local_only(app, "skill_delete", {"name": name})
    if b.get("confirm") is not True:
        raise ApiError(400, "Delete needs confirm: true. It removes the skill and its files for good.")
    ok, why = _store(app).delete(name)
    if not ok:
        raise ApiError(404 if why == "no such skill" else 400, why)
    _audit(app, "delete", {"name": name})
    return 200, {"ok": True}


def post_pin(app, req, b: dict):
    name = _name_arg(b)
    _local_only(app, "skill_pin", {"name": name})
    on = _flag(b, "on")
    ok, why = _store(app).pin(name, on)
    if not ok:
        raise ApiError(404, why)
    _audit(app, "pin", {"name": name, "on": on})
    return 200, {"ok": True}


def post_restore(app, req, b: dict):
    name = _name_arg(b)
    _local_only(app, "skill_restore", {"name": name})
    ok, why = _store(app).restore(name)
    if not ok:
        raise ApiError(400, why)
    _audit(app, "restore", {"name": name})
    return 200, {"ok": True, "message": why}


def post_undo(app, req, b: dict):
    _local_only(app, "skill_undo", {"id": str(b.get("id"))[:20]})
    cid = b.get("id")
    if isinstance(cid, bool) or not isinstance(cid, int) or cid < 1:
        raise ApiError(400, "id must be the number of a change")
    ok, why = _store(app).undo(cid)
    if not ok:
        raise ApiError(404, why or "that change cannot be undone")
    _audit(app, "undo", {"id": cid})
    return 200, {"ok": True}


def get_changes(app, req):
    try:
        limit = max(1, min(int(req.query.get("limit", 50)), 200))
    except (TypeError, ValueError):
        limit = 50
    out = [{"id": c["id"], "at": c["at"], "kind": _line(c["kind"], 30), "name": _line(c["name"], MAX_NAME), "before": _line(c.get("before"), 40),
            "after": _line(c.get("after"), 60), "why": _line(c.get("why"), 300), "undone": bool(c["undone"])}
           for c in _store(app).changes(limit)]
    return 200, {"changes": out}


def post_import(app, req, b: dict):
    """A skill from a zip (body {zip_b64}, at most 4 MB) or from a folder or zip path typed at this computer ({path}). It arrives
    waiting, marked imported, and an imported skill is only ever approved at this computer's own screen."""
    _local_only(app, "skill_import", {})
    st = _store(app)
    tmp = None
    try:
        if isinstance(b.get("zip_b64"), str):
            raw = b["zip_b64"]
            if len(raw) > MAX_UPLOAD * 4 // 3 + 16:
                raise ApiError(400, "That zip is over 4 MB.")
            try:
                data = base64.b64decode(raw, validate=True)
            except (binascii.Error, ValueError):
                raise ApiError(400, "The upload was not a valid file.") from None
            if not data or len(data) > MAX_UPLOAD:
                raise ApiError(400, "That zip is over 4 MB." if data else "The file is empty.")
            st.incoming.mkdir(parents=True, exist_ok=True)
            tmp = st.incoming / f"upload-{uuid.uuid4().hex}.zip"
            tmp.write_bytes(data)
            src = tmp
        elif isinstance(b.get("path"), str):
            p = b["path"].strip().strip('"')
            if not p or len(p) > 500 or "\x00" in p:
                raise ApiError(400, "Type the folder or zip path on this computer.")
            if re.match(r"(?i)^[a-z][a-z0-9+.-]*://", p):
                raise ApiError(400, "Skills are imported from this computer only, never from a web address.")
            src = Path(p)
        else:
            raise ApiError(400, "Send a zip file or a folder path on this computer.")
        ok, why, name = st.import_path(src)
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
    if not ok:
        raise ApiError(400, why or "That could not be imported.")
    _audit(app, "import", {"name": name}, reason="imported: waits for approval at this computer")
    return 200, {"ok": True, "name": name, "message": f"Imported {name}. It is waiting for your OK; read its files, then approve it here."}


# ---- approval ---------------------------------------------------------------------------------------------------------------
def _refuse_remote(app, name: str, why: str) -> None:
    _audit(app, "approve", {"name": name}, verdict="deny", confirmed=False, reason=why)
    raise ApiError(403, REFUSE_REMOTE)


def _phone_says_yes(app, x: dict, h: str) -> None:
    from ..remote.store import read_wisdom_setting
    name = x["name"]
    if not read_wisdom_setting(app.home):
        _audit(app, "approve", {"name": name}, verdict="deny", confirmed=False, reason="approving from other devices is off")
        from .localonly import refusal_message
        raise ApiError(403, refusal_message(app, "skill_approve"))
    from .phone_api import bridge
    ph = bridge(app)
    if not ph.active() or ph.blocked_reason():
        _audit(app, "approve", {"name": name}, verdict="deny", confirmed=False, reason="no connected phone to approve")
        raise ApiError(409, PHONE_HINT + " Approving a skill from another device needs a tap on your phone.", PHONE_GOTO)
    st = _store(app)
    try:
        text = st.read_file(name, "SKILL.md", CARD_MAX + 1)
    except ValueError:
        raise ApiError(404, "no such skill") from None
    what = f"Approve skill {name} for the assistant:\n{_line(x.get('description'), 200)}\n\n{clean(text)}"
    if len(what) > CARD_MAX or len(x.get("files") or []) > 1:
        _audit(app, "approve", {"name": name}, verdict="deny", confirmed=False, reason="more than one phone card can show")
        raise ApiError(403, REFUSE_REMOTE)  # the card must show everything the approval covers
    with _lock:
        if _waiting:
            raise ApiError(409, "A request to approve a skill is already waiting for your phone.")
        _waiting.add(name)
    try:
        _audit(app, "approve_request", {"name": name}, confirmed=False, reason="asked the phone")
        ok = app.broker.ask_phone_only(
            "skill-approve", "approve_skill", what,
            "Someone asked from another device (not this computer) to approve this skill. Once approved, the assistant can be offered it as advice. It has no scripts. Approve only if it was you and you read it.",
            "wisdom.approve_device", "", APPROVAL_S)
    finally:
        with _lock:
            _waiting.discard(name)
    if not ok:
        _audit(app, "approve", {"name": name}, verdict="deny", confirmed=False, reason="the phone did not approve")
        raise ApiError(403, "Your phone did not approve it, so the skill stays waiting.")
    if not read_wisdom_setting(app.home):
        raise ApiError(409, "The setting changed while waiting. Try again.")


def _refuse_if_outside(app, name: str, how: str) -> None:
    """Review M1: a skill changed or added outside Trigami (the tripwire's held list) is never approved by Approve all or from the home
    network; it is approved one at a time from this computer's screen."""
    from .. import tripwire
    try:
        flagged = name in tripwire.held(app.home, "skill")  # HOLD_ALL counts for every name
    except Exception:
        flagged = True
    if flagged:
        _audit(app, "approve", {"name": name, "via": how}, verdict="deny", confirmed=False, reason="changed outside Trigami: approve it at the computer")
        raise ApiError(403, "This skill was changed outside Trigami. Open it on this computer and approve it by itself.")


def _check_bulk(app, st, name: str, h, how: str) -> None:
    """The server's rule for "Approve all" (build 67, ruling 6), whoever asks. Raises 403 (or 404/400) before anything is approved."""
    from ..skills import has_code
    if how == "remote":
        _refuse_remote(app, name, "approve all is not offered over the phone path")
    x = st.get(name)
    if not x:
        raise ApiError(404, "no such skill")
    _refuse_if_outside(app, name, how)
    if not isinstance(h, str):
        _audit(app, "approve", {"name": name, "via": how}, verdict="deny", confirmed=False, reason="approve all needs the hash the page showed")
        raise ApiError(400, "Send the hash the page showed.")
    try:
        folder = st.root / x["name"]
        on_disk = bool(has_code(folder)[0]) if folder.is_dir() else True  # decided from the files, never from the database column
    except Exception:
        on_disk = True
    if (on_disk or x.get("has_code") or x.get("code_reasons") or x.get("source") == "imported" or x.get("trust") == "imported"
            or x.get("tainted_origin")):
        _audit(app, "approve", {"name": name, "via": how}, verdict="deny", confirmed=False,
               reason="approve all skips a skill with code, an imported one or one drafted from untrusted content")
        raise ApiError(403, "This skill is not included in Approve all. Open it and approve it by itself.")


def post_approve(app, req, b: dict):
    """From this computer's screen: approves at once (a skill with scripts needs this click, after you have read them). From another
    device: only a text-only skill that you did not import, with the setting on and a tap on your paired phone. Build 67: from a device
    on the home network (switch on) the same text-only skill is approved without the tap, with the hash the page showed. `bulk: true`
    (the page's "Approve all") is the server's own rule: never for a skill with code on disk, code reasons, an imported skill, one
    drafted in a run that read untrusted content, or a request without the hash; and never over the phone path."""
    name = _name_arg(b)
    h = b.get("hash")
    if h is not None and (not isinstance(h, str) or not 8 <= len(h) <= 64):
        raise ApiError(400, "hash must be the hash the page showed")
    bulk = b.get("bulk")
    if bulk is not None and not isinstance(bulk, bool):
        raise ApiError(400, "bulk must be true or false")
    st = _store(app)
    how = localaccess.via(app, "skill_approve")  # "screen", "home" or "remote"
    if bulk:
        _check_bulk(app, st, name, h, how)
    if how == "screen":
        ok, why = st.approve(name, how="local", expect_hash=h)
        if not ok:
            raise ApiError(404 if why == "no such skill" else 409, why)
        _audit(app, "approve", {"name": name, "via": how}, reason="approved at this computer")
        return 200, {"ok": True}
    x = st.get(name)
    if not x:
        raise ApiError(404, "no such skill")
    if x.get("has_code") or x.get("code_reasons") or x.get("source") == "imported" or x.get("trust") == "imported":
        _refuse_remote(app, name, "code or imported: approve at the computer only")
    if x.get("status") != "pending":
        raise ApiError(409, "That skill is not waiting for an OK.")
    if not isinstance(h, str):
        raise ApiError(400, "Send the hash the page showed.")
    live = _live_hash(st, x)
    if live != h:
        raise ApiError(409, "The skill changed since you looked at it; reload and read it again.")
    if how == "home":
        _refuse_if_outside(app, name, how)
        ok, why = st.approve(name, how="home", expect_hash=h)  # the store re-checks code, hash and source
        if not ok:
            _audit(app, "approve", {"name": name, "via": how}, verdict="deny", confirmed=False, reason=why[:200])
            raise ApiError(403 if "computer" in why else 409, why)
        _audit(app, "approve", {"name": name, "via": how}, reason="approved from the home network")
        return 200, {"ok": True}
    _phone_says_yes(app, x, h)
    ok, why = st.approve(name, how="phone", expect_hash=h)  # the store re-checks code, hash and source
    if not ok:
        _audit(app, "approve", {"name": name}, verdict="deny", confirmed=False, reason=why[:200])
        raise ApiError(403 if "computer" in why else 409, why)
    _audit(app, "approve", {"name": name}, reason="approved from the phone")
    return 200, {"ok": True}


# ---- build 66 (1.12.1): the skill draft pass --------------------------------------------------------------------------------------
_OFFER = re.compile(r"[A-Za-z0-9_-]{8,80}")
_RUN_ID = re.compile(r"[0-9a-f]{12}")
_CHAT_ID = re.compile(r"[0-9a-f]{12}")


def _offer_arg(b: dict) -> str:
    o = b.get("offer")
    if not isinstance(o, str) or not _OFFER.fullmatch(o):
        raise ApiError(400, "offer must be the offer's id")
    return o


def _offer_view(d: dict) -> dict:
    return {"offer": _line(d.get("offer"), 80), "chat": _line(d.get("chat"), 20), "run": _line(d.get("run"), 20),
            "state": _line(d.get("state"), 20), "name": _line(d.get("name"), MAX_NAME), "reason": _line(d.get("reason"), 300)}


def _private_now(app) -> bool:
    s = app.settings_for()
    return s is None or bool(getattr(s, "private_mode", False))


def get_offers(app, req):
    """The draft pass's offers for one chat: what is in the queue now plus what the chat record kept (so a reload shows it)."""
    from .. import skills_draft
    chat = str(req.query.get("chat", "")).strip()
    if not _CHAT_ID.fullmatch(chat):
        raise ApiError(400, "chat must be a chat id")
    out: dict[str, dict] = {}
    rec = getattr(app.chats, "record", None)
    if not rec or rec.get("id") != chat:
        try:
            rec = app.chats.store.load(chat)
        except Exception:
            rec = None
    live = {j.run_id: j for j in skills_draft.for_chat(chat, app.home)}
    for rid, d in ((rec or {}).get("skill_drafts") or {}).items():
        state = str(d.get("state") or "")
        if rid not in live and state in skills_draft.ACTIVE:
            state = "expired"  # the queue is in memory only: after a restart a waiting offer is gone
        out[rid] = {"offer": d.get("offer"), "chat": chat, "run": rid, "state": state, "name": d.get("name"), "reason": d.get("reason")}
    for rid, j in live.items():
        out[rid] = skills_draft.view(j)
    return 200, {"offers": [_offer_view(d) for d in out.values()]}


def post_draft(app, req, b: dict):
    """Start the pass for one offer, on a daemon thread. Any paired device may click: it only makes a PENDING draft."""
    from .. import skills_draft
    job = skills_draft.get(_offer_arg(b), app.home)
    if job is None or job.state == "expired":
        raise ApiError(404, "that offer is gone")
    if job.state == "drafting":
        return 200, {"state": "drafting"}
    if job.state in ("drafted", "no_skill", "refused", "error", "dismissed"):
        raise ApiError(409, "that offer was already answered")
    if app.run_id is not None:
        raise ApiError(409, "busy")

    def go() -> None:
        skills_draft.run_job(job, None, trust_env=getattr(app, "trust_env", True), private=lambda: _private_now(app), how="click")

    threading.Thread(target=go, name="trigami-skill-draft", daemon=True).start()
    _audit(app, "draft", {"run": job.run_id})
    return 200, {"state": "drafting"}


def post_offer_dismiss(app, req, b: dict):
    from .. import skills_draft
    offer = _offer_arg(b)
    job = skills_draft.get(offer, app.home)
    if job is not None:
        if not skills_draft.dismiss(job):
            raise ApiError(409, "busy")
        return 200, {"state": "dismissed"}
    chat, run = b.get("chat"), b.get("run")  # an answered offer that only the chat record still holds
    if isinstance(chat, str) and isinstance(run, str) and _CHAT_ID.fullmatch(chat) and _RUN_ID.fullmatch(run):
        rec = app.chats.record if (app.chats.record or {}).get("id") == chat else app.chats.store.load(chat)
        d = ((rec or {}).get("skill_drafts") or {}).get(run)
        if d and d.get("offer") == offer:
            app.chats.set_skill_draft(chat, run, {**d, "state": "dismissed"})
            return 200, {"state": "dismissed"}
    raise ApiError(404, "that offer is gone")


def get_draft_settings(app, req):
    from .. import skills_draft
    return 200, {"draft_mode": skills_draft.get_mode(app.home), "local": _is_local(app), "home_trust": localaccess.on_home(app)}


def post_draft_settings(app, req, b: dict):
    from .. import skills_draft
    args = {"draft_mode": str(b.get("draft_mode"))[:10]}
    if b.get("draft_mode") in ("off", "ask"):
        # Build 67: turning drafting off, or to "ask", can only mean fewer drafts, so the home network may do it (switch on)
        how = localaccess.require_local(app, "skill_draft_settings_tighten", args, audit=_mcp_audit)
    else:
        # "on" (and anything unknown): since build 73 the same check (this screen, or a trusted home device)
        how = localaccess.require_local(app, localaccess.strict("mcp", "skill_draft_settings"), args, audit=_mcp_audit)
    try:
        mode = skills_draft.set_mode(app.home, b.get("draft_mode"))
    except ValueError as exc:
        raise ApiError(400, str(exc)) from None
    _audit(app, "draft_settings", {"draft_mode": mode, "via": how})
    return 200, {"draft_mode": mode, "local": how == "screen"}


# ---- build 69: which skills a run used ----------------------------------------------------------------------------------------
_RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _record_view(x: dict) -> dict:
    """One per-run record for the page and the run card. Same keys as the lesson records so one list can show both:
    {kind, id, name, run_id, step, when, why, mode, next_ok}. `mode` is "loaded" (the steps were put in the task) or "offered"."""
    return {"kind": "skill", "id": _line(x.get("id"), MAX_NAME), "name": _line(x.get("name"), MAX_NAME), "run_id": _line(x.get("run_id"), 64),
            "step": int(x.get("step") or 0), "when": _line(x.get("when"), 12), "why": _line(x.get("why"), 300), "mode": _line(x.get("mode"), 12),
            "next_ok": x.get("next_ok") if isinstance(x.get("next_ok"), bool) else None}


def get_run_skills(app, req, run_id):
    """GET /api/skills/runs/<run id>: the skills used in that run, oldest first. Read only. Token-gated like every route here (the
    route loader reads ROUTES below)."""
    rid = str(run_id or "").strip()
    if not _RUN_ID.fullmatch(rid):
        raise ApiError(400, "run id must be letters, digits, dashes and underscores")
    try:
        rows = _store(app).run_records(rid)
    except Exception:
        raise ApiError(500, "The skill records could not be read.") from None
    return 200, {"run_id": rid, "skills": [_record_view(x) for x in rows]}


# method, path pattern, handler, takes_name: for the plug-in route loader (package A0). Two path segments, so the catch-all
# /api/skills/<name> route cannot take it.
# Build 69 (A2): the loader wants a set of flag words, not a bool. remote_ok: read-only records of one's own runs; the session token and the
# remote-device Pro gate still apply (server.py).
ROUTES = [("GET", r"/api/skills/runs/([^/]+)", get_run_skills, ("takes_name", "remote_ok"))]
