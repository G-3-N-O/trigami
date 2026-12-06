"""GUI routes for the fallback model (Settings -> Models). Nothing here sends a prompt to any model.
Turning fallback on, accepting a sign-in notice and adding a preset are things only this computer's own
window may do. The checks run the program's own status command and nothing else."""

from __future__ import annotations

import os
import re
import webbrowser
from pathlib import Path

from .. import apispend
from ..cli import clean
from ..config import ConfigError, save_api_monthly_dollars
from ..fallback import DEFAULT_CAP, DayCounter, FallbackConfig, FallbackError, load_config, save_config
from ..providers import chatgpt as _chatgpt
from ..providers import keystore
from ..providers.base import ProviderError
from ..providers.chatgpt_auth import USAGE_URL, AuthError
from ..providers.cli import NOTICE, cli_status
from ..providers.presets import LOCAL_SERVERS, PRESETS, preset
from ..registry import CLI_PROTOCOLS, default_registry_path
from . import mainmodel as _mainmodel
from .mcp_api import _local_only
from .store import ApiError, read_raw_registry, write_registry


def _auth(app):
    return _chatgpt.default_auth(app.home)


def _audit_signin(app, what: str, args: dict, *, verdict: str = "allow") -> None:
    """One audit entry per sign-in action: fixed words only (never an email, a code or a token)."""
    from ..audit import AuditLog
    from ..config import audit_log_path
    try:
        AuditLog(audit_log_path(app.home)).record(what, args, verdict=verdict, auto_allowed=False, confirmed=True)
    except Exception:
        pass


def _chatgpt_view(app) -> dict:
    """The sign-in state for the panel. Never a token, a code or an authorization URL."""
    auth = _auth(app)
    why = auth.unavailable()
    att = getattr(app, "chatgpt_attempt", None)
    accounts = [] if why else auth.accounts()
    out = {"available": not why, "reason": why, "accounts": accounts, "usage_url": USAGE_URL,
           "attempt": {"status": att.status, "message": att.message} if att is not None
           else {"status": "idle", "message": ""}}
    act = next((a for a in accounts if a["active"]), None)
    out["plan_enabled"] = bool(act and act["plan_enabled"])
    out["welcome"] = bool(act and act["plan_enabled"] and not act["welcomed"])
    return out


def _view(app) -> dict:
    cfg = load_config(app.home)
    reg, _err, _path = app.registry()
    presets = []
    for p in PRESETS:
        v = {k: p[k] for k in ("id", "label", "kind") if k in p}
        v["entry_name"] = p.get("entry_name", "")
        v["added"] = bool(p.get("entry_name")) and p["entry_name"] in reg
        v["is_main"] = bool(p.get("entry_name")) and p["entry_name"] == app.model  # build 69: shown so the screen can say so
        if p["kind"] == "api":
            v["env"] = p["env"]
            v["key_present"] = bool(os.environ.get(p["env"]))  # the environment variable is set
            v["key_saved"] = keystore.has(p["env"])  # a key was pasted here (never returned)
            v["steps"] = p["steps"]
            v["note"] = p.get("note", "")
            if p.get("notice"):  # build 69: "This sends your task to a cloud service." on the added cloud presets
                v["notice"] = p["notice"]
        elif p["kind"] == "cli":
            v["notice"] = NOTICE[p["entry"]["protocol"]]
        elif p["kind"] == "signin":
            v["notice"] = p["notice"]
            v["chatgpt"] = _chatgpt_view(app)
        else:
            v["reason"] = p["reason"]
        presets.append(v)
    # build 69 (C2): servers on this computer or network (LM Studio, vLLM) as "add a model" starting points; no key, read only
    local = [{"id": s["id"], "label": s["label"], "entry_name": s["entry_name"], "entry": dict(s["entry"]), "note": s["note"],
              "added": s["entry_name"] in reg} for s in LOCAL_SERVERS]
    return {"config": cfg.to_dict(), "used_today": DayCounter(app.home).used(), "presets": presets, "local_servers": local,
            "models": list(reg), "key_store": keystore.store() is not None, "api_spend": apispend.view(app.home)}


def get_fallback(app, req):
    return 200, _view(app)


def get_api_spend(app, req):
    return 200, apispend.view(app.home)


def put_api_spend(app, req, body):
    """The monthly cap on Claude API calls (`api_monthly_dollars` in the global config.toml). 0 means none."""
    _local_only(app, "api_monthly_cap", {})
    if not isinstance(body, dict) or "cap" not in body:
        raise ApiError(400, "send {cap: dollars}")
    try:
        save_api_monthly_dollars(body["cap"], app.home)
    except ConfigError as exc:
        raise ApiError(400, clean(exc)) from None
    app.bus.publish("settings_changed", {"section": "fallback"})
    return 200, apispend.view(app.home)


def put_fallback(app, req, body):
    _local_only(app, "fallback_settings", {})
    reg, _err, _path = app.registry()
    try:
        cfg = FallbackConfig.from_dict({**load_config(app.home).to_dict(), **body})
    except FallbackError as exc:
        raise ApiError(400, clean(exc)) from None
    if cfg.model:
        entry = reg.get(cfg.model)
        if entry is None:
            raise ApiError(400, "pick a model from your list")
        if entry.protocol in CLI_PROTOCOLS and not entry.terms_ok:
            raise ApiError(400, "accept the sign-in notice for that model first")
        if entry.protocol == "chatgpt" and not _chatgpt_view(app)["plan_enabled"]:
            raise ApiError(400, "sign in with ChatGPT (with plan use enabled) before using it as the fallback")
    save_config(app.home, cfg)
    app.bus.publish("settings_changed", {"section": "fallback"})
    return 200, _view(app)


def _add_preset_entry(app, p: dict, body: dict, *, must_be_new: bool) -> str:
    """Write the preset's registry entry after the same gates the Add button always had. Returns "created",
    "exists" (already there, standard) or "reset" (already there with a different protocol, address or key
    variable: those three go back to the preset's; the user's model id, timeout and the rest stay). "exists" and
    "reset" are only allowed when `must_be_new` is False."""
    entry = dict(p["entry"])
    if p["kind"] == "signin" and not _chatgpt_view(app)["plan_enabled"]:
        raise ApiError(400, "sign in with ChatGPT first (and allow ChatGPT plan use), then add it")
    if p["kind"] == "cli":
        if body.get("accept") is not True:
            raise ApiError(400, "accept the notice first: " + NOTICE[entry["protocol"]])
        entry["terms_ok"] = True
    path = app.registry_path()
    if path is None:
        path = Path(app.models_arg) if app.models_arg else default_registry_path()
    data = read_raw_registry(path)
    name = p["entry_name"]
    if name in data["models"]:
        if must_be_new:
            raise ApiError(409, "that model is already in your list")
        cur = data["models"][name]
        if not isinstance(cur, dict):
            cur = {}
        keys = ("protocol", "base_url", "api_key_env")
        if all(cur.get(k, "") == entry.get(k, "") for k in keys):
            return "exists"
        data["models"][name] = {**{k: v for k, v in cur.items() if k not in keys},
                                **{k: entry[k] for k in keys if k in entry}}
        write_registry(path, data)
        app.set_registry_path(path)
        app.bus.publish("settings_changed", {"section": "models"})
        return "reset"
    data["models"][name] = entry
    write_registry(path, data)
    app.set_registry_path(path)
    # Build 69 (item 84): an entry the fallback setup adds is a backup. It is marked fallback-only (a side file; models.toml cannot
    # carry the mark, 1.12.3 would refuse the key) and is NEVER made the main model here, even when the list had no main model.
    _mainmodel.mark_fallback_only(app.config, name)
    app.bus.publish("settings_changed", {"section": "models"})
    return "created"


def post_add_preset(app, req, body, pid):
    _local_only(app, "fallback_preset", {"id": pid})
    p = preset(pid)
    if p is None or p["kind"] not in ("api", "cli", "signin"):
        raise ApiError(400, "unknown or unavailable option")
    _add_preset_entry(app, p, body, must_be_new=True)
    return 200, _view(app)


def post_setup(app, req, body, pid):
    """The one-click setup behind a card: add the entry if it is missing, make it the fallback and turn on the
    "stuck" and "not sure" triggers. A first setup also asks before handing over, leaves "down" off and sets the
    daily limit (unlimited for the sign-in routes, 30 for an API key); an existing configuration keeps those."""
    _local_only(app, "fallback_setup", {"id": pid})
    p = preset(pid)
    if p is None or p["kind"] not in ("api", "cli", "signin"):
        raise ApiError(400, "unknown or unavailable option")
    if p["kind"] == "api" and not (os.environ.get(p["env"]) or keystore.has(p["env"])):
        raise ApiError(400, f"paste your key first (or set the environment variable {p['env']} and restart Trigami)")
    added = _add_preset_entry(app, p, body, must_be_new=False)
    cur = load_config(app.home)
    patch = {"model": p["entry_name"], "on_stuck": True, "on_unsure": True}
    prev = None
    if cur.model:
        reg, _err, _path = app.registry()
        prev = reg.get(cur.model)
    prev_is_key = prev is not None and bool(prev.api_key_env)
    if not cur.model:  # first setup: the sign-in routes limit themselves; an API key costs money, so it starts capped
        patch.update(mode="ask", on_down=False, daily_cap=DEFAULT_CAP if p["kind"] == "api" else None)
    elif p["kind"] == "api" and not prev_is_key:  # switching from a sign-in route to a paid key: capped and asking
        patch.update(mode="ask", daily_cap=DEFAULT_CAP)
    try:
        cfg = FallbackConfig.from_dict({**cur.to_dict(), **patch})
    except FallbackError as exc:
        raise ApiError(400, clean(exc)) from None
    save_config(app.home, cfg)
    app.bus.publish("settings_changed", {"section": "fallback"})
    out = _view(app)
    if added == "reset":
        out["reset"] = True
    return 200, out


def _key_env(name: str) -> str:
    """Only the variable names the presets use may hold a pasted key."""
    if name not in {p["env"] for p in PRESETS if p["kind"] == "api"}:
        raise ApiError(400, "unknown key")
    return name


def put_key(app, req, body, name):
    """Save a pasted API key in the OS secret store. The value is never echoed, logged, audited or put in a file."""
    _local_only(app, "fallback_key_save", {"env": str(name)[:64]})
    env = _key_env(name)
    if keystore.store() is None:
        raise ApiError(400, "This computer has no secure place to keep a key, and Trigami never writes a key to a "
                            f"file. Set the environment variable {env} instead (Windows: setx {env} your-key, in a "
                            "terminal), then restart Trigami.")
    key = body.get("key")
    if not isinstance(key, str):
        raise ApiError(400, "paste your key")
    key = key.strip()
    if not 8 <= len(key) <= 512 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in key):
        raise ApiError(400, "that does not look like a key: paste it as one line with no spaces")
    try:
        keystore.put(env, key)
        stored = keystore.get(env) == key
    except Exception:
        stored = False
    if not stored:
        raise ApiError(400, "Trigami could not save the key in this computer's secure store")
    _audit_signin(app, "fallback_key_save", {"env": env})
    app.bus.publish("settings_changed", {"section": "fallback"})
    return 200, _view(app)


def delete_key(app, req, name):
    _local_only(app, "fallback_key_remove", {"env": str(name)[:64]})
    env = _key_env(name)
    try:
        keystore.remove(env)
    except Exception:
        raise ApiError(400, "Trigami could not remove the key from this computer's secure store") from None
    _audit_signin(app, "fallback_key_remove", {"env": env})
    app.bus.publish("settings_changed", {"section": "fallback"})
    return 200, _view(app)


# ---- Claude (my sign-in): the guided setup (build 54) ------------------------------------------------------------
def _claude_flow(app):
    flow = getattr(app, "claude_flow", None)
    if flow is None:
        from ..providers.claude_setup import ClaudeFlow
        flow = app.claude_flow = ClaudeFlow()
    return flow


def post_claude_start(app, req, body):
    """Check Claude Code; install it for this user when `install` is true (the window shows its own yes/no card first);
    start Claude Code's browser sign-in when needed. Poll /api/fallback/claude/status."""
    _local_only(app, "claude_setup", {})
    allow = body.get("install") is True
    flow = _claude_flow(app)
    view = flow.start(allow)
    _audit_signin(app, "claude_setup", {"step": "started", "install_allowed": allow})
    return 200, view


def get_claude_status(app, req):
    return 200, _claude_flow(app).view()


def post_claude_cancel(app, req):
    _local_only(app, "claude_setup", {})
    flow = _claude_flow(app)
    flow.cancel()
    flow.wait(5.0)
    return 200, flow.view()


# ---- the optional full log (build 54) ---------------------------------------------------------------------------
def get_full_log(app, req):
    from .. import fulllog
    on = fulllog.enabled_in(app.home)
    return 200, {"enabled": on, "rows": fulllog.read(app.home, 300),
                 "warning": "This log can contain code and file contents, because a question or a step may quote them. It stays on this computer."}


def delete_full_log(app, req):
    _local_only(app, "full_log_clear", {})
    from .. import fulllog
    fulllog.clear(app.home)
    _audit_signin(app, "full_log_clear", {})
    return 200, {"enabled": fulllog.enabled_in(app.home), "rows": []}


def post_check(app, req, pid):
    # Read-only (is the program installed and signed in?): fine from anywhere the page can be opened.
    p = preset(pid)
    if p is None or p["kind"] != "cli":
        raise ApiError(400, "only the program options can be checked")
    return 200, cli_status(p["entry"]["protocol"])


# ---- Continue with ChatGPT: sign in, sign out, models --------------------------------------------------
def post_chatgpt_start(app, req, body):
    """Open the system browser on OpenAI's sign-in page. `reauth` is a saved account's client id; `enable_plan`
    asks again for the plan permission (only when the user chose that)."""
    _local_only(app, "chatgpt_signin", {})
    att = getattr(app, "chatgpt_attempt", None)
    if att is not None and att.status == "waiting":
        raise ApiError(409, "a ChatGPT sign-in is already waiting for your browser; finish it or cancel it first")
    reauth = body.get("reauth", "")
    if not isinstance(reauth, str) or len(reauth) > 128:
        raise ApiError(400, "reauth must be a saved account")
    try:
        att = _auth(app).new_attempt(reauth=reauth, force_consent=body.get("enable_plan") is True)
        opener = getattr(app, "chatgpt_opener", None) or webbrowser.open
        att.start(opener)
    except AuthError as exc:
        raise ApiError(400, clean(exc)) from None
    app.chatgpt_attempt = att
    _audit_signin(app, "chatgpt_signin", {"step": "browser opened", "again": bool(reauth)})
    return 200, _chatgpt_view(app)


def get_chatgpt_status(app, req):
    att = getattr(app, "chatgpt_attempt", None)
    if att is not None and att.status in ("done", "plan_off", "error") and not getattr(att, "reported", False):
        att.reported = True
        _audit_signin(app, "chatgpt_signin", {"step": att.status},
                      verdict="deny" if att.status == "error" else "allow")
    return 200, _chatgpt_view(app)


def post_chatgpt_cancel(app, req):
    _local_only(app, "chatgpt_signin", {})
    att = getattr(app, "chatgpt_attempt", None)
    if att is not None:
        att.cancel()
        att.wait(3.0)
    return 200, _chatgpt_view(app)


def post_chatgpt_use(app, req, body):
    _local_only(app, "chatgpt_use", {})
    try:
        _auth(app).set_active(str(body.get("client_id", ""))[:128])
    except AuthError as exc:
        raise ApiError(400, clean(exc)) from None
    return 200, _chatgpt_view(app)


def post_chatgpt_welcomed(app, req):
    _local_only(app, "chatgpt_welcome", {})
    auth = _auth(app)
    cid = auth.active_id()
    if cid:
        auth.mark_welcomed(cid)
    return 200, _chatgpt_view(app)


def post_chatgpt_signout(app, req, body):
    _local_only(app, "chatgpt_signout", {})
    auth = _auth(app)
    cid = str(body.get("client_id", ""))[:128]
    try:
        confirmed = auth.sign_out(cid)
        if body.get("forget") is True:
            auth.forget(cid)
    except (AuthError, TimeoutError) as exc:
        raise ApiError(400, clean(exc)) from None
    _audit_signin(app, "chatgpt_signout", {"revoked": confirmed})
    v = _chatgpt_view(app)
    v["revoked"] = confirmed
    v["message"] = ("Signed out and the sign-in was revoked." if confirmed else
                    "Signed out on this computer, but OpenAI did not confirm the revocation. You can disconnect "
                    "Trigami in ChatGPT settings.")
    return 200, v


def _plan_entry_name() -> str:
    return next(p["entry_name"] for p in PRESETS if p["id"] == "chatgpt-signin")


def get_chatgpt_models(app, req):
    """The models the signed-in account may use (a request to OpenAI that sends no conversation)."""
    _local_only(app, "chatgpt_models", {})
    auth = _auth(app)
    try:
        token, _cid = auth.access_token()
        models = _chatgpt.list_models(auth, token)
    except AuthError as exc:
        raise ApiError(400, clean(exc)) from None
    except ProviderError as exc:
        raise ApiError(502, clean(exc)) from None
    reg, _err, _path = app.registry()
    cur = reg.get(_plan_entry_name())
    return 200, {"models": models, "current": cur.model if cur is not None else "default"}


def post_chatgpt_model(app, req, body):
    """Choose which ChatGPT model the added entry uses."""
    _local_only(app, "chatgpt_model", {})
    slug = body.get("slug")
    if not isinstance(slug, str) or not re.fullmatch(r"default|[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}", slug):
        raise ApiError(400, "pick a model from the list")
    path = app.registry_path()
    name = _plan_entry_name()
    data = read_raw_registry(path) if path is not None else {"models": {}}
    if name not in data["models"]:
        raise ApiError(400, "add the ChatGPT model first")
    data["models"][name]["model"] = slug
    write_registry(path, data)
    app.set_registry_path(path)
    app.bus.publish("settings_changed", {"section": "models"})
    return 200, _view(app)
