"""GUI routes for MCP connections (ARCHITECTURE 1.25). The settings server is the only writer of
mcp.json. Approving a launch command is a human act: it needs the exact digest the screen showed,
`confirmed: true`, and a GUI that listens only on this computer. Every change goes to the audit log."""

from __future__ import annotations

import json
import shutil
import threading

from ..cli import clean
from .store import ApiError


def manager(app):
    with app.lock:
        if getattr(app, "_mcp", None) is None:
            from ..mcp import McpManager
            from ..mcp.secrets import LazySecrets
            from ..session import effective_root_paths, effective_settings

            def roots():
                ws = app.workspace
                return effective_root_paths(effective_settings(ws, app.home), ws)

            app._mcp = McpManager(app.home, roots, secrets=LazySecrets(app.home))
        return app._mcp


def _audit(app, what: str, args: dict, *, verdict: str = "allow", confirmed: bool = False, reason: str = "") -> None:
    from ..audit import AuditLog
    from ..config import audit_log_path
    AuditLog(audit_log_path(app.home)).record(f"mcp_{what}", args, verdict=verdict, auto_allowed=False,
                                              confirmed=confirmed, reason=reason)


def _local_only(app, what: str, args: dict) -> None:
    """Strict: this computer's own screen only. Decided per request in ui/localaccess.py (a browser on this computer's own screen is
    local even when the GUI listens on a LAN or Tailscale address; a proxy or another machine is not). The name is module-qualified
    (`mcp:<what>`). Since build 73 a signed-in device on the home network counts as this screen when the switch is on, except the names
    in `localaccess.STRICT_ALWAYS`."""
    from . import localaccess
    localaccess.require_local(app, localaccess.strict("mcp", what), args, audit=_audit)


def _err(exc) -> ApiError:
    return ApiError(400, clean(exc))


def _tool_rows(mgr, tools) -> list[dict]:
    allow = mgr.store.allow_map()
    off: dict[str, set] = {}
    for t in tools:
        if t.server not in off:
            off[t.server] = set(mgr.store.disabled_tools(t.server))
    return [{"name": t.full, "tool": t.name, "def_hash": t.def_hash, "description": t.description,
             "always_allow": allow.get(t.full) == t.def_hash, "properties": sorted(t.parameters.get("properties", {}))[:20],
             "enabled": t.name not in off[t.server]}
            for t in tools]


def budget_for(app) -> dict:
    """The tool budget against the selected model's memory (also in the state the chat polls)."""
    from ..mcp.budget import window_of
    reg, _err, _path = app.registry()
    return manager(app).budget(window_of(reg.get(app.model)))


def _server_view(mgr, s) -> dict:
    from ..mcp.store import McpConfigError
    from ..mcp.store import env_account, header_account
    out = {"name": s.name, "transport": s.transport, "command": s.command, "args": list(s.args), "cwd": s.cwd,
           "env_names": list(s.env_names), "url": s.url, "header_names": list(s.header_names), "enabled": s.enabled,
           "plan": None, "plan_error": "", "approved": False, "running": mgr.is_up(s.name), "env": {}, "headers": {},
           "status": mgr.status(s), "fix": None}
    try:
        plan = mgr.plan_for(s)
        out["plan"] = plan.as_dict()
        out["approved"] = bool(s.approved) and s.approved == plan.digest
    except (McpConfigError, OSError) as exc:
        out["plan_error"] = clean(exc)
        out["fix"] = _fix_for(s, out["plan_error"])
    if out["fix"] is None and out["status"]["state"] == "failed":
        out["fix"] = _fix_for(s, out["status"]["reason"])
    for n in s.env_names:  # only whether a value is stored, never the value
        try:
            out["env"][n] = bool(mgr.secrets.get(env_account(s.name, n))) if mgr.secrets is not None else False
        except Exception:
            out["env"][n] = False
    for n in s.header_names:
        try:
            out["headers"][n] = bool(mgr.secrets.get(header_account(s.name, n))) if mgr.secrets is not None else False
        except Exception:
            out["headers"][n] = False
    out["tools"] = _tool_rows(mgr, mgr.listed(s.name))
    return out


RUNNERS = {  # program -> (tool key for the installer, plain name, where to get it by hand)
    "npx": ("node", "Node.js", "https://nodejs.org"), "npx.cmd": ("node", "Node.js", "https://nodejs.org"),
    "node": ("node", "Node.js", "https://nodejs.org"), "uvx": ("uv", "uv", "https://docs.astral.sh/uv/getting-started/installation/"),
    "uv": ("uv", "uv", "https://docs.astral.sh/uv/getting-started/installation/"),
}


def _fix_for(s, reason: str) -> dict | None:
    """When the server's program is npx or uvx and it is not installed, say so plainly and offer the per-user install."""
    prog = (s.command or "").strip().lower().replace("\\", "/").rsplit("/", 1)[-1]
    if prog.endswith(".exe"):
        prog = prog[:-4]
    info = RUNNERS.get(prog) or RUNNERS.get(prog + ".cmd")
    if info is None or "could not find the program" not in reason:
        return None
    tool, label, url = info
    return {"tool": tool, "label": label, "url": url, "can_install": _can_install(tool),
            "text": f"This server needs {label}, which is not installed on this PC."}


def _can_install(tool: str) -> bool:
    import sys
    return sys.platform.startswith("win") and tool in ("node", "uv")


def runner_status(mgr) -> dict:
    from ..mcp.store import search_path
    path = search_path(mgr.roots_fn())
    return {"node": bool(shutil.which("npx", path=path)), "uv": bool(shutil.which("uvx", path=path))}


def get_mcp(app, req):
    mgr = manager(app)
    return 200, {"servers": [_server_view(mgr, s) for s in mgr.store.servers().values()], "budget": budget_for(app)}


MAX_TOOL_LIST = 500


def put_tools(app, req, body, name):
    """Turn tools off for one server (they are then never sent to the model). Names must be tools the server
    listed at the last Test or start. The list replaces the old one; an empty list turns everything back on."""
    from ..mcp.store import McpConfigError
    mgr = manager(app)
    _local_only(app, "tools", {"server": name})
    if mgr.store.get(name) is None:
        raise ApiError(404, "no such server")
    off = body.get("disabled") if isinstance(body, dict) else None
    if (not isinstance(off, list) or len(off) > MAX_TOOL_LIST
            or any(not isinstance(n, str) or not 0 < len(n) <= 200 for n in off)):
        raise ApiError(400, "disabled must be a list of tool names")
    known = {t.name for t in mgr.listed(name)}
    already = set(mgr.store.disabled_tools(name))
    bad = [n for n in off if n not in known and n not in already]  # a name that is already off may be stale: it can be cleared
    if bad:
        raise ApiError(400, "Test the server first, then pick from the tools it listed.")
    try:
        names = mgr.store.set_disabled_tools(name, off)
    except McpConfigError as exc:
        raise _err(exc) from None
    _audit(app, "tools", {"server": name, "off": len(names), "listed": len(known)})  # counts only
    return 200, _server_view(mgr, mgr.store.get(name)) | {"budget": budget_for(app)}


def _has_stored_secret(mgr, s) -> bool:
    """Does this server have any saved env or header value (read only to answer yes or no; never kept or shown)?"""
    from ..mcp.store import env_account, header_account
    accounts = [env_account(s.name, n) for n in s.env_names] + [header_account(s.name, n) for n in s.header_names]
    for acct in accounts:
        try:
            if mgr.secrets is not None and mgr.secrets.get(acct):
                return True
        except Exception:
            return True  # when the secret store cannot be asked, assume one is saved
    return False


def put_server(app, req, body, name):
    from ..mcp.store import McpConfigError
    if not isinstance(body, dict):
        raise ApiError(400, "settings must be an object")
    mgr = manager(app)
    fields = {k: body[k] for k in ("command", "args", "cwd", "env_names", "url", "header_names") if k in body}
    old = mgr.store.get(name)

    def same(k):
        cur = getattr(old, k)
        return old is not None and fields[k] == (list(cur) if isinstance(cur, tuple) else cur)

    if old is None or not all(same(k) for k in fields):
        _local_only(app, "server", {"server": name})
        if old is not None and any(k in fields and not same(k) for k in ("command", "args", "cwd", "url")) and _has_stored_secret(mgr, old):
            # Build 73 review: saved env or header values are sent to what the server runs or connects to, so moving it is this screen only.
            _local_only(app, "server_secret_redirect", {"server": name})
        launch_change = True
    else:
        launch_change = False
    try:
        s = mgr.store.put(name, fields, create_only=body.get("create") is True)
    except McpConfigError as exc:
        raise ApiError(409 if "already exists" in str(exc) else 400, clean(exc)) from None
    if launch_change:
        mgr.forget(name)
        _audit(app, "server", {"server": name, "command": s.command, "args": json.dumps(list(s.args)),
                               "env_names": json.dumps(list(s.env_names)), "url": s.url,
                               "header_names": json.dumps(list(s.header_names))})
    return 200, _server_view(mgr, s)


def delete_server(app, req, name):
    mgr = manager(app)
    s = mgr.store.get(name)
    mgr.forget(name)
    mgr.store.remove(name)
    from ..mcp.store import env_account, header_account
    for acct in ([env_account(name, n) for n in s.env_names] + [header_account(name, n) for n in s.header_names] if s else []):
        try:
            mgr.secrets.delete(acct)
        except Exception:
            pass
    _audit(app, "remove", {"server": name})
    return 200, {"ok": True}


def post_approve(app, req, body, name):
    """The screen shows the program, arguments, folder and variable names, and sends back the digest it showed."""
    from ..mcp.store import McpConfigError
    mgr = manager(app)
    s = mgr.store.get(name)
    if s is None:
        raise ApiError(404, "no such server")
    _local_only(app, "approve", {"server": name})
    if not isinstance(body, dict) or body.get("confirmed") is not True:
        _audit(app, "approve", {"server": name}, verdict="deny", reason="not confirmed")
        raise ApiError(400, "Approving a program to run needs your confirmation.")
    try:
        plan = mgr.plan_for(s)
    except McpConfigError as exc:
        raise _err(exc) from None
    if body.get("digest") != plan.digest:
        _audit(app, "approve", {"server": name}, verdict="deny", reason="command changed since it was shown")
        raise ApiError(409, "The command changed since it was shown. Look at it again before approving.")
    mgr.store.approve(name, plan.digest)
    _audit(app, "approve", {"server": name, "program": plan.argv[0] if plan.argv else "", "url": plan.url,
                            "args": json.dumps(list(plan.argv[1:]))}, confirmed=True)
    return 200, _server_view(mgr, mgr.store.get(name))


def post_enable(app, req, body, name):
    from ..mcp.store import McpConfigError
    mgr = manager(app)
    s = mgr.store.get(name)
    if s is None:
        raise ApiError(404, "no such server")
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise ApiError(400, "enabled must be true or false")
    enabled = body["enabled"]
    if enabled:
        try:
            ok = bool(s.approved) and s.approved == mgr.plan_for(s).digest
        except McpConfigError as exc:
            raise _err(exc) from None
        if not ok:
            raise ApiError(400, "Approve the command before turning this server on.")
    mgr.store.set_enabled(name, enabled)
    if not enabled:
        mgr.stop(name)
    _audit(app, "enable", {"server": name, "enabled": enabled})
    return 200, _server_view(mgr, mgr.store.get(name))


def post_test(app, req, name):
    """Start an approved server just long enough to list its tools."""
    from ..mcp.client import McpError
    from ..mcp.store import McpConfigError
    mgr = manager(app)
    _audit(app, "test", {"server": name})
    try:
        tools, notes = mgr.test(name)
    except (McpError, McpConfigError) as exc:
        raise _err(exc) from None
    return 200, {"ok": True, "notes": [clean(n) for n in notes], "tools": _tool_rows(mgr, tools)}


def put_secret(app, req, body, name):
    mgr = manager(app)
    s = mgr.store.get(name)
    if s is None:
        raise ApiError(404, "no such server")
    _local_only(app, "secret", {"server": name})
    from ..mcp.store import env_account, header_account
    if (not isinstance(body, dict) or body.get("name") not in (*s.env_names, *s.header_names)
            or not isinstance(body.get("value"), str)):
        raise ApiError(400, "Pick one of the variable or header names listed for this server and give it a value.")
    value = body["value"]
    if len(value) > 4096 or any(c in value for c in "\x00\r\n"):
        raise ApiError(400, "That value is not usable.")
    account = header_account(name, body["name"]) if body["name"] in s.header_names else env_account(name, body["name"])
    try:
        if value:
            mgr.secrets.set(account, value)
        else:
            mgr.secrets.delete(account)
    except Exception:
        raise ApiError(500, "The secret store could not save that value.") from None
    _audit(app, "secret", {"server": name, "variable": body["name"], "stored": bool(value)})  # never the value
    mgr._failed.pop(name, None)
    mgr.stop(name)  # a running server restarts with the new value
    return 200, {"ok": True}


def put_allow(app, req, body):
    """Mark one tool 'always allow' (tied to the definition seen now) or revoke it."""
    mgr = manager(app)
    if not isinstance(body, dict) or not isinstance(body.get("tool"), str) or not isinstance(body.get("allow"), bool):
        raise ApiError(400, "tool and allow are required")
    tool = body["tool"]
    if body["allow"]:
        _local_only(app, "allow", {"tool": tool})  # removing the ask gate is a human act in this computer's own window
        known = {t.full: t for srv in mgr.store.servers() for t in mgr.listed(srv)}
        if tool not in known:
            raise ApiError(400, "Test the server first so the tool is listed, then mark it.")
        if body.get("def_hash") != known[tool].def_hash:  # the definition the screen showed must be the current one
            raise ApiError(409, "The tool changed since it was shown. Test the server again and look at it first.")
        mgr.store.set_allow(tool, known[tool].def_hash)
    else:
        mgr.store.set_allow(tool, None)
    _audit(app, "allow", {"tool": tool, "allow": body["allow"]})
    return 200, {"ok": True}


# ---- build 41: catalog, paste, Claude Desktop import, log, runner install -------------------------------

def _store_secrets(mgr, name: str, env: dict, headers: dict) -> None:
    from ..mcp.store import env_account, header_account
    written = []
    try:
        for acct, v in [*((env_account(name, n), v) for n, v in env.items()), *((header_account(name, n), v) for n, v in headers.items())]:
            mgr.secrets.set(acct, v)
            written.append(acct)
    except Exception:
        for acct in written:  # a half-saved set must not stay behind for the next server with this name
            try:
                mgr.secrets.delete(acct)
            except Exception:
                pass
        raise


def _check_new_name(mgr, name: str) -> None:
    if mgr.store.get(name) is not None or name in mgr.store._load()["servers"]:
        raise ApiError(409, f"A tool server named '{name}' already exists. Pick another name, or remove the old one first.")


def get_log(app, req, name):
    mgr = manager(app)
    if mgr.store.get(name) is None:
        raise ApiError(404, "no such server")
    return 200, {"log": mgr.log_text(name), "status": mgr.status(mgr.store.get(name))}


def get_catalog(app, req):
    from ..mcp import catalog
    mgr = manager(app)
    try:
        data = catalog.load_catalog()
    except ValueError as exc:
        raise ApiError(500, "The list of popular servers could not be read: " + clean(exc)) from None
    return 200, {"version": data["version"], "updated": data.get("updated", ""),
                 "servers": [catalog.public_entry(e) for e in data["servers"]],
                 "runners": runner_status(mgr), "can_install": {"node": _can_install("node"), "uv": _can_install("uv")}}


def post_catalog_add(app, req, body):
    """Add a server from the catalog: stays off and unapproved. A missing secret is allowed (the screen says what is missing)."""
    from ..mcp import catalog
    from ..mcp.store import McpConfigError
    mgr = manager(app)
    if not isinstance(body, dict) or not isinstance(body.get("id"), str):
        raise ApiError(400, "pick a server from the list")
    answers = body.get("answers") if isinstance(body.get("answers"), dict) else {}
    answers = {k: v for k, v in answers.items() if isinstance(k, str) and isinstance(v, str)}
    entry = next((e for e in catalog.load_catalog()["servers"] if e["id"] == body["id"]), None)
    if entry is None:
        raise ApiError(404, "that server is not in the list")
    _local_only(app, "server", {"server": body["id"]})
    try:
        built = catalog.build_server(entry, answers, allow_missing_secrets=True)
    except ValueError as exc:
        raise _err(exc) from None
    nm = body.get("name") if isinstance(body.get("name"), str) and body.get("name") else built.name
    _check_new_name(mgr, nm)
    try:
        s = mgr.store.put(nm, built.fields, create_only=True)
    except McpConfigError as exc:
        raise ApiError(409 if "already exists" in str(exc) else 400, clean(exc)) from None
    try:
        _store_secrets(mgr, nm, built.secrets_env, built.secrets_header)
    except Exception:
        mgr.store.remove(nm)
        raise ApiError(500, "The secret store could not save that value, so the server was not added.") from None
    _audit(app, "server", {"server": nm, "from_catalog": entry["id"], "command": s.command, "args": json.dumps(list(s.args)),
                           "url": s.url, "env_names": json.dumps(list(s.env_names)),
                           "header_names": json.dumps(list(s.header_names))})
    view = _server_view(mgr, s)
    return 200, {"server": view, "missing_secrets": [n for n in (*s.env_names, *s.header_names)
                                                      if not (view["env"].get(n) or view["headers"].get(n))]}


def post_parse(app, req, body):
    """Read a pasted snippet. The answer has names and flags only, never a value."""
    from ..mcp import paste
    if not isinstance(body, dict) or not isinstance(body.get("text"), str):
        raise ApiError(400, "paste the snippet as text")
    res = paste.parse_snippet(body["text"])
    taken = set(manager(app).store._load()["servers"])
    cands = []
    for c in res.candidates:
        v = paste.public_view(c)
        if c.name in taken:
            v["warnings"] = [*v["warnings"], f"A tool server named '{c.name}' already exists. Pick another name."]
        cands.append(v)
    return 200, {"candidates": cands, "errors": list(res.errors)}


def _import(app, mgr, res, picks) -> list[dict]:
    from ..mcp import paste
    from ..mcp.store import McpConfigError
    by_key = {c.key: c for c in res.candidates}
    out = []
    for pick in picks:
        key = pick.get("key") if isinstance(pick, dict) else None
        c = by_key.get(key)
        if c is None:
            out.append({"key": str(key)[:80], "ok": False, "error": "That server is no longer in the text."})
            continue
        c = paste.apply_edits(c, pick)
        if c.problems:
            out.append({"key": c.key, "name": c.name, "ok": False, "error": " ".join(c.problems)[:400]})
            continue
        try:
            _check_new_name(mgr, c.name)
            fields = ({"url": c.url, "header_names": list(c.header_names)} if c.transport == "http" else
                      {"command": c.command, "args": list(c.args), "cwd": c.cwd, "env_names": list(c.env_names)})
            s = mgr.store.put(c.name, fields, create_only=True)
        except (ApiError, McpConfigError) as exc:
            out.append({"key": c.key, "name": c.name, "ok": False, "error": clean(exc.message if isinstance(exc, ApiError) else exc)})
            continue
        try:
            _store_secrets(mgr, c.name, c.env_values, c.header_values)
        except Exception:
            mgr.store.remove(c.name)
            out.append({"key": c.key, "name": c.name, "ok": False, "error": "The secret store could not save a value, so this server was not added."})
            continue
        _audit(app, "server", {"server": c.name, "imported": True, "command": s.command, "args": json.dumps(list(s.args)),
                               "url": s.url, "env_names": json.dumps(list(s.env_names)),
                               "header_names": json.dumps(list(s.header_names))})
        view = _server_view(mgr, s)
        out.append({"key": c.key, "name": c.name, "ok": True, "warnings": c.warnings[:6],
                    "missing_secrets": [n for n in (*s.env_names, *s.header_names) if not (view["env"].get(n) or view["headers"].get(n))],
                    "server": view})
    return out


def post_import(app, req, body):
    """Add the servers the user picked from a paste or from Claude Desktop's file. The text is parsed again here (nothing
    secret is kept between requests); secret values go straight to the secret store; every new server stays off and unapproved."""
    from ..mcp import paste
    if not isinstance(body, dict) or not isinstance(body.get("picks"), list) or not 0 < len(body["picks"]) <= 20:
        raise ApiError(400, "pick at least one server to add")
    _local_only(app, "server", {"import": body.get("source")})
    mgr = manager(app)
    if body.get("source") == "claude-desktop":
        path, res = paste.read_claude_desktop()
        if path is None:
            raise ApiError(404, "Claude Desktop's settings file was not found on this computer.")
    elif body.get("source") == "paste" and isinstance(body.get("text"), str):
        res = paste.parse_snippet(body["text"])
    else:
        raise ApiError(400, "say where the servers come from")
    return 200, {"results": _import(app, mgr, res, body["picks"])}


def get_claude_desktop(app, req):
    from ..mcp import paste
    _local_only(app, "import", {"source": "claude-desktop"})
    mgr = manager(app)
    path, res = paste.read_claude_desktop()
    taken = set(mgr.store._load()["servers"])
    cands = []
    for c in res.candidates:
        v = paste.public_view(c)
        if c.name in taken:
            v["warnings"] = [*v["warnings"], f"A tool server named '{c.name}' already exists. Pick another name."]
        cands.append(v)
    return 200, {"found": path is not None, "path": str(path) if path else "", "candidates": cands, "errors": list(res.errors)}


_install_lock = threading.Lock()


def _install_state(app) -> dict:
    return getattr(app, "_mcp_install", None) or {"state": "idle", "tool": "", "lines": [], "message": ""}


def get_install_runner(app, req):
    return 200, _install_state(app)


def post_install_runner(app, req, body):
    """Install Node.js or uv for this user only (build 38a's checked per-user install). A human act: local window, confirmed."""
    from .. import userinstall
    if not isinstance(body, dict) or body.get("tool") not in ("node", "uv"):
        raise ApiError(400, "tool must be node or uv")
    tool = body["tool"]
    _local_only(app, "install", {"tool": tool})
    if body.get("confirmed") is not True:
        raise ApiError(400, "Installing a program needs your confirmation.")
    if not _can_install(tool):
        raise ApiError(400, "Automatic install is for Windows. " + RUNNERS["npx" if tool == "node" else "uvx"][2] + " has the installer for this system.")
    with _install_lock:
        if _install_state(app)["state"] == "running":
            raise ApiError(409, "An install is already running.")
        state = {"state": "running", "tool": tool, "lines": [], "message": ""}
        app._mcp_install = state
    pid = userinstall.NODE_ID if tool == "node" else userinstall.UV_ID

    def work():
        try:
            res = userinstall.install(pid, lambda t: state["lines"].append(clean(t)[:200]) if len(state["lines"]) < 200 else None)
            state["message"] = "Installed. You can add the server again." if res.ok else clean(res.why)[:300]
            state["state"] = "done" if res.ok else "failed"
        except Exception as exc:
            state["message"] = "The install failed (" + type(exc).__name__ + ")."
            state["state"] = "failed"

    threading.Thread(target=work, name="mcp-runner-install", daemon=True).start()
    _audit(app, "install", {"tool": tool}, confirmed=True)
    return 200, state
