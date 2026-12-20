"""GUI routes for network machines (ARCHITECTURE 1.21). The settings server is the only writer of
hosts.json. Anything that gives the model more reach (a new machine, a new sign-in, read-write,
allow-without-asking, restart allowed, a wider folder list, accepting a fingerprint, turning a
machine on, storing a password) needs the GUI's own computer, like MCP approval (1.25); making a
machine safer is allowed from anywhere. Every change goes to the audit log. A password is accepted
once, written to the OS secret store and never returned."""

from __future__ import annotations

import threading

from ..cli import clean
from .localonly import PHONE_GOTO, PHONE_HINT
from .store import ApiError


def manager(app):
    with app.lock:
        if getattr(app, "_remote", None) is None:
            from ..remote.manager import RemoteManager
            from ..remote.secrets import LazySecrets
            secrets = LazySecrets(app.home)
            app._remote = RemoteManager(app.home, secrets)
        return app._remote


def _audit(app, what: str, args: dict, *, verdict: str = "allow", confirmed: bool = False, reason: str = "") -> None:
    from ..audit import AuditLog
    from ..config import audit_log_path
    AuditLog(audit_log_path(app.home)).record(f"remote_{what}", args, verdict=verdict, auto_allowed=False,
                                              confirmed=confirmed, reason=reason)


def _local_only(app, what: str, args: dict) -> None:
    from . import localaccess  # per request: this computer's own screen is local whatever the bind address (strict, never home-network)
    localaccess.require_local(app, localaccess.strict("remote", what), args, audit=_audit)


def _is_remote_request(app) -> bool:
    """Physical: this request did not come from a browser on this computer. Home-network trust never changes it (build 67, ruling 2)."""
    from . import localaccess
    return localaccess.physically_remote(app)


ENABLE_APPROVAL_S = 120.0  # how long the phone has to answer; unanswered means it stays off
_enable_lock = threading.Lock()
_enable_waiting: set[str] = set()


def _approve_from_phone(app, mgr, host) -> None:
    """Item 3: turning a machine ON from another device. Needs the setting (switched on from this computer's own screen),
    a connected phone, and one tap on that phone. Any other way of answering the card counts as no."""
    from ..remote.store import read_settings
    name = host.name
    args = {"host": name}
    if not read_settings(app.home)["allow_remote_enable"]:
        _audit(app, "enable", args, verdict="deny", reason="refused over a remote GUI: turning machines on from other devices is off")
        from .localonly import refusal_message
        raise ApiError(403, refusal_message(app))
    from .phone_api import bridge
    ph = bridge(app)
    if not ph.active() or ph.blocked_reason():
        _audit(app, "enable", args, verdict="deny", reason="no connected phone to approve")
        raise ApiError(409, PHONE_HINT + " Turning a machine on from another device needs a tap on your phone.", PHONE_GOTO)
    with _enable_lock:
        if name in _enable_waiting:
            raise ApiError(409, "A request to turn this machine on is already waiting for your phone.")
        _enable_waiting.add(name)
    try:
        _audit(app, "enable_request", args, reason="asked the phone")
        who = f"{host.account}@{host.address}:{host.port}"
        level = "Administrator" if host.require_admin else "Read and write" if host.access == "rw" else "Read only"
        scope = "whole computer" if host.whole_machine else "selected folders"
        commands = ("Commands blocked." if host.whole_machine and host.access == "ro"
                    else "Commands follow separate approval rules.")
        ok = app.broker.ask_phone_only(
            "remote-enable", "turn_on_machine", f"{level} / {scope}. Turn on {name} ({who})? {commands}",
            "Someone asked from another device (not this computer) to turn this machine on. Approve only if it was you.",
            "remote.enable_device", name, ENABLE_APPROVAL_S)
    finally:
        with _enable_lock:
            _enable_waiting.discard(name)
    if not ok:
        _audit(app, "enable", args, verdict="deny", reason="the phone did not approve (denied, no answer or timed out)")
        raise ApiError(403, "Your phone did not approve it, so the machine stays off.")
    # the world may have changed while waiting
    now = mgr.store.get(name)
    if now != host or not read_settings(app.home)["allow_remote_enable"]:
        _audit(app, "enable", args, verdict="deny", reason="the machine or the setting changed while waiting")
        raise ApiError(409, "The machine or the setting changed while waiting. Try again.")


def get_settings(app, req):
    from ..remote.store import read_settings
    return 200, read_settings(app.home)


def put_settings(app, req, body):
    from ..remote.store import read_settings, write_settings
    if not isinstance(body, dict) or not isinstance(body.get("allow_remote_enable"), bool):
        raise ApiError(400, "allow_remote_enable must be true or false")
    on = body["allow_remote_enable"]
    if on:
        _local_only(app, "setting", {"allow_remote_enable": True})  # giving more reach: this computer's own screen only
    out = write_settings(app.home, on) if on != read_settings(app.home)["allow_remote_enable"] else read_settings(app.home)
    _audit(app, "setting", {"allow_remote_enable": on})
    return 200, out


def post_setup(app, req, body):
    """Item 2: the Set up a machine helper. Makes the key, saves the machine (off, no fingerprint) and returns the command."""
    from ..remote import setup as _setup
    from ..remote.store import RemoteConfigError
    _local_only(app, "setup", {"host": str(body.get("name", ""))[:40] if isinstance(body, dict) else ""})
    mgr = manager(app)
    try:
        host, info = _setup.run_setup(mgr, body)
    except RemoteConfigError as exc:
        raise _err(exc) from None
    except Exception as exc:  # ssh-keygen missing and the like
        raise ApiError(400, clean(exc)) from None
    _audit(app, "setup", {"host": host.name, "account": host.account, "access": host.access,
                          "whole_machine": host.whole_machine, "require_admin": host.require_admin})
    info["host"] = _view(mgr, host)
    return 200, info


def _err(exc) -> ApiError:
    return ApiError(400, clean(exc))


def _view(mgr, h) -> dict:
    out = h.public()
    out["has_password"] = mgr.has_password(h.name) if h.auth == "password" else False
    out["jobs"] = mgr.jobs(h.name)  # background jobs the assistant started on it (build 61): id, command, started
    out["scratch"] = mgr.scratch_list(h.name).get(h.name, [])  # files the assistant wrote there and left (item 7e): id, kind, path, size, when
    return out


def _tightening(old, fields: dict) -> bool:
    """True when this change can only make the machine safer (so it is allowed from anywhere)."""
    if old is None:
        return False
    for k in ("address", "port", "account", "auth", "key_path", "os"):
        if k in fields and fields[k] != getattr(old, k):
            return False
    # Leaving whole-computer read-only restores the legacy command approval path.
    if old.whole_machine and old.access == "ro" and fields.get("whole_machine") is False:
        return False
    # Changing the verification requirement in either direction needs the local owner.
    if fields.get("require_admin", old.require_admin) != old.require_admin:
        return False
    if fields.get("whole_machine") is True and not old.whole_machine:
        return False
    if "access" in fields and fields["access"] == "rw" and old.access != "rw":
        return False
    if "confirm" in fields and fields["confirm"] == "allow" and old.confirm != "allow":
        return False
    if "reboot_allowed" in fields and fields["reboot_allowed"] is True and not old.reboot_allowed:
        return False
    if "roots" in fields:
        if not isinstance(fields["roots"], list):
            return False
        from ..remote.rules import normalize_path
        new = {normalize_path(r, old.windows)[0] for r in fields["roots"]}
        if not new <= set(old.roots):
            return False
    return True


def get_remote(app, req):
    mgr = manager(app)
    from ..remote.store import RemoteConfigError
    try:
        hosts = list(mgr.store.hosts().values())
    except RemoteConfigError as exc:
        return 200, {"hosts": [], "error": clean(exc)}
    return 200, {"hosts": [_view(mgr, h) for h in hosts]}


def put_host(app, req, body, name):
    from ..remote.store import RemoteConfigError
    if not isinstance(body, dict):
        raise ApiError(400, "settings must be an object")
    mgr = manager(app)
    old = mgr.store.get(name)
    if not _tightening(old, body):
        _local_only(app, "host", {"host": name})
    try:
        h = mgr.store.put(name, body)
    except RemoteConfigError as exc:
        raise _err(exc) from None
    if old is not None and (h.address, h.port) != (old.address, old.port):
        try:
            mgr.transport.known_hosts_path(name).unlink()
        except OSError:
            pass
    _audit(app, "host", {"host": name, "address": h.address, "port": h.port, "account": h.account, "auth": h.auth,
                         "access": h.access, "confirm": h.confirm, "reboot_allowed": h.reboot_allowed,
                         "whole_machine": h.whole_machine, "require_admin": h.require_admin,
                         "roots": ",".join(h.roots)})
    return 200, _view(mgr, h)


def delete_host(app, req, name):
    mgr = manager(app)
    if mgr.store.get(name) is None:
        raise ApiError(404, "no such machine")
    old = mgr.store.get(name)
    mgr.store.remove(name)
    mgr.scratch.forget_host(name)
    from . import wisdom_api
    wisdom_api.purge(app, "machine", name)  # build 61: its lessons go with it
    if old is not None and old.key_path:
        from ..remote import setup as _setup
        _setup.remove_key(app.home, old.key_path)  # only a key Trigami made itself, inside its own keys folder
    try:
        mgr.secrets.delete(f"remote:password:{name}")
    except Exception:
        pass
    try:
        mgr.transport.known_hosts_path(name).unlink()
    except OSError:
        pass
    _audit(app, "remove", {"host": name})
    return 200, {"ok": True}


def post_test(app, req, body, name):
    """Step 1 (no body) shows the fingerprint. Step 2 sends back `accept` = the fingerprint shown."""
    from ..remote.ssh import SshError
    from ..remote.store import RemoteConfigError
    mgr = manager(app)
    accept = None
    if isinstance(body, dict) and "accept" in body:
        accept = body["accept"]
        if not isinstance(accept, str) or not accept.startswith("SHA256:"):
            raise ApiError(400, "accept must be the fingerprint that was shown")
        _local_only(app, "trust", {"host": name})
    _audit(app, "test", {"host": name, "accept": bool(accept)})
    try:
        res = mgr.test(name, accept)
    except (SshError, RemoteConfigError) as exc:
        if accept:
            _audit(app, "trust", {"host": name}, verdict="deny", reason="login failed")
        raise _err(exc) from None
    if accept and res.get("state") == "ok":
        _audit(app, "trust", {"host": name, "fingerprint": res.get("fingerprint", "")}, confirmed=True)
    res["message"] = clean(res.get("message", ""))
    host = mgr.store.get(name)
    res["host"] = _view(mgr, host) if host else None
    return 200, res


def post_forget(app, req, name):
    from ..remote.store import RemoteConfigError
    mgr = manager(app)
    try:
        h = mgr.forget_pin(name)
    except RemoteConfigError as exc:
        raise _err(exc) from None
    _audit(app, "forget", {"host": name})
    return 200, _view(mgr, h)


def post_enable(app, req, body, name):
    from ..remote.store import RemoteConfigError
    mgr = manager(app)
    target = mgr.store.get(name)
    if target is None:
        raise ApiError(404, "no such machine")
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise ApiError(400, "enabled must be true or false")
    via_phone = False
    if body["enabled"]:
        if _is_remote_request(app):
            _approve_from_phone(app, mgr, target)  # raises unless the setting is on and the paired phone said yes
            via_phone = True
        else:
            _local_only(app, "enable", {"host": name})
    try:
        if body["enabled"] and target.require_admin and target.pin:
            from ..remote.ssh import SshError
            try:
                mgr.verify_admin(target, target.pin, target.os)
            except SshError as exc:
                _audit(app, "enable", {"host": name}, verdict="deny", reason="administrator check failed")
                raise _err(exc) from None
        h = mgr.store.set_enabled(name, body["enabled"], checked=target if body["enabled"] else None)
    except RemoteConfigError as exc:
        raise _err(exc) from None
    _audit(app, "enable", {"host": name, "enabled": body["enabled"]},
           confirmed=via_phone, reason="approved from the phone" if via_phone else "")
    return 200, _view(mgr, h)


def put_password(app, req, body, name):
    mgr = manager(app)
    h = mgr.store.get(name)
    if h is None:
        raise ApiError(404, "no such machine")
    _local_only(app, "password", {"host": name})
    if h.auth != "password":
        raise ApiError(400, "This machine does not sign in with a password.")
    if not isinstance(body, dict) or not isinstance(body.get("value"), str):
        raise ApiError(400, "Give the password as text.")
    value = body["value"]
    if len(value) > 1024 or "\x00" in value or "\n" in value:
        raise ApiError(400, "That password is not usable.")
    try:
        if value:
            mgr.secrets.set(f"remote:password:{name}", value)
        else:
            mgr.secrets.delete(f"remote:password:{name}")
    except Exception:
        raise ApiError(500, "The secret store could not save that password.") from None
    _audit(app, "password", {"host": name, "stored": bool(value)})  # never the value
    return 200, _view(mgr, h)


def get_scratch(app, req):
    """Item 7e: what the assistant wrote on the machines and left there (machine name -> items), and the words for the run card."""
    mgr = manager(app)
    return 200, {"machines": mgr.scratch_list(), "summary": mgr.scratch_summary()}


def post_scratch_remove(app, req, body):
    """Item 7e: remove scratch files the assistant left on a machine. The user's own click on this computer is the confirmation:
    the body must say `confirm: true`, and a remote GUI is refused like every other change that reaches into a machine."""
    if not isinstance(body, dict) or not isinstance(body.get("host"), str) or not isinstance(body.get("ids"), list) \
            or not body["ids"] or not all(isinstance(i, str) for i in body["ids"]):
        raise ApiError(400, "Give the machine name and the list of item ids to remove.")
    name, ids = body["host"], body["ids"][:50]
    _local_only(app, "scratch_remove", {"host": name, "count": len(ids)})
    if body.get("confirm") is not True:
        raise ApiError(400, "Removing files on another machine needs your confirmation.")
    mgr = manager(app)
    if mgr.store.get(name) is None:
        raise ApiError(404, "no such machine")
    results = mgr.scratch_remove(name, ids)
    removed = [r for r in results if r["status"] == "removed"]
    _audit(app, "scratch_remove", {"host": name, "removed": ",".join(r.get("path", "") for r in removed)[:900],
                                   "count": len(results)}, confirmed=True)
    for r in results:
        r["message"] = clean(r.get("message", ""))
    return 200, {"results": results, "machines": mgr.scratch_list()}
