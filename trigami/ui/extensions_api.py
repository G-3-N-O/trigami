"""GUI routes for extensions (ARCHITECTURE 1.9). Listing reads manifests only and never imports an
extension. Turning one on for the active project is a human act: it needs the digest the screen showed,
`confirmed: true`, and a GUI that listens only on this computer. Every change goes to the audit log."""

from __future__ import annotations

from pathlib import Path

from ..cli import clean
from ..config import project_key
from ..extensions.discover import discover
from ..extensions.manifest import PERMISSIONS
from ..extensions.store import ExtensionStore
from .mcp_api import _local_only
from .store import ApiError

README_NOTE = "An extension is code that runs with your user rights. Turn on only extensions you trust."


def _audit(app, what: str, args: dict, *, verdict: str = "allow", confirmed: bool = False, reason: str = "") -> None:
    from ..audit import AuditLog
    from ..config import audit_log_path
    AuditLog(audit_log_path(app.home)).record(f"extension_{what}", args, verdict=verdict, auto_allowed=False,
                                              confirmed=confirmed, reason=reason)


def second_warning(f, store) -> dict | None:
    """The second warning this code extension still needs confirmed on this PC, or None. Where the OS cannot confine
    extension code ("unconfined") or cannot keep its network closed ("network_open"), the extension stays off until
    the person confirms the warning for this exact version (the check itself is extensions/process.confinement_problem)."""
    m = f.manifest
    if m is None or not m.has_code or f.source == "builtin" or not f.digest:
        return None
    from ..extensions import process
    try:
        why, _allow = process.confinement_problem(f, store)
    except Exception:
        return None
    if not why:
        return None
    kind = "unconfined" if "no operating-system sandbox" in why else "network_open"
    return {"kind": kind, "text": why[0].upper() + why[1:] + "."}


def _row(f, enabled: dict[str, str], store=None) -> dict:
    row = {"name": f.name, "source": f.source, "where": clean(f.where), "error": clean(f.error), "enabled": False,
           "changed": False, "digest": "", "fingerprint": ""}
    m = f.manifest
    if m is None or f.error:
        return row
    row.update(m.as_dict())
    row["signed"] = bool(f.signed)
    row["removable"] = f.source == "folder"
    row["isolated"] = bool(m.has_code and f.source != "builtin")
    row["official"] = bool(f.signed)  # shipped in the signed program, or carries a valid official signature
    row["description"] = clean(m.description)
    row["permissions"] = [{"name": p, "text": PERMISSIONS[p][0], "enforced": PERMISSIONS[p][1]} for p in m.permissions]
    row["digest"] = f.digest
    row["second_warning"] = second_warning(f, store) if store is not None else None
    row["fingerprint"] = f.digest[:12]
    if f.name in enabled:
        row["enabled"] = enabled[f.name] == f.digest
        row["changed"] = enabled[f.name] != f.digest
    if m.has_theme:
        row["colors"] = {"label": m.theme_label, "dark": m.theme_dark, "light": m.theme_light}
    return row


def active_theme(app) -> dict | None:
    """The theme chosen for the active project, when its extension is still on and unchanged."""
    store = ExtensionStore(app.home)
    key = project_key(app.workspace)
    name = store.theme(key)
    if not name:
        return None
    enabled = store.enabled(key)
    for f in discover(app.home):
        if f.ok and f.name == name and enabled.get(name) == f.digest and f.manifest.has_theme:
            m = f.manifest
            return {"name": name, "label": m.theme_label, "dark": m.theme_dark, "light": m.theme_light}
    return None


def path_parts(req, *idx):
    """Pick (and URL-decode) segments of /api/extensions/<name>/<what>/<id>/..."""
    from urllib.parse import unquote
    parts = req.path.split("/")
    return tuple(unquote(parts[i]) for i in idx)


def _clean_blocks(raw: object) -> list[dict]:
    """A panel is data, never markup: text, a bullet list or label/value rows, all plain strings the page shows
    with textContent. Anything else is dropped."""
    blocks = raw.get("blocks") if isinstance(raw, dict) else raw
    out: list[dict] = []
    for b in (blocks if isinstance(blocks, list) else [])[:40]:
        if not isinstance(b, dict):
            continue
        t = b.get("type")
        if t == "text" and isinstance(b.get("text"), str):
            out.append({"type": "text", "text": clean(b["text"])[:2000]})
        elif t == "list" and isinstance(b.get("items"), list):
            out.append({"type": "list", "items": [clean(str(i))[:300] for i in b["items"][:50]]})
        elif t == "kv" and isinstance(b.get("rows"), list):
            rows = [[clean(str(r[0]))[:80], clean(str(r[1]))[:300]] for r in b["rows"][:50]
                    if isinstance(r, (list, tuple)) and len(r) == 2]
            out.append({"type": "kv", "rows": rows})
    return out


def get_panel(app, req, name, panel_id):
    from ..extensions.host import load_extensions
    store = ExtensionStore(app.home)
    key = project_key(app.workspace)
    found = next((f for f in discover(app.home) if f.ok and f.name == name), None)
    if found is None:
        raise ApiError(404, "No usable extension has that name.")
    if not store.is_enabled(key, name, found.digest):
        raise ApiError(409, "Turn that extension on for this project first.")
    decl = next((p for p in found.manifest.panels if p.id == panel_id), None)
    if decl is None:
        raise ApiError(404, "That extension has no such panel.")
    host = load_extensions(app.home, app.workspace, found=[found])
    ext = host.loaded.get(name)
    fn = ext.panels.get(panel_id) if ext else None
    if fn is None:
        raise ApiError(502, clean((host.warnings or ["The panel could not be started."])[0]))
    try:
        data = fn()
    except Exception as exc:
        raise ApiError(502, "The panel did not answer: " + clean(exc)[:200]) from None
    return 200, {"title": decl.title, "blocks": _clean_blocks(data)}


def post_provider_add(app, req, body, name, provider):
    from types import SimpleNamespace

    from .api import put_model
    _local_only(app, "extension_provider_add", {"extension": name, "provider": provider})
    if not isinstance(body, dict) or body.get("confirmed") is not True:
        raise ApiError(400, "Adding a model endpoint needs your confirmation.")
    store = ExtensionStore(app.home)
    key = project_key(app.workspace)
    found = next((f for f in discover(app.home) if f.ok and f.name == name), None)
    if found is None or not store.is_enabled(key, name, found.digest):
        raise ApiError(409, "Turn that extension on for this project first.")
    decl = next((p for p in found.manifest.providers if p.name == provider), None)
    if decl is None:
        raise ApiError(404, "That extension has no such provider.")
    entry = {"base_url": decl.base_url, "protocol": decl.protocol, "tool_mode": "native"}
    if decl.model:
        entry["model"] = decl.model
    model_name = f"ext-{name}-{provider}"[:64]
    put_model(app, SimpleNamespace(body=entry), model_name)
    _audit(app, "provider_add", {"extension": name, "provider": provider, "base_url": decl.base_url}, confirmed=True)
    return 200, {"ok": True, "model": model_name}


def delete_extension(app, req, name):
    import shutil
    _local_only(app, "extension_remove", {"extension": name})
    body = req.body if isinstance(getattr(req, "body", None), dict) else {}
    if body.get("confirmed") is not True:
        raise ApiError(400, "Removing an extension needs your confirmation.")
    found = next((f for f in discover(app.home) if f.name == name), None)
    if found is None:
        raise ApiError(404, "No extension has that name.")
    if found.source != "folder" or found.path is None:
        raise ApiError(400, "This one comes with Trigami or was installed as a package, so it cannot be removed here. "
                            "Turn it off instead (or remove the package with pip).")
    base = (Path(app.home) / "extensions").resolve()
    target = Path(found.path)
    if target.is_symlink() or target.resolve().parent != base:
        raise ApiError(400, "That folder is not inside the extensions folder, so Trigami will not delete it.")
    shutil.rmtree(target)
    from ..extensions.process import ext_root
    shutil.rmtree(ext_root() / "data" / name, ignore_errors=True)
    for old in (ext_root() / "run").glob(f"{name}-*"):
        shutil.rmtree(old, ignore_errors=True)
    ExtensionStore(app.home).forget(name)
    _audit(app, "remove", {"extension": name}, confirmed=True)
    return get_extensions(app, req)


def get_extensions(app, req):
    store = ExtensionStore(app.home)
    key = project_key(app.workspace)
    enabled = store.enabled(key)
    rows = [_row(f, enabled, store) for f in discover(app.home)]
    return 200, {"project": str(app.workspace), "note": README_NOTE, "extensions": rows, "theme": active_theme(app),
                 "confinement": confinement_status()}


def confinement_status() -> dict:
    """Can this PC confine extension code with the operating system? Said in plain words on the Extensions page, so the
    permissions an extension lists are never mistaken for locks where there are none."""
    from .. import sandbox
    try:
        av = sandbox.availability()
    except Exception:
        av = None
    if av is not None and av.ok:
        return {"ok": True, "text": "This PC can confine extension code: it can read its own folder, write only its own data "
                                    "folder, and has no network unless it declared one."}
    why = f" ({av.reason})" if av is not None and getattr(av, "reason", "") else ""
    return {"ok": False, "text": "This PC cannot confine extension code with the operating system" + why + ". An extension still "
                                 "runs as a separate process with a cleaned environment, but the permissions it lists are what its "
                                 "author says, not locks. Turn on only extensions you trust."}


def post_acknowledge(app, req, body, name):
    """Confirm the second warning for this exact version of a code extension ("no OS sandbox on this PC" or "no network
    block on this PC"). Only from this computer's own window, only for the warning the extension actually needs now."""
    if not isinstance(body, dict) or body.get("kind") not in ExtensionStore.ACK_KINDS:
        raise ApiError(400, "kind must be unconfined or network_open")
    _local_only(app, "extension_acknowledge", {"extension": name})
    found = next((f for f in discover(app.home) if f.ok and f.name == name), None)
    if found is None:
        raise ApiError(404, "No usable extension has that name.")
    if body.get("confirmed") is not True:
        _audit(app, "acknowledge", {"extension": name, "kind": body["kind"]}, verdict="deny", reason="not confirmed")
        raise ApiError(400, "This warning needs your confirmation.")
    if body.get("digest") != found.digest:
        _audit(app, "acknowledge", {"extension": name, "kind": body["kind"]}, verdict="deny", reason="changed since it was shown")
        raise ApiError(409, "The extension changed since it was shown. Look at it again first.")
    store = ExtensionStore(app.home)
    needed = second_warning(found, store)
    if needed is None or needed["kind"] != body["kind"]:
        raise ApiError(409, "That warning does not apply to this extension on this PC.")
    store.acknowledge(name, body["kind"], found.digest)
    _audit(app, "acknowledge", {"extension": name, "kind": body["kind"], "version": found.manifest.version}, confirmed=True)
    return get_extensions(app, req)


def post_enable(app, req, body, name):
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise ApiError(400, "enabled must be true or false")
    store = ExtensionStore(app.home)
    key = project_key(app.workspace)
    found = next((f for f in discover(app.home) if f.ok and f.name == name), None)
    if body["enabled"]:
        _local_only(app, "extension_enable", {"extension": name})
        if found is None:
            raise ApiError(404, "No usable extension has that name.")
        if body.get("confirmed") is not True:
            _audit(app, "enable", {"extension": name}, verdict="deny", reason="not confirmed")
            raise ApiError(400, "Turning on an extension needs your confirmation.")
        if body.get("digest") != found.digest:
            _audit(app, "enable", {"extension": name}, verdict="deny", reason="changed since it was shown")
            raise ApiError(409, "The extension changed since it was shown. Look at it again before turning it on.")
        store.enable(key, name, found.digest)
        _audit(app, "enable", {"extension": name, "version": found.manifest.version, "source": found.source,
                               "permissions": ",".join(found.manifest.permissions)}, confirmed=True)
    else:
        store.disable(key, name)
        _audit(app, "disable", {"extension": name})
    return get_extensions(app, req)


def put_theme(app, req, body):
    if not isinstance(body, dict) or not isinstance(body.get("name"), str):
        raise ApiError(400, "name must be text (empty for the default colors)")
    name = body["name"]
    store = ExtensionStore(app.home)
    key = project_key(app.workspace)
    if name:
        found = next((f for f in discover(app.home) if f.ok and f.name == name and f.manifest.has_theme), None)
        if found is None or store.enabled(key).get(name) != found.digest:
            raise ApiError(400, "Turn that theme on for this project first.")
    store.set_theme(key, name)
    _audit(app, "theme", {"extension": name or "(default)"})
    return get_extensions(app, req)
