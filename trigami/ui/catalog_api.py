"""GUI routes for skill and lesson packs (build 69, 1.13.0, item 10). See trigami/catalog.py for the pack format and the checks.

Every route here is for this computer's own screen only (no "remote_ok" flag: the plug-in loader refuses anything else, and the home
network switch never unlocks it). That covers reading a pasted path (it would show which files exist), installing, installing as
untrusted, trusting or removing a publisher key, and uninstalling. A pack comes from a pasted path on this computer or a small upload
from the page; nothing is ever fetched from the network and nothing in a pack is run."""

from __future__ import annotations

import base64
import binascii
import re

from .. import catalog
from ..cli import clean
from .store import ApiError

_FP = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}")


def _audit(app, what: str, args: dict, *, verdict: str = "allow", reason: str = "") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"catalog_{what}", args, verdict=verdict, auto_allowed=False, confirmed=True, reason=reason)
    except Exception:
        pass


def _body(req) -> dict:
    if not isinstance(req.body, dict):
        raise ApiError(400, "body must be a JSON object")
    return req.body


def _line(x, n: int) -> str:
    return " ".join(clean(str(x or "")).split())[:n]


def _source(b: dict) -> dict:
    """{"path": Path} or {"data": bytes} from the request: a pasted path on this computer, or a small zip uploaded from the page."""
    from pathlib import Path
    if isinstance(b.get("zip_b64"), str):
        raw = b["zip_b64"]
        if len(raw) > catalog.MAX_UPLOAD * 4 // 3 + 16:
            raise ApiError(400, "That file is too large to upload. Paste its path on this computer instead.")
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(400, "The upload was not a valid file.") from None
        if not data:
            raise ApiError(400, "The file is empty.")
        return {"data": data}
    if isinstance(b.get("path"), str):
        from .launch import _drive_kind, _exists_quickly
        from .projects_api import clean_pasted_path
        path_s, problem = clean_pasted_path(b["path"])
        if problem:
            raise ApiError(400, problem.replace("folder's", "pack's").replace("folder", "pack"))
        if re.match(r"(?i)^[a-z][a-z0-9+.-]{1,}://", path_s):
            raise ApiError(400, "Packs are read from this computer only, never from a web address.")
        if not Path(path_s).is_absolute():
            raise ApiError(400, "Use the full path, starting from a drive letter or a slash.")
        try:
            kind = _drive_kind(path_s)
        except Exception:
            kind = "unknown"
        if kind != "local" and not _exists_quickly(path_s, 2.0):
            raise ApiError(400, "That path is on a drive that did not answer, or it does not exist.")
        return {"path": Path(path_s)}
    raise ApiError(400, "Paste the path of a pack file or folder on this computer, or choose a pack file.")


def _view(rep: dict) -> dict:
    items = []
    for it in rep.get("items") or []:
        items.append({"kind": it["kind"], "name": _line(it.get("name"), 64), "ok": bool(it.get("ok", True)), "why": _line(it.get("why"), 200),
                      "has_code": bool(it.get("has_code")), "code_reasons": [_line(r, 160) for r in (it.get("code_reasons") or [])][:8],
                      "description": _line(it.get("description"), 200), "files": int(it.get("file_count") or len(it.get("files") or [])),
                      "count": int(it.get("count") or 0), "refused": int(it.get("refused") or 0),
                      "examples": [_line(e, 100) for e in (it.get("examples") or [])][:3]})
    fp = rep.get("fingerprint") or ""
    spaced = catalog.show_fingerprint  # the grouped form people compare by eye
    return {"status": rep.get("status", "invalid"), "problems": [_line(p, 300) for p in rep.get("problems") or []][:6],
            "pack_id": _line(rep.get("pack_id"), 64), "name": _line(rep.get("name"), 80), "pack_version": _line(rep.get("pack_version"), 30),
            "publisher": _line(rep.get("publisher"), 80), "claimed_publisher": _line(rep.get("claimed_publisher"), 80),
            "created": _line(rep.get("created"), 40), "description": _line(rep.get("description"), 400),
            "key": fp, "fingerprint": spaced(fp) if fp else "", "manifest_sha256": rep.get("manifest_sha256", ""),
            "items": items, "installed": bool(rep.get("installed")), "ignored_keys": int(rep.get("ignored_keys") or 0)}


def get_state(app, req):
    return 200, catalog.state(app.home)


def post_inspect(app, req):
    src = _source(_body(req))
    rep = catalog.inspect(app.home, **src)
    out = _view(rep)
    out["public_key"] = rep.get("public_key", "") if rep.get("status") in ("trusted", "unknown_publisher") else ""
    _audit(app, "inspect", {"pack": out["pack_id"], "status": out["status"]})
    return 200, out


def post_install(app, req):
    b = _body(req)
    src = _source(b)
    expect = b.get("manifest_sha256", "")
    if not isinstance(expect, str) or not re.fullmatch(r"[0-9a-f]{64}", expect):
        raise ApiError(400, "Look at the pack first, then install it.")
    untrusted = b.get("untrusted", False)
    if not isinstance(untrusted, bool):
        raise ApiError(400, "untrusted must be true or false")
    try:
        res = catalog.install(app.home, expect_sha=expect, untrusted=untrusted, **src)
    except catalog.PackError as exc:
        _audit(app, "install", {"untrusted": untrusted}, verdict="deny", reason=str(exc)[:200])
        raise ApiError(400, str(exc)) from None
    _audit(app, "install", {"pack": res["pack_id"], "skills": len(res["skills"]), "lessons": res["lessons"], "trust": res["trust"]},
           reason="arrived pending: nothing is approved by installing")
    n_s, n_l = len(res["skills"]), res["lessons"]
    msg = (f"Installed {n_s} skill{'s' if n_s != 1 else ''} and {n_l} lesson{'s' if n_l != 1 else ''}. All of them are waiting for your OK: "
           "open Skills or Wisdom, read each one, and approve the ones you want.")
    if res["trust"] == "untrusted":
        msg += " This pack is not from a publisher you trust. Its lessons carry the tag \"untrusted\", and it is listed as untrusted under Skill and lesson packs."
    return 200, {"ok": True, "message": msg, **res}


def post_uninstall(app, req):
    pid = _body(req).get("pack_id")
    if not isinstance(pid, str) or not _ID.fullmatch(pid):
        raise ApiError(400, "pack_id must be the id of an installed pack")
    try:
        res = catalog.uninstall(app.home, pid)
    except catalog.PackError as exc:
        raise ApiError(404, str(exc)) from None
    _audit(app, "uninstall", {"pack": pid, "removed": res["removed"], "kept": len(res["remaining"])})
    kept = len(res["remaining"])
    msg = f"Removed {res['removed']} item{'s' if res['removed'] != 1 else ''} that were still waiting."
    if kept:
        msg += f" {kept} you already approved {'is' if kept == 1 else 'are'} still here; remove {'it' if kept == 1 else 'them'} yourself if you do not want them."
    return 200, {"ok": True, "message": msg, **res}


def post_key_add(app, req):
    b = _body(req)
    try:
        got = catalog.add_key(app.home, b.get("name"), b.get("key"))
    except catalog.PackError as exc:
        raise ApiError(400, str(exc)) from None
    _audit(app, "key_add", {"name": got["name"], "fingerprint": got["fingerprint"]}, reason="a publisher key was trusted at this computer")
    return 200, {"ok": True, "message": f"{got['name']} is now a trusted publisher.", **got}


def post_key_remove(app, req):
    fp = _body(req).get("fingerprint")
    if not isinstance(fp, str) or not _FP.fullmatch(fp):
        raise ApiError(400, "fingerprint must be the key's fingerprint")
    if not catalog.remove_key(app.home, fp):
        raise ApiError(404, "That key is not in your trusted list (built-in keys cannot be removed).")
    _audit(app, "key_remove", {"fingerprint": fp})
    return 200, {"ok": True}


ROUTES = [
    ("GET", r"/api/catalog/state", get_state),
    ("POST", r"/api/catalog/inspect", post_inspect),
    ("POST", r"/api/catalog/install", post_install),
    ("POST", r"/api/catalog/uninstall", post_uninstall),
    ("POST", r"/api/catalog/keys/add", post_key_add),
    ("POST", r"/api/catalog/keys/remove", post_key_remove),
]
