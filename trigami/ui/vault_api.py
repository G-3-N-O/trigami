"""GUI routes for saved logins (build 69, package B5; build 77 adds levels, switches, recent sign-ins and home-device rules). Plug-in
module: see PLUGIN_MODULES in api.py. Logic and rules: trigami/vault.py.

GET    /api/vault/status                      {available, enabled, desktop_control, via, tls, switches, levels, act_label}
GET    /api/vault/entries                     the list: address, user name, label, level, flags, dates. Never a password or a code seed.
GET    /api/vault/activity?limit=50           the last vault_* audit rows in plain fields (no secrets)
POST   /api/vault/preview                     {address} -> the exact address that would be saved (the xn-- form of a non-ASCII name)
POST   /api/vault/entries                     add {address, username, label, password, seed, use, act_unattended}
PUT    /api/vault/entries/<id>                change {username, label, always, use, act_unattended}
PUT    /api/vault/entries/<id>/password       replace the password {password}
PUT    /api/vault/entries/<id>/seed           replace (or clear) the one-time-code key {seed}
DELETE /api/vault/entries/<id>                delete one
DELETE /api/vault/entries                     delete all (this computer's own screen only)
POST   /api/vault/switch                      {on, understood}: the master switch (on: this screen only; off: any device that may act)
POST   /api/vault/switches                    {key, on}: one of the four wider switches (on: this screen only; off: any device that may act)
POST   /api/vault/unlock-all                  turn all four wider switches on at once (this screen only)

Rules: a home-network device (switch "Trust devices on my home network" on) may list, add, replace, lower a level, delete one login and
turn switches off; anything that widens use stays at this computer's own screen (localaccess.STRICT_ALWAYS group 6: switch_on,
switches_on, unlock_all, level_raise, delete_all). A route that carries a secret refuses a home request that did not arrive over TLS.
No route has `remote_ok`, and every name is made by `localaccess.strict("vault", ...)`. No route accepts a secret in a query string and
none returns one: the row type has no such field. Nothing here is in the state snapshot or on the event bus. While desktop control is
on, nothing here works that changes anything (M8). Every vault_admin audit row carries `via` ("screen" or "home")."""

from __future__ import annotations

import json

from .. import vault
from ..textclip import clip as _textclip
from . import console_link
from .store import ApiError

TLS_ONLY = "Saved passwords can be sent from another device only over a secure (https) connection."
ACTIVITY_MAX = 200
_TAIL_BYTES = 4_000_000


def _audit(app, what: str, args: dict, verdict: str = "allow", via: str = "screen") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"local_only_vault_{what}" if verdict == "deny" else f"vault_admin_{what}",
                                                  {**args, "via": via}, verdict=verdict, auto_allowed=False, confirmed=verdict == "allow")
    except Exception:  # noqa: BLE001
        pass


def _local(app, what: str, args: dict | None = None, desktop: bool = True) -> str:
    """Who may do `what` (`localaccess.require_local`); returns "screen" or "home". A refusal is audited with via "remote"."""
    from . import localaccess
    via = localaccess.require_local(app, localaccess.strict("vault", what), args or {},
                                    audit=lambda a, n, ar, verdict="deny", reason="": _audit(a, n, ar, verdict, "remote"))
    if desktop and vault.desktop_control_active():
        raise ApiError(409, "Saved logins cannot be changed while desktop control is on. Turn it off first.")
    return via


def _secret_over_tls(app, what: str, via: str, args: dict) -> None:
    """A home device may send a password only over TLS (a request at this computer's own screen never travels the network)."""
    if via == "home" and not console_link.request_is_tls(None, app):
        _audit(app, what, {**args, "why": "not https"}, "deny", via)
        raise ApiError(403, TLS_ONLY)


def _body(req) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def _must_be_on(app) -> None:
    if not vault.enabled(app.home):
        raise ApiError(409, "Saved logins are switched off. Turn them on first.")


def _run(app, what: str, audit_args: dict, fn, *, via: str = "screen"):
    """The write path: on, then `fn`; a plain-words problem (ValueError) is a 400. The audit row never holds a secret."""
    _must_be_on(app)
    try:
        out = fn()
    except ValueError as exc:
        _audit(app, what, {"why": str(exc)[:80], **audit_args}, "deny", via)
        raise ApiError(400, str(exc)) from None
    _audit(app, what, audit_args, "allow", via)
    return 200, out


def _notify_level(app, entry, use: str) -> None:
    """A level changed from a home device: one notice with the login's handle and the new level, nothing else."""
    try:
        from .notify_api import notifier
        title = f"Saved login changed from another device. {entry.handle()}: {vault.LEVEL_LABELS.get(use, use)}"
        notifier(app).vault_needs_ok(title, "")  # the public notice method (kind run_needs_you); no chat id, handle and level label only
    except Exception:  # noqa: BLE001
        pass


def _switch_rows(app) -> list:
    states = vault.switches(app.home)
    return [{"key": k, "label": vault.SWITCHES[k][0], "risk": vault.SWITCHES[k][1], "on": bool(states.get(k))} for k in vault.SWITCH_KEYS]


def get_status(app, req):
    via = _local(app, "status", desktop=False)
    return 200, {"available": vault.available(), "enabled": vault.enabled(app.home), "desktop_control": vault.desktop_control_active(),
                 "via": via, "tls": via == "screen" or console_link.request_is_tls(None, app),
                 "switches": _switch_rows(app),
                 "levels": [{"id": k, "label": vault.LEVEL_LABELS[k]} for k in vault.LEVELS], "act_label": vault.ACT_LABEL}


def get_entries(app, req):
    _local(app, "list")
    if not vault.enabled(app.home):
        return 200, {"entries": [], "enabled": False}
    return 200, {"entries": [e.row() for e in vault.list_entries(fresh=True)], "enabled": True}


def _tail_lines(path, nbytes: int) -> list:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - nbytes))
            data = fh.read()
    except OSError:
        return []
    lines = data.decode("utf-8", "replace").splitlines()
    return lines[1:] if size > nbytes and lines else lines


def _short(v: object, n: int = 80) -> str:
    return _textclip(str(v if v is not None else ""), n, marker="", collapse_ws=True)


def activity_rows(app, limit: int) -> list:
    """The last `limit` vault_* audit rows, newest first, as plain fields. Only whitelisted fields leave this function, each cut short."""
    from ..config import audit_log_path
    out: list = []
    for line in reversed(_tail_lines(audit_log_path(app.home), _TAIL_BYTES)):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        tool = str(row.get("tool", "")) if isinstance(row, dict) else ""
        if not tool.startswith("vault_"):
            continue
        a = row.get("args") if isinstance(row.get("args"), dict) else {}
        out.append({"time": _short(row.get("ts"), 40), "kind": tool[:60], "login": _short(a.get("login")),
                    "decision": _short(a.get("decision") or row.get("verdict"), 40), "path": _short(a.get("path"), 20),
                    "level": _short(a.get("level"), 20), "asked": _short(a.get("asked"), 20),
                    "run_kind": _short(a.get("run_kind") or a.get("context"), 20), "via": _short(a.get("via"), 10)})
        if len(out) >= limit:
            break
    return out


def get_activity(app, req):
    _local(app, "activity", desktop=False)
    try:
        limit = int((req.query or {}).get("limit", "50"))
    except (TypeError, ValueError):
        limit = 50
    return 200, {"rows": activity_rows(app, max(1, min(limit, ACTIVITY_MAX)))}


def post_preview(app, req):
    _local(app, "preview")
    origin, err = vault.normalize_origin(_body(req).get("address"))
    return 200, {"ok": not err, "origin": origin, "error": err}


def _level_args(b: dict) -> tuple:
    use, act = b.get("use"), b.get("act_unattended")
    if use is not None and use not in vault.LEVELS:
        raise ApiError(400, "Choose how Trigami may use this login.")
    if act is not None and not isinstance(act, bool):
        raise ApiError(400, "act_unattended must be true or false.")
    return use, act


def post_add(app, req):
    b = _body(req)
    use, act = _level_args(b)
    use = use or "ask"
    origin, err = vault.normalize_origin(b.get("address"))
    audit_args = {"address": origin or "(not valid)", "label": str(b.get("label") or "")[:40], "level": use}
    via = _local(app, "add", audit_args)
    _secret_over_tls(app, "add", via, audit_args)
    if use != "ask" or act:  # a new login that starts above "ask" widens use: this screen only
        via = _local(app, "level_raise", audit_args)

    def add():
        return {"entry": vault.add_entry(str(b.get("address") or ""), b.get("username"), b.get("password"), str(b.get("label") or ""),
                                         str(b.get("seed") or ""), use, act is True).row()}
    return _run(app, "add", audit_args, add, via=via)


def put_entry(app, req, eid):
    b = _body(req)
    kw = {k: b[k] for k in ("username", "label", "always") if k in b}
    if "always" in kw and not isinstance(kw["always"], bool):
        raise ApiError(400, "always must be true or false.")
    use, act = _level_args(b)
    if use is None and "always" in kw:
        use = "present" if kw["always"] else "ask"
    ent = vault.read_meta(eid) if _is_id(eid) else None
    raising = bool(ent and ent.ok and vault.is_raise(ent, use, act))
    audit_args = {"id": eid, **{k: v for k, v in kw.items() if k != "username"}}
    if ent:
        audit_args["login"] = ent.handle()
    if use is not None:
        audit_args["level"] = use
    if act is not None:
        audit_args["act_unattended"] = act
    if raising:
        via = _local(app, "level_raise", audit_args)
    else:
        via = _local(app, "change", audit_args)
    if use is not None:
        kw["use"] = use
        kw.pop("always", None)
    if act is not None:
        kw["act_unattended"] = act

    def go():
        out = vault.update_entry(eid, **kw)
        if via == "home" and ent and (out.use != ent.use or out.act_unattended != ent.act_unattended):
            _notify_level(app, out, out.use)
        return {"entry": out.row()}
    return _run(app, "change", audit_args, go, via=via)


def _is_id(eid: str) -> bool:
    return len(eid) == 16 and all(c in "0123456789abcdef" for c in eid)


def put_password(app, req, eid):
    pw = _body(req).get("password")
    via = _local(app, "replace_password", {"id": eid})
    _secret_over_tls(app, "replace_password", via, {"id": eid})
    return _run(app, "replace_password", {"id": eid}, lambda: {"entry": vault.update_entry(eid, password=pw).row()}, via=via)


def put_seed(app, req, eid):
    seed = _body(req).get("seed")
    via = _local(app, "replace_seed", {"id": eid})
    _secret_over_tls(app, "replace_seed", via, {"id": eid})
    return _run(app, "replace_seed", {"id": eid}, lambda: {"entry": vault.update_entry(eid, seed=str(seed or "")).row()}, via=via)


def delete_entry(app, req, eid):
    via = _local(app, "delete", {"id": eid})

    def go():
        if not vault.delete_entry(eid):
            raise ValueError("It could not be removed completely. Open Windows Credential Manager and remove the Trigami vault entries there.")
        return {"ok": True}
    return _run(app, "delete", {"id": eid}, go, via=via)


def delete_all(app, req):
    via = _local(app, "delete_all", {})

    def go():
        n, ok = vault.delete_all()
        if not ok:
            raise ValueError("Some saved logins could not be removed. Open Windows Credential Manager and remove the Trigami vault entries there.")
        return {"ok": True, "removed": n}
    return _run(app, "delete_all", {}, go, via=via)


def post_switch(app, req):
    b = _body(req)
    if not isinstance(b.get("on"), bool):
        raise ApiError(400, "on must be true or false.")
    on = b["on"]
    # literal names, so the pinned-set test can see every call site; turning it off always works
    via = _local(app, "switch_on", {"on": on}) if on else _local(app, "switch_off", {"on": on}, desktop=False)
    if on:
        if not vault.available():
            raise ApiError(409, "Saved logins need Windows Credential Manager, which this computer does not have.")
        if b.get("understood") is not True:
            raise ApiError(400, "Read the notice on the screen and tick that you understand it before turning saved logins on.")
    now = vault.set_enabled(app.home, on)
    if on and not now:
        raise ApiError(409, "Saved logins could not be turned on (the setting did not hold).")
    _audit(app, "switch", {"on": now}, "allow", via)
    return 200, {"enabled": now}


def post_switches(app, req):
    b = _body(req)
    key, on = b.get("key"), b.get("on")
    if key not in vault.SWITCH_KEYS:
        raise ApiError(400, "That saved-login setting does not exist.")
    if not isinstance(on, bool):
        raise ApiError(400, "on must be true or false.")
    via = _local(app, "switches_on", {"key": key, "on": on}) if on else _local(app, "switches_off", {"key": key, "on": on}, desktop=False)
    if on and not vault.available():
        raise ApiError(409, "Saved logins need Windows Credential Manager, which this computer does not have.")
    now = vault.set_switch(app.home, key, on)
    if on and not now:
        raise ApiError(409, "That setting could not be turned on (the setting did not hold).")
    _audit(app, "switches", {"key": key, "on": now}, "allow", via)
    return 200, {"key": key, "on": now, "switches": _switch_rows(app)}


def post_unlock_all(app, req):
    via = _local(app, "unlock_all", {})
    if not vault.available():
        raise ApiError(409, "Saved logins need Windows Credential Manager, which this computer does not have.")
    keys = vault.unlock_all(app.home)
    for k in vault.SWITCH_KEYS:
        if k in keys:
            _audit(app, "unlock_all", {"key": k}, "allow", via)
        else:
            _audit(app, "unlock_all", {"key": k, "why": "the setting did not hold"}, "deny", via)
    if not keys:
        raise ApiError(409, "None of the settings could be turned on (the settings did not hold).")
    return 200, {"set": list(keys), "switches": _switch_rows(app)}


ROUTES = [
    ("GET", r"/api/vault/status", get_status),
    ("GET", r"/api/vault/entries", get_entries),
    ("GET", r"/api/vault/activity", get_activity),
    ("POST", r"/api/vault/preview", post_preview),
    ("POST", r"/api/vault/entries", post_add),
    ("PUT", r"/api/vault/entries/([^/]+)", put_entry, ("takes_name",)),
    ("PUT", r"/api/vault/entries/([^/]+)/password", put_password, ("takes_name",)),
    ("PUT", r"/api/vault/entries/([^/]+)/seed", put_seed, ("takes_name",)),
    ("DELETE", r"/api/vault/entries/([^/]+)", delete_entry, ("takes_name",)),
    ("DELETE", r"/api/vault/entries", delete_all),
    ("POST", r"/api/vault/switch", post_switch),
    ("POST", r"/api/vault/switches", post_switches),
    ("POST", r"/api/vault/unlock-all", post_unlock_all),
]
