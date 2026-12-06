"""GUI routes for the reference shelf (build 69, package SH, item 73). Plug-in module: see PLUGIN_MODULES in api.py. Logic: trigami/shelf.py.

GET    /api/shelf                the list (title, address, date, device, version, kind, size), the switch and the size limits
GET    /api/shelf/search?q=      the shelf search the agent does, for the Settings box (no model, works offline)
GET    /api/shelf/recent         what the newest run did with the shelf: {saved, used, page}; open to a signed-in phone (counts only)
POST   /api/shelf/add            {path} a file on this computer, or {text, title, source} a page; plus optional {device, version}
POST   /api/shelf/save-page      save the last page the agent read
PUT    /api/shelf/auto           {on}: "Save manuals automatically" (off by default)
DELETE /api/shelf/<id>           remove one entry

Everything except `recent` is "this computer's own screen only": adding and removing never work from a phone. Nothing here, and
nothing in shelf.py, sends anything off this machine."""

from __future__ import annotations

import os
from pathlib import Path

from .. import shelf as _shelf
from .store import ApiError


def _body(req) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def _row(e: dict) -> dict:
    return {"id": e["id"], "title": e["title"], "source": e["source"], "saved": e["saved"], "device": e["device"], "version": e["version"],
            "kind": e["kind"], "size": e["size"]}


def _limits() -> dict:
    return {"file_mb": _shelf.MAX_FILE_BYTES // (1024 * 1024), "shelf_mb": _shelf.MAX_SHELF_BYTES // (1024 * 1024)}


def get_shelf(app, req):
    sh = _shelf.shelf()
    rows = [_row(e) for e in sh.list()]
    return 200, {"entries": rows, "auto": sh.auto_enabled(), "total_bytes": sum(r["size"] for r in rows), "limits": _limits(),
                 "types": [e.lstrip(".").upper() for e in _shelf.DOC_EXTENSIONS]}


def get_search(app, req):
    q = str((req.query or {}).get("q") or "")[:300]
    return 200, {"results": [{k: r[k] for k in ("id", "title", "source", "saved", "device", "version", "kind", "snippet")} for r in _shelf.shelf().search(q, 5)]}


def get_recent(app, req):
    return 200, _shelf.recent()


def post_add(app, req):
    b = _body(req)
    common = {"device": str(b.get("device") or ""), "version": str(b.get("version") or ""), "title": str(b.get("title") or "")}
    try:
        path = str(b.get("path") or "").strip().strip('"')
        if path:
            p = Path(path).expanduser()
            if not p.is_file():
                raise ApiError(400, "That file was not found on this computer.")
            if p.stat().st_size > _shelf.MAX_FILE_BYTES:
                raise _shelf.ShelfError(f"it is bigger than {_shelf.MAX_FILE_BYTES // (1024 * 1024)} MB, the most one shelf file may be")
            with open(p, "rb") as f:
                data = f.read(_shelf.MAX_FILE_BYTES + 1)
            ent = _shelf.shelf().add_document(p.name, data, source=str(b.get("source") or ""), **common)
        elif isinstance(b.get("text"), str) and b["text"].strip():
            ent = _shelf.shelf().add_text(common.pop("title"), b["text"], source=str(b.get("source") or ""), html_page=bool(b.get("html")), **common)
        else:
            raise ApiError(400, "Give the path of a file, or paste the page text.")
    except _shelf.ShelfError as exc:
        raise ApiError(400, f"Not added: {exc}.") from exc
    except OSError:
        raise ApiError(400, "That file could not be read.")
    return 200, {"entry": ent}


def post_save_page(app, req):
    try:
        return 200, {"entry": _shelf.save_last_page()}
    except _shelf.ShelfError as exc:
        raise ApiError(400, f"Not saved: {exc}.") from exc


def put_auto(app, req):
    b = _body(req)
    if not isinstance(b.get("on"), bool):
        raise ApiError(400, 'Send {"on": true} or {"on": false}.')
    return 200, {"auto": _shelf.shelf().set_auto(b["on"])}


def delete_entry(app, req, eid):
    try:
        ok = _shelf.shelf().delete(int(eid))
    except ValueError:
        ok = False
    if not ok:
        raise ApiError(404, "That entry is not on the shelf.")
    return 200, {"ok": True}


ROUTES = [
    ("GET", r"/api/shelf", get_shelf),
    ("GET", r"/api/shelf/search", get_search),
    ("GET", r"/api/shelf/recent", get_recent, ("remote_ok",)),
    ("POST", r"/api/shelf/add", post_add),
    ("POST", r"/api/shelf/save-page", post_save_page),
    ("PUT", r"/api/shelf/auto", put_auto),
    ("DELETE", r"/api/shelf/([^/]+)", delete_entry, ("takes_name",)),
]
