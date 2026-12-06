"""Routes for the Trigami browser extension (build 51).

Two separate sets, on purpose:

* `/api/ext/*` is what the EXTENSION calls. It is handled in server.py BEFORE the GUI session check and accepts only
  the extension's own device token (`Authorization: Bearer ...`; the pairing call needs the one-time code instead).
  The GUI cookie and the GUI token do nothing here, and the device token does nothing anywhere else.
* `/api/browsers*` is what Settings > Connections calls, with the normal GUI session. Pairing, switching on and removing a
  browser are local-only acts (the PC's own window), like the phone link. Stop works from any signed-in window.

Browsing through a person's own browser is a Pro feature (the same gate as Full browsing). Every pairing, switch and
stop goes to the audit log, and so does each extension event the extension reports (a site it was allowed, a block).
"""

from __future__ import annotations

from .. import extbridge, licensing
from ..cli import clean
from .mcp_api import _local_only
from .store import ApiError

GATE = "browse_full"
EVENT_KINDS = ("site_allowed", "site_denied", "site_removed", "blocked", "started", "stopped", "paused", "resumed")


def hub(app) -> extbridge.ExtHub:
    with app.lock:
        h = getattr(app, "_ext_hub", None)
        if h is None:
            h = extbridge.hub_for(app.home)
            h.audit = lambda kind, args, verdict, reason: _audit(app, kind, args, verdict, reason)
            app._ext_hub = h
        return h


def _audit(app, kind: str, args: dict, verdict: str = "allow", reason: str = "") -> None:
    from ..audit import AuditLog
    from ..config import audit_log_path
    try:
        AuditLog(audit_log_path(app.home)).record(kind, args, verdict=verdict, auto_allowed=False, confirmed=True, reason=reason)
    except Exception:
        pass


def blocked_reason() -> str:
    return "" if licensing.allows(GATE) else (licensing.why_not(GATE) or "Browsing through your own browser is a Pro feature.")


# ---- the extension's own calls -------------------------------------------------------------------------------
import hmac as _hmac
import json as _json
import re as _re

from .. import redact

HDR_DEVICE, HDR_CHALLENGE, HDR_NONCE, HDR_MAC = "X-Trigami-Device", "X-Trigami-Challenge", "X-Trigami-Nonce", "X-Trigami-Mac"
_NONCE = _re.compile(r"[0-9a-f]{16,64}")
_DEVICE = _re.compile(r"[0-9a-f]{1,32}")
_CHALLENGE = _re.compile(r"[A-Za-z0-9_-]{8,64}")
SIGNED = ("poll", "result", "watch", "stop", "event", "unpair", "worker")


# Build 77 (design D.10): nothing here logs /api/ext requests (the ui package never logs); a poll answer that carries a
# vault_fill command and every result body stay out of the full log and the detailed log too.


def _body(obj) -> bytes:
    return _json.dumps(obj, ensure_ascii=True, default=str).encode("utf-8")


def _issue(app, h, dev: str) -> str:
    """A challenge for `dev`. Only a paired browser (or the worker while its key exists) gets one that is remembered; for any other
    id (the unauthenticated `hello` can be asked about anything) a random value is returned and nothing is stored, so nobody can
    grow the pool or tell which ids are paired."""
    known = dev in h.store.browsers() or (dev == extbridge.WORKER_DEVICE and extbridge.worker_key(app.home) is not None)
    return h.challenges.issue(dev, "hello") if known else secrets_token()


def secrets_token() -> str:
    import secrets
    return secrets.token_urlsafe(18)


def device_call(app, method: str, path: str, headers, raw: bytes | None, *, secure: bool = True, local: bool = False) -> tuple[int, bytes, dict]:
    """The `/api/ext/*` routes: (status, body bytes, extra headers). Raises nothing; every refusal is a status.

    * Nothing here accepts the GUI cookie or token, and nothing else accepts what the extension holds.
    * `secure` is False for a request that is neither from this computer nor over HTTPS: refused (a pairing key is never
      to cross a network in plain text, and the proofs are only worth something over a channel nobody can read).
    * POST with Content-Type application/json only; a browser Origin must be this extension's pinned id.
    * Pairing needs the one-time code. Every other call carries a MAC over a single-use challenge (see extbridge) and every
      answer carries a MAC the extension checks before it does anything."""
    def reply(status: int, obj, key: bytes | None = None, device: str = "", cnonce: str = "", sign: bool = False, extra: dict | None = None):
        out = dict(obj) if isinstance(obj, dict) else obj
        if sign and key is not None:
            out["next_challenge"] = h.challenges.issue(device)
        body = _body(out)
        hdrs = dict(extra or {})
        if sign and key is not None:
            hdrs[HDR_MAC] = extbridge.response_mac(key, device, cnonce, status, body)
        return status, body, hdrs

    h = hub(app)
    sub = path[len("/api/ext/"):]
    if method != "POST":
        return reply(405, {"error": "method not allowed"})
    if not secure:
        return reply(403, {"error": "The browser extension may use Trigami only from this computer or over HTTPS."})
    if (headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
        return reply(415, {"error": "send application/json"})
    origin = headers.get("Origin")
    if origin and not extbridge.origin_allowed(origin):
        _audit(app, "browser_ext_refused", {"origin": clean(origin)[:80]}, "deny", "a foreign Origin on /api/ext")
        return reply(403, {"error": "this is not the Trigami extension"})
    try:
        body = _json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError):
        return reply(400, {"error": "body must be JSON"})
    if not isinstance(body, dict):
        body = {}
    why = blocked_reason()
    if why:
        return reply(403, {"error": why})
    if sub == "hello":
        dev = str(body.get("device") or "")
        if not (_DEVICE.fullmatch(dev) or dev == extbridge.WORKER_DEVICE):
            return reply(400, {"error": "bad device"})
        return reply(200, {"challenge": _issue(app, h, dev)})
    if sub == "pair":
        good, armed = h.pairing.consume_armed(body.get("code"))
        if not good:
            _audit(app, "browser_ext_pair", {}, "deny", "wrong, expired or used code")
            return reply(401, {"error": "That code is wrong or has expired. In Trigami open Settings > Connections and set up the browser again."})
        try:
            dev, key = h.store.add(body.get("name") or "Browser", body.get("browser") or "", body.get("version") or "")
        except ValueError as exc:
            return reply(409, {"error": str(exc)})
        _audit(app, "browser_ext_pair", {"browser": clean(body.get("browser"))[:30], "device": dev})
        if armed:   # build 52: the person said yes in the Settings wizard (this very code carried it), so browsers are switched on
            h.store.set_enabled(True)
            h.store.set_default_device(dev)   # and this browser becomes the automatic default for projects nobody set
            _audit(app, "browser_ext_on", {}, "allow", "turned on by the setup wizard when the browser paired")
        app.bus.publish("settings_changed", {"section": "browser"})
        return reply(200, {"device": dev, "key": key, "enabled": h.enabled(), "challenge": h.challenges.issue(dev)})
    if sub not in SIGNED:
        return reply(404, {"error": "not found"})

    # ---- signed calls ----
    dev = headers.get(HDR_DEVICE, "") or ""
    ch = headers.get(HDR_CHALLENGE, "") or ""
    cn = headers.get(HDR_NONCE, "") or ""
    mac = headers.get(HDR_MAC, "") or ""
    fresh = lambda: {"challenge": _issue(app, h, dev if (_DEVICE.fullmatch(dev) or dev == extbridge.WORKER_DEVICE) else "none")}  # noqa: E731
    is_worker = dev == extbridge.WORKER_DEVICE
    if not ((_DEVICE.fullmatch(dev) or is_worker) and _CHALLENGE.fullmatch(ch) and _NONCE.fullmatch(cn) and mac):
        return reply(401, {"error": "this request is not signed", **fresh()})
    key = extbridge.worker_key(app.home) if is_worker else h.store.key_for(dev)
    if key is None:
        return reply(401, {"error": "this browser is not paired with Trigami (or was removed). Pair it again in the extension.", **fresh()})
    want = extbridge.request_mac(key, dev, ch, cn, method, path, raw or b"")
    if not _hmac.compare_digest(want.encode("ascii"), mac.encode("ascii", "replace")):
        _audit(app, "browser_ext_refused", {"device": dev}, "deny", "a request with a wrong proof")
        return reply(401, {"error": "the proof did not match", **fresh()})
    if not h.challenges.consume(dev, ch):
        return reply(401, {"error": "stale challenge", **fresh()})  # a replay, or the app restarted: ask again with the new one

    def done(status, obj):
        return reply(status, obj, key, dev, cn, sign=True)

    if is_worker != (sub == "worker"):
        return done(403, {"error": "that key does not open this door"})  # a browser's key never serves a worker call, nor the reverse
    if sub == "worker":
        if not local:
            return done(403, {"error": "worker browsing is only answered to a program on this computer"})
        from .worker_browse import service
        status, obj = service(app).handle(body)
        return done(status, obj)

    if sub == "poll":
        out = h.poll(dev, body.get("state"), wrap=(key, ch, cn))   # a vault_fill command is encrypted here, under this poll's own key
        return done(200, out)
    if sub == "watch":
        ep = body.get("epoch")
        return done(200, {"epoch": h.wait_epoch(ep if isinstance(ep, int) else -1)})
    if sub == "result":
        if not h.submit_result(dev, body.get("id"), body.get("result")):
            return done(400, {"error": "that is not a command waiting for this browser"})
        return done(200, {"ok": True})
    if sub == "stop":
        h.stop("the extension")
        app.bus.publish("settings_changed", {"section": "browser"})
        return done(200, {"ok": True, "epoch": h.epoch})
    if sub == "event":
        kind = body.get("kind")
        if kind not in EVENT_KINDS:
            return done(400, {"error": "unknown event"})
        _audit(app, "browser_ext_" + kind, {"site": clean(body.get("site"))[:100], "device": dev}, "deny" if kind in ("site_denied", "blocked") else "allow",
               redact.scrub(clean(body.get("note")))[:200])
        return done(200, {"ok": True})
    if sub == "unpair":
        h.forget(dev)
        app.bus.publish("settings_changed", {"section": "browser"})
        return done(200, {"ok": True})
    return done(404, {"error": "not found"})


# ---- Settings > Connections -------------------------------------------------------------------------------------------
def allow_paired_hosts(app) -> None:
    """After a restart, a Tailscale name is a known Host again only once `console_link.address` has run (it adds the name).
    A phone re-pairs after every restart, a paired browser does not, so with any browser paired do it once at launch, in the
    background (it asks the tailscale program, which can take a few seconds)."""
    if not hub(app).store.browsers():
        return
    import threading

    def go() -> None:
        try:
            from . import console_link
            console_link.address(app)
        except Exception:
            pass
    threading.Thread(target=go, name="trigami-ext-hosts", daemon=True).start()


def _addresses(app) -> dict:
    from . import console_link
    port = getattr(app, "port", 0)
    srv = getattr(app, "server", None)
    tls = bool(srv is not None and getattr(srv, "tls", False))
    local = getattr(app, "local_port", 0)
    if local:   # the plain-http listener of this app's own window: the only address a browser extension here can use without a trusted certificate
        same = f"http://127.0.0.1:{local}"
    elif port and not tls:
        same = f"http://127.0.0.1:{port}"
    else:
        same = ""
    out = {"same_pc": same, "network": "", "network_note": "", "network_kind": ""}
    try:
        addr = console_link.address(app)
    except Exception:
        addr = {"base": "", "kind": "none"}
    if addr.get("base"):
        out["network"] = addr["base"]
        out["network_kind"] = addr.get("kind", "")
        out["network_note"] = {"https": "has a certificate every browser trusts", "local-https": "uses this PC's own certificate: trust it in the other browser once, or use Tailscale",
                               "http": "plain http"}.get(addr.get("kind", ""), "")
    return out


EXT_FOLDER_NAME = "browser-extension"


def extension_folder() -> "Path":
    """Where Settings > Connections saves the extension: a stable, visible folder in the user's own Trigami folder, so the browser's
    "Load unpacked" keeps working when the app updates (the app itself runs from a versioned folder that changes)."""
    from pathlib import Path
    return Path.home() / "Trigami" / EXT_FOLDER_NAME


def save_extension(target=None) -> "Path":
    """Write the extension's files (the ones that ship inside the app) into `target`, replacing the ones a former version put
    there. Nothing outside the extension's own file names is touched."""
    from importlib import resources
    from pathlib import Path
    dest = Path(target) if target else extension_folder()
    root = resources.files("trigami").joinpath("browser_ext")
    wanted: dict[str, bytes] = {}

    def walk(node, prefix: str) -> None:
        for child in sorted(node.iterdir(), key=lambda n: n.name):
            if child.is_dir():
                walk(child, prefix + child.name + "/")
            elif child.name.rsplit(".", 1)[-1].lower() in ("js", "json", "html", "css", "png"):
                wanted[prefix + child.name] = child.read_bytes()
    walk(root, "")
    dest.mkdir(parents=True, exist_ok=True)
    for rel, data in wanted.items():
        f = dest.joinpath(*rel.split("/"))
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    return dest


def post_save_extension(app, req):
    _local_only(app, "browser_ext_save", {})
    why = blocked_reason()
    if why:
        raise ApiError(409, why)
    try:
        dest = save_extension()
    except OSError as exc:
        raise ApiError(500, "The extension could not be saved: " + clean(exc)[:200]) from None
    _audit(app, "browser_ext_save", {})
    return 200, {"folder": str(dest)}


def get_browsers(app, req):
    h = hub(app)
    return 200, {"enabled": h.enabled(), "browsers": h.connected(), "pairing_seconds": h.pairing.remaining(),
                 "blocked": blocked_reason(), "addresses": _addresses(app), "extension_folder": str(extension_folder()),
                 "extension_id": extbridge.extension_id(), "store_urls": {k: v for k, v in extbridge.STORE_URLS.items() if v}, "port_warning": getattr(app, "ext_port_warning", "")}


def put_browsers(app, req, body):
    _local_only(app, "browser_ext_switch", {})
    if not isinstance(body.get("enabled"), bool):
        raise ApiError(400, "enabled must be true or false")
    why = blocked_reason()
    if why and body["enabled"]:
        raise ApiError(409, why)
    if body["enabled"] and body.get("confirmed") is not True:
        raise ApiError(400, "turning this on needs confirmed: true (Trigami may then browse in your own, signed-in browser, only in sites you allow)")
    h = hub(app)
    h.store.set_enabled(body["enabled"])
    if not body["enabled"]:
        h.stop("Settings")
    _audit(app, "browser_ext_on" if body["enabled"] else "browser_ext_off", {})
    app.bus.publish("settings_changed", {"section": "browser"})
    return 200, {"enabled": h.enabled()}


def pick_address(addresses: dict, where: str) -> dict:
    """The one address the wizard shows. A browser on this same computer uses the plain-http loopback address (no certificate to
    trust). Otherwise the network address: Tailscale's (a certificate every browser trusts) when there is one, else this PC's LAN
    https address, with a note that the other browser must trust its certificate. {'origin', 'kind', 'note'}; origin '' = none."""
    same, net = addresses.get("same_pc", ""), addresses.get("network", "")
    if where != "other" and same:
        return {"origin": same, "kind": "same_pc", "note": ""}
    if net and addresses.get("network_kind") != "http" and extbridge.address_ok(net):
        trusted = addresses.get("network_kind") == "https"
        return {"origin": net, "kind": "tailscale" if trusted else "lan",
                "note": "" if trusted else "This address uses Trigami's own certificate. The other browser must trust it once, or use Tailscale (Settings > Phone and alerts)."}
    if same and where == "other":
        return {"origin": "", "kind": "none", "note": "To pair a browser on another computer, Trigami needs a network address first: set up Tailscale as in Settings > Phone and alerts."}
    return {"origin": "", "kind": "none", "note": "Trigami has no address a browser can reach yet."}


def post_pair(app, req, body=None):
    """Show a one-time code. `{"turn_on": true, "confirmed": true}` (the setup wizard) arms the code: when it is used, browsers are
    switched on. A plain code never switches anything on. `where` ("same" or "other") picks which address the link carries."""
    body = body if isinstance(body, dict) else {}
    _local_only(app, "browser_ext_pair_start", {})
    why = blocked_reason()
    if why:
        raise ApiError(409, why)
    arm = body.get("turn_on") is True
    if arm and body.get("confirmed") is not True:
        raise ApiError(400, "turning browsers on needs confirmed: true (Trigami may then browse in your own, signed-in browser, only in sites you allow)")
    where = "other" if body.get("where") == "other" else "same"
    addresses = _addresses(app)
    pick = pick_address(addresses, where)
    code, ttl = hub(app).pairing.create(armed=arm)
    shown = code[:4] + "-" + code[4:]
    _audit(app, "browser_ext_pair_start", {"wizard": arm, "where": where})
    return 200, {"code": shown, "expires_in": int(ttl), "addresses": addresses, "address": pick["origin"], "address_kind": pick["kind"],
                 "address_note": pick["note"], "link": extbridge.make_pairing_link(pick["origin"], shown) if pick["origin"] else "",
                 "turn_on": arm}


def get_status(app, req):
    """Cheap, for the wizard to watch (no address lookup, which can take seconds): which browsers are paired, and whether browsers are on."""
    h = hub(app)
    return 200, {"enabled": h.enabled(), "browsers": h.connected(), "pairing_seconds": h.pairing.remaining()}


def delete_pair(app, req):
    _local_only(app, "browser_ext_pair_cancel", {})
    hub(app).pairing.cancel()
    return 200, {"ok": True}


def post_stop(app, req):
    hub(app).stop("Settings")
    app.bus.publish("settings_changed", {"section": "browser"})
    return 200, {"ok": True}


def delete_browser(app, req, dev):
    # Removing a browser makes things safer, so a remote window may do it too (review M4); pairing and switching on stay on the PC.
    if not extbridge.choice_id("ext:" + dev) or not hub(app).forget(dev):
        raise ApiError(404, "no such browser")
    app.bus.publish("settings_changed", {"section": "browser"})
    return 200, {"ok": True}
