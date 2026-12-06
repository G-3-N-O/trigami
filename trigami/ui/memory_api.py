"""Settings > Wisdom and memory (ARCHITECTURE 1.29): read and edit the two memory files, and clear one.

The files are plain text the user could edit with any editor; this is the same thing in the app. Every
change is written to the audit log (sizes only, never the text)."""

from __future__ import annotations

from ..audit import AuditLog
from ..config import audit_log_path
from ..memory import MAX_FILE_TOKENS, SCOPES, MemoryProblem, MemoryStore
from .mcp_api import _local_only
from .store import ApiError


MAX_FORGET_DAYS = 3650
FORGET_EVERYTHING_PHRASE = "forget everything"


def _store(app) -> MemoryStore:
    return MemoryStore(app.workspace, app.home)


def _scope(raw: str) -> str:
    if raw not in SCOPES:
        raise ApiError(404, "memory scope must be 'project' or 'global'")
    return raw


def _row(v) -> dict:
    return {"scope": v.scope, "path": v.path, "exists": v.exists, "text": v.text, "entries": v.entries,
            "tokens": v.tokens, "loaded": v.loaded, "older_dropped": v.older_dropped,
            "secret_skipped": v.secret_skipped}


def view(app) -> dict:
    store = _store(app)
    rows = {s: _row(store.view(s)) for s in SCOPES}
    out = {"project": rows["project"], "global": rows["global"], "saved": sum(r["entries"] for r in rows.values()),
           "cap_tokens": MAX_FILE_TOKENS}
    try:  # build 64: the facts with ids and pins, and the size of the Memory database
        out["facts"] = [{k: f[k] for k in ("id", "text", "scope", "source", "pinned", "confirmed", "created", "updated")} for f in store.facts()]
        out.update(index_info(app))
    except Exception:
        pass
    return out


def index_info(app) -> dict:
    """The Memory database in numbers: bytes on disk, facts and indexed chat turns."""
    from .. import memory_db
    c = memory_db.counts(app.home)
    return {"size_bytes": memory_db.size_bytes(app.home), "fact_count": c["facts"], "chat_turns_indexed": c["chats"]}


def _audit(app, tool: str, scope: str, before: int, after: int) -> None:
    AuditLog(audit_log_path(app.home), {"workspace": str(app.workspace)}).record(
        tool, {"scope": scope, "bytes_before": before, "bytes_after": after},
        verdict="allow", auto_allowed=False, reason="edited by the user in Settings, Wisdom and memory", confirmed=True)


def get_memory(app, req):
    return 200, view(app)


def put_memory(app, req, body: dict, scope: str):
    _local_only(app, "memory_edit", {"scope": scope})
    scope = _scope(scope)
    text = body.get("text")
    if not isinstance(text, str):
        raise ApiError(400, "text must be a string")
    store = _store(app)
    before = len(store.read(scope).encode("utf-8", "replace"))
    try:
        store.replace_all(scope, text)
    except MemoryProblem as exc:
        raise ApiError(400, str(exc)) from None
    _audit(app, "memory_edit", scope, before, len(store.read(scope).encode("utf-8", "replace")))
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, view(app)


def post_clear(app, req, body: dict, scope: str):
    _local_only(app, "memory_clear", {"scope": scope})
    scope = _scope(scope)
    if body.get("confirmed") is not True:
        raise ApiError(400, "clearing memory needs confirmed: true")
    store = _store(app)
    before = len(store.read(scope).encode("utf-8", "replace"))
    try:
        store.clear(scope)
    except MemoryProblem as exc:
        raise ApiError(400, str(exc)) from None
    _audit(app, "memory_clear", scope, before, 0)
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, view(app)


# ---- build 64: the Memory database operations (local-only; the routes and the screen are wired elsewhere) -------------
def add_fact(app, req, body: dict):
    """A note the user typed (the Memory screen, /remember): source `user`. `scope` is 'project' (default) or 'global'."""
    _local_only(app, "memory_add", {"scope": str(body.get("scope", "project"))})
    scope = str(body.get("scope", "project"))
    text = body.get("text")
    if not isinstance(text, str):
        raise ApiError(400, "text must be a string")
    store = _store(app)
    try:
        fact = store.add_user(text, scope)
    except MemoryProblem as exc:
        raise ApiError(400, str(exc)) from None
    _audit(app, "memory_add", fact["scope"], 0, len(fact["text"].encode("utf-8", "replace")))
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, {**view(app), "added": fact["id"]}


def post_pin(app, req, body: dict, fact_id: str):
    _local_only(app, "memory_pin", {"id": fact_id})
    on = body.get("pinned")
    if not isinstance(on, bool):
        raise ApiError(400, "pinned must be true or false")
    try:
        found = _store(app).pin(fact_id, on)
    except MemoryProblem as exc:
        raise ApiError(400, str(exc)) from None
    if not found:
        raise ApiError(404, "no such saved note")
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, view(app)


def post_forget_chats(app, req, body: dict):
    """Forget the indexed chats older than `days` days. Facts and the saved chats themselves are not touched."""
    from .. import memory_db
    _local_only(app, "memory_forget_chats", {"days": body.get("days")})
    days = body.get("days")
    if isinstance(days, bool) or not isinstance(days, (int, float)) or not 1 <= days <= MAX_FORGET_DAYS:
        raise ApiError(400, f"days must be a number of days from 1 to {MAX_FORGET_DAYS}")
    if body.get("confirmed") is not True:
        raise ApiError(400, "forgetting chats needs confirmed: true")
    n = memory_db.forget_chats_older_than(app.home, days)
    _audit(app, "memory_forget_chats", "chats", n, 0)
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, {**view(app), "forgotten": n}


def post_forget_everything(app, req, body: dict):
    """Forget every note and every indexed chat in the Memory database (Wisdom is a separate file and is not touched)."""
    from .. import memory_db
    _local_only(app, "memory_forget_everything", {})
    conf = body.get("confirm")
    if not isinstance(conf, str) or conf.strip().lower() != FORGET_EVERYTHING_PHRASE:  # build 64: a typed confirmation, not a flag
        raise ApiError(400, f'To forget everything, send confirm: "{FORGET_EVERYTHING_PHRASE}".')
    gone = memory_db.forget_everything(app.home)
    _audit(app, "memory_forget_everything", "all", gone["facts"] + gone["chats"], 0)
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, {**view(app), "forgotten": gone}


# ---- build 64: what the routes and the screens need on top of those ------------------------------------------------------------
def split_scope(text: str, scope) -> tuple[str, str]:
    """('project' | 'global', text). With no scope given, "project: ..." or "global: ..." at the start of the text picks one, and
    the default is global (/remember saves a preference; the Memory screen's own Add box says which)."""
    text = str(text or "").strip()
    if scope in (None, ""):
        for prefix, sc in (("project:", "project"), ("global:", "global")):
            if text.lower().startswith(prefix):
                return sc, text[len(prefix):].strip()
        return "global", text
    return str(scope), text


def post_remember(app, req, body: dict):
    """/remember <text> from the chat box or the terminal view. Memory writes are for this computer's screen only."""
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "Write what to remember after /remember.")
    scope, text = split_scope(text, body.get("scope"))
    if scope not in SCOPES:
        raise ApiError(400, "scope must be 'project' or 'global'")
    code, out = add_fact(app, req, {"scope": scope, "text": text})
    fact = next((f for f in out.get("facts", []) if f["id"] == out.get("added")), None)
    return code, {"ok": True, "id": out.get("added"), "scope": scope, "text": fact["text"] if fact else text}


def post_fact_confirm(app, req, body: dict, fact_id: str):
    """Confirm a note imported from a project's own memory.md ("Imported from the project file, not confirmed"). Until then it is
    listed but never sent to the model."""
    _local_only(app, "memory_confirm", {"id": fact_id})
    if not _store(app).confirm(fact_id):
        raise ApiError(404, "no such saved note")
    _audit(app, "memory_confirm", "fact", 0, 0)
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, view(app)


def post_fact_delete(app, req, body: dict, fact_id: str):
    _local_only(app, "memory_delete", {"id": fact_id})
    try:
        gone = _store(app).delete(fact_id)
    except MemoryProblem as exc:
        raise ApiError(400, str(exc)) from None
    if not gone:
        raise ApiError(404, "no such saved note")
    _audit(app, "memory_delete", "fact", 0, 0)
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, view(app)


def post_fact_edit(app, req, body: dict, fact_id: str):
    _local_only(app, "memory_fact_edit", {"id": fact_id})
    text = body.get("text")
    if not isinstance(text, str):
        raise ApiError(400, "text must be a string")
    try:
        fact = _store(app).edit(fact_id, text)
    except MemoryProblem as exc:
        raise ApiError(400, str(exc)) from None
    if fact is None:
        raise ApiError(404, "no such saved note")
    _audit(app, "memory_fact_edit", "fact", 0, len(fact["text"].encode("utf-8", "replace")))
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, view(app)


# ---- build 64: reference pictures and trusted cameras (memory_pictures). All local-only; the audit file gets names only. ----
def _pictures_view(app) -> dict:
    from .. import memory_pictures as mp
    sees = None
    try:  # the current model's vision flag (never its name): the screen says so when saved pictures cannot be used
        reg, _e, _p = app.registry()
        entry = reg.get(app.model or "")
        sees = mp.entry_sees(entry, app.home) if entry is not None else None
    except Exception:
        sees = None
    return {"model_sees_pictures": sees, "pictures": mp.list_pictures(app.home), "cameras": mp.list_cameras(app.home), "pictures_bytes": mp.folder_size(app.home),
            "limits": {"per_name": mp.MAX_PER_NAME, "names": mp.MAX_NAMES, "camera_per_day": mp.CAMERA_PER_DAY,
                       "camera_total": mp.CAMERA_TOTAL}}


def _pic_audit(app, what: str, **fields) -> None:
    try:
        AuditLog(audit_log_path(app.home), {"workspace": str(app.workspace)}).event(what, decision="allow", **fields)
    except Exception:
        pass


def get_pictures(app, req):
    _local_only(app, "memory_pictures", {})
    return 200, _pictures_view(app)


def remember_picture(app, req, body: dict):
    """`/remember` with a picture attached, or "Remember this picture". Body: path (the `.trigami/attachments/...` path the chat
    tray returned), name (may be "Luna (my dog)"), kind (person, pet, place, thing), scope ('global' default, or 'project').
    Accepts ONLY a picture the user attached through the chat tray of this app; Private mode saves nothing."""
    from .. import memory_pictures as mp
    from ..config import project_key
    _local_only(app, "memory_picture_add", {"kind": str(body.get("kind", ""))[:20]})
    settings = app.settings_for()
    if settings is None or settings.private_mode:
        raise ApiError(400, "Private mode saves nothing, so the picture was not kept.")
    name, desc = mp.split_name(str(body.get("name", "")))
    scope = "global" if body.get("scope", "global") == "global" else "project:" + project_key(app.workspace)
    try:
        got = mp.remember_user_picture(app.home, app.workspace, body.get("path"), name, str(body.get("kind", "")), scope=scope, description=desc)
    except mp.PictureProblem as exc:
        raise ApiError(400, str(exc)) from None
    _pic_audit(app, "memory_picture_add", names=got["name"], kind=got["kind"], source="user")
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, {**_pictures_view(app), "added": got["id"], "tokens": got["tokens"], **({"warning": got["warning"]} if got.get("warning") else {})}


def get_picture_file(app, req, pid: str):
    from .api import Raw
    from .. import memory_pictures as mp
    _local_only(app, "memory_picture_view", {})
    got = mp.picture_bytes(app.home, pid)
    if got is None:
        raise ApiError(404, "not found")
    return Raw(200, got[0], got[1])


def post_picture_delete(app, req, body: dict, pid: str):
    from .. import memory_pictures as mp
    _local_only(app, "memory_picture_delete", {})
    if not mp.delete_picture(app.home, pid):
        raise ApiError(404, "no such picture")
    _pic_audit(app, "memory_picture_delete", count=1)
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, _pictures_view(app)


def post_picture_pin(app, req, body: dict, pid: str):
    from .. import memory_pictures as mp
    _local_only(app, "memory_picture_pin", {})
    on = body.get("pinned")
    if not isinstance(on, bool):
        raise ApiError(400, "pinned must be true or false")
    try:
        found = mp.pin_picture(app.home, pid, on)
    except mp.PictureProblem as exc:
        raise ApiError(400, str(exc)) from None
    if not found:
        raise ApiError(404, "no such picture")
    return 200, _pictures_view(app)


def post_picture_forget_name(app, req, body: dict):
    """Forget every picture saved under a name (files too)."""
    from .. import memory_pictures as mp
    _local_only(app, "memory_picture_forget_name", {})
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "name is required")
    n = mp.forget_name(app.home, name.strip())
    _pic_audit(app, "memory_picture_forget_name", count=n)
    app.bus.publish("settings_changed", {"section": "memory"})
    return 200, {**_pictures_view(app), "forgotten": n}


def put_camera(app, req, body: dict):
    """Add (or change the folder of) a trusted camera. Only at the computer Trigami runs on; at most 5; the folder is checked."""
    from .. import memory_pictures as mp
    _local_only(app, "memory_camera_add", {})
    try:
        cam = mp.add_camera(app.home, str(body.get("name", "")), str(body.get("folder", "")), app.workspace)
    except mp.PictureProblem as exc:
        raise ApiError(400, str(exc)) from None
    _pic_audit(app, "memory_camera_add", names=cam["name"])
    return 200, _pictures_view(app)


def post_camera_remove(app, req, body: dict):
    from .. import memory_pictures as mp
    _local_only(app, "memory_camera_remove", {})
    if not mp.remove_camera(app.home, str(body.get("name", ""))):
        raise ApiError(404, "no such camera")
    _pic_audit(app, "memory_camera_remove", count=1)
    return 200, _pictures_view(app)
