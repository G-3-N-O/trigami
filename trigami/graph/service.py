"""The Graph service: settings, the device code sign-in, the tokens and every authenticated call. One per config home (`get`), shared by
the settings page and every session, so a sign-in made on the page is what the next chat's tools use.

Secrets: the refresh token is kept only in the OS secret store (never a file); the access token only in memory. Every token and the
device code is registered with trigami.redact the moment it arrives, so no log, audit line, error or chat can carry it."""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

from . import GraphError
from . import config as C
from .client import Http

DEFAULT_VERIFY = "https://microsoft.com/devicelogin"
VERIFY_HOSTS = ("microsoft.com", "www.microsoft.com", "login.microsoftonline.com", "login.live.com", "aka.ms")
SLOW_DOWN_STEP = 5
MAX_INTERVAL = 30
OAUTH_CODE = re.compile(r"[A-Za-z0-9_.\-]{1,60}")


def _redact_register(*values) -> None:
    try:
        from .. import redact
        for v in values:
            if v:
                redact.register(v)
    except Exception:  # noqa: BLE001
        pass


def _redact_forget(*values) -> None:
    try:
        from .. import redact
        for v in values:
            if v:
                redact.unregister(v)
    except Exception:  # noqa: BLE001
        pass


def _oauth_error(reply) -> str:
    try:
        d = reply.json()
        c = d.get("error") if isinstance(d, dict) else ""
        return c if isinstance(c, str) and OAUTH_CODE.fullmatch(c) else ""
    except Exception:  # noqa: BLE001
        return ""


class GraphService:
    def __init__(self, home, http: Http | None = None, *, clock=time.time, waiter=None):
        self.home = Path(home)
        self.http = http or Http()
        self.clock = clock
        self.waiter = waiter or (lambda ev, secs: ev.wait(secs))
        self._lock = threading.RLock()
        self._access = ""
        self._expires = 0.0
        self._pending: dict | None = None
        self._flow_thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._default_drive = ""
        self._reg_rt = ""             # the stored refresh token already registered with redact (registering is not free)
        self.flow_state = "idle"      # idle | waiting | done | failed | canceled | expired
        self.flow_message = ""

    # ---- stored documents ---------------------------------------------------------------------------------------
    def _vault(self):
        v = C.open_vault(self.home)
        if v is None:
            raise GraphError("This computer has no secure place to keep a Microsoft sign-in (Windows Credential Manager, or the "
                             "system keyring), so Trigami will not connect. Nothing was saved.", "no_secret_store")
        return v

    def secure_store_ok(self) -> bool:
        try:
            return C.open_store(self.home) is not None
        except Exception:  # noqa: BLE001
            return False

    PROBLEM_TEXT = ("The saved Microsoft 365 settings could not be verified (they were changed outside Trigami, or an older copy was put "
                    "back), so they are ignored. Type them and press Save again.")

    def _load(self) -> tuple[C.GraphConfig, str]:
        """(the settings, a problem text). Nothing saved is ("nothing configured", ""). A stored document whose signature does not verify
        (edited, unsigned, an older one put back) is also "nothing configured", with the problem text. One read of the vault."""
        try:
            v = C.open_vault(self.home)
            doc = v.get(C.CONFIG_NAME) if v is not None else None
        except Exception:  # noqa: BLE001
            return C.GraphConfig(), ""
        if doc is None:
            return C.GraphConfig(), ""
        if not C.config_verified(self.home, doc):
            return C.GraphConfig(), self.PROBLEM_TEXT
        return C.GraphConfig.from_doc(doc), ""

    @property
    def cfg(self) -> C.GraphConfig:
        return self._load()[0]

    def _token_doc(self) -> dict | None:
        try:
            v = C.open_vault(self.home)
            d = v.get(C.TOKEN_NAME) if v is not None else None
        except Exception:  # noqa: BLE001
            return None
        rt = d.get("refresh_token") if isinstance(d, dict) else None
        if isinstance(rt, str) and rt and rt != self._reg_rt:
            _redact_register(rt)        # a token loaded from the store (after a restart) is scrubbed from every log from now on
            self._reg_rt = rt
        return d

    @staticmethod
    def _signed_in(d: dict | None) -> bool:
        return bool(d and isinstance(d.get("refresh_token"), str) and d["refresh_token"])

    @property
    def connected(self) -> bool:
        return self._signed_in(self._token_doc())

    @staticmethod
    def _granted_of(d: dict | None) -> set[str]:
        return C.scope_set((d or {}).get("scope"))

    def granted(self) -> set[str]:
        return self._granted_of(self._token_doc())

    @classmethod
    def _missing_of(cls, d: dict | None, cfg: C.GraphConfig) -> list[str]:
        g = cls._granted_of(d)
        # offline_access is not a resource permission and a token answer may not list it; it counts as granted exactly when Microsoft
        # issued a refresh token, which _adopt insists on.
        return [s for s in C.required_scopes(cfg) if s != C.S_OFFLINE and not C.covers(g, s)]

    def missing_scopes(self, cfg: C.GraphConfig | None = None) -> list[str]:
        return self._missing_of(self._token_doc(), cfg or self.cfg)

    def tools_ready(self) -> tuple[bool, C.GraphConfig]:
        """(connected with every scope the settings need, the settings). False means offer no Graph tool at all."""
        cfg, _problem = self._load()
        d = self._token_doc()
        return (bool(cfg.client_id) and self._signed_in(d) and not self._missing_of(d, cfg)), cfg

    # ---- settings -----------------------------------------------------------------------------------------------
    def save_settings(self, doc: dict) -> dict:
        with self._lock:
            old, problem = self._load()
            new = C.validate(doc, old)
            vault = self._vault()
            app_changed = new.client_id != old.client_id or new.tenant != old.tenant
            if self.connected and (problem or app_changed):
                self.disconnect()    # the stored sign-in belongs to the old app registration (or to settings that cannot be verified)
            if app_changed and self.flow_state == "waiting":
                self._cancel.set()   # a sign-in that waits belongs to the old app registration: its tokens will be dropped
                self.flow_state, self.flow_message = "canceled", "The settings changed, so the sign-in was canceled. Press Connect again."
            if not new.write_drive:
                new = C.validate({"write_path": "", "write_on_sharepoint": False}, new)
            new_doc = new.to_doc()
            vault.put(C.CONFIG_NAME, new_doc)
            try:
                C.sign_config(self.home, new_doc)
            except Exception:  # noqa: BLE001
                raise GraphError("Trigami could not sign the settings, so they are not in use. Nothing is connected.", "sign_failed") from None
            return self.status()

    def set_write_folder(self, spec: dict) -> dict:
        """Resolve the folder the person picked to IDs through Graph (needs the sign-in) and keep drive ID, item ID and display path."""
        if spec in (None, {}) or spec.get("clear") is True:
            return self.save_settings({"write_drive": "", "write_item": "", "write_path": "", "write_on_sharepoint": False})
        if not isinstance(spec, dict):
            raise GraphError("The write folder was not understood.", "bad_settings")
        if not self.connected:
            raise GraphError("Sign in first; Trigami needs Microsoft to look the folder up.", "not_connected")
        from .tools import clean_segments
        sp = False
        if spec.get("drive_id") or spec.get("item_id"):
            d, i = spec.get("drive_id"), spec.get("item_id")
            for x in (d, i):
                if not C.valid_id(x):
                    raise GraphError("A drive or item ID has letters, digits and a few marks only.", "bad_settings")
            path = f"/drives/{d}/items/{i}"
            sp = bool(spec.get("sharepoint"))
        else:
            segs = clean_segments(spec.get("path"))
            where = spec.get("where", "onedrive")
            if where == "sharepoint":
                site = spec.get("site")
                if not self.cfg.sharepoint:
                    raise GraphError("Turn SharePoint on first.", "bad_settings")
                if not isinstance(site, str) or not C.SITE.fullmatch(site):
                    raise GraphError("The site looks like contoso.sharepoint.com:/sites/Team.", "bad_settings")
                base, sp = f"/sites/{quote(site, safe=':/,.')}/drive", True
            elif where == "onedrive":
                base = "/me/drive"
            else:
                raise GraphError("Pick OneDrive or SharePoint.", "bad_settings")
            if not segs:
                raise GraphError("Type the folder's path, for example /Documents/Trigami.", "bad_settings")
            path = f"{base}/root:/{'/'.join(quote(s, safe='') for s in segs)}"
        r = self.call("GET", path + ("?" if "?" not in path else "&") + "$select=id,name,folder,parentReference")
        if r.status != 200:
            raise GraphError("Microsoft could not find that folder.", "not_found")
        it = r.json()
        pr = it.get("parentReference") if isinstance(it, dict) else None
        drive = pr.get("driveId") if isinstance(pr, dict) else None
        if not isinstance(it.get("folder"), dict) or not isinstance(it.get("id"), str) or not isinstance(drive, str):
            raise GraphError("That is not a folder inside a drive.", "not_folder")
        parent_path = str(pr.get("path") or "")
        shown = (parent_path.split("root:", 1)[-1] if "root:" in parent_path else "") + "/" + str(it.get("name") or "")
        return self.save_settings({"write_drive": drive, "write_item": it["id"], "write_path": shown[:300], "write_on_sharepoint": sp})

    def status(self) -> dict:
        cfg, problem = self._load()        # one read of each stored document per call (the page polls this while a sign-in waits)
        d = self._token_doc() or {}
        connected = self._signed_in(d)
        missing = self._missing_of(d, cfg) if connected else []
        p = self._pending
        return {
            "secure_store": self.secure_store_ok(),
            "settings_problem": problem,
            "settings": {"client_id": cfg.client_id, "tenant": cfg.tenant, "sharepoint": cfg.sharepoint, "full_write": cfg.full_write,
                         "mail": cfg.mail, "calendar": cfg.calendar, "teams": cfg.teams,
                         "write_folder": {"drive_id": cfg.write_drive, "item_id": cfg.write_item, "path": cfg.write_path,
                                          "sharepoint": cfg.write_on_sharepoint} if cfg.write_drive else None},
            "connected": connected,
            "account": str(d.get("account") or "") if connected else "",
            "granted": sorted(self._granted_of(d)) if connected else [],
            "needed": list(C.required_scopes(cfg)),
            "reconnect_needed": bool(connected and missing),
            "write_enabled": bool(connected and cfg.can_write and not missing),
            "flow": {"state": self.flow_state, "message": self.flow_message,
                     "user_code": p["user_code"] if p and self.flow_state == "waiting" else "",
                     "verification_uri": p["verification_uri"] if p and self.flow_state == "waiting" else "",
                     "expires_in": max(0, int(p["expires_at"] - self.clock())) if p and self.flow_state == "waiting" else 0},
        }

    # ---- sign-in (device code flow) -----------------------------------------------------------------------------
    def _login(self, path: str, cfg: C.GraphConfig | None = None) -> str:
        """The sign-in address for the tenant of `cfg` (a sign-in passes the settings it started with, never a re-read)."""
        return f"{self.http.login_base}/{(cfg or self.cfg).tenant}/oauth2/v2.0/{path}"

    def begin_connect(self, *, background: bool = True) -> dict:
        """Ask Microsoft for a device code. Returns what to show the person: the user code and the page to type it on. The device
        code itself never leaves this object (not to the page, not to a log)."""
        with self._lock:
            cfg = self.cfg
            self._vault()
            if not cfg.client_id:
                raise GraphError("Type the client ID of your app registration first.", "not_configured")
            if self.flow_state == "waiting":
                raise GraphError("A sign-in is already waiting for you.", "busy")
            r = self.http.send("POST", self._login("devicecode", cfg), data={"client_id": cfg.client_id, "scope": " ".join(C.required_scopes(cfg))},
                               headers={"Content-Type": "application/x-www-form-urlencoded"})
            body = r.json() if r.status else {}
            if r.status != 200 or not isinstance(body, dict) or not body.get("device_code") or not body.get("user_code"):
                code = _oauth_error(r)
                raise GraphError("Microsoft did not start the sign-in" + (f" ({code})" if code else "") + ". Check the client ID and tenant.", "start_failed")
            device_code = str(body["device_code"])
            _redact_register(device_code)
            uri = str(body.get("verification_uri") or "")
            from urllib.parse import urlsplit
            try:
                ok_uri = uri.startswith("https://") and (urlsplit(uri).hostname or "").lower() in VERIFY_HOSTS
            except ValueError:
                ok_uri = False
            interval = body.get("interval")
            interval = interval if isinstance(interval, (int, float)) and 1 <= interval <= MAX_INTERVAL else 5
            expires = body.get("expires_in")
            expires = expires if isinstance(expires, (int, float)) and 30 <= expires <= 1800 else 900
            self._pending = {"device_code": device_code, "user_code": str(body["user_code"])[:32],
                             "verification_uri": uri if ok_uri else DEFAULT_VERIFY, "expires_at": self.clock() + expires,
                             "interval": float(interval), "cfg": cfg}
            self._cancel = threading.Event()
            self.flow_state, self.flow_message = "waiting", ""
            if background:
                t = threading.Thread(target=self.run_flow, name="graph-signin", daemon=True)
                self._flow_thread = t
                t.start()
            return {"user_code": self._pending["user_code"], "verification_uri": self._pending["verification_uri"], "expires_in": int(expires)}

    def cancel_connect(self) -> None:
        with self._lock:
            self._cancel.set()
            if self.flow_state == "waiting":
                self.flow_state, self.flow_message = "canceled", "Sign-in canceled."
            p, self._pending = self._pending, None
        if p:
            _redact_forget(p["device_code"])
        t = self._flow_thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=5)

    def run_flow(self) -> None:
        """Poll the token endpoint until the person finishes, says no, the code expires or Cancel is pressed."""
        p = self._pending
        cancel = self._cancel
        if p is None:
            return
        interval = p["interval"]
        cfg = p["cfg"]          # the settings this sign-in started with: every poll goes to this tenant for this client
        try:
            while True:
                if self.waiter(cancel, interval) or cancel.is_set():
                    return
                if self.clock() >= p["expires_at"]:
                    raise GraphError("The sign-in code expired. Press Connect to get a new one.", "expired")
                r = self.http.send("POST", self._login("token", cfg), headers={"Content-Type": "application/x-www-form-urlencoded"},
                                   data={"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "client_id": cfg.client_id,
                                         "device_code": p["device_code"]})
                if r.status == 200:
                    self._adopt(r.json(), cfg, cancel=cancel)
                    with self._lock:
                        if not cancel.is_set():
                            self.flow_state, self.flow_message = "done", ""
                    return
                code = _oauth_error(r)
                if code == "authorization_pending":
                    continue
                if code == "slow_down":
                    interval = min(MAX_INTERVAL + SLOW_DOWN_STEP, interval + SLOW_DOWN_STEP)
                    continue
                if code in ("expired_token", "code_expired"):
                    raise GraphError("The sign-in code expired. Press Connect to get a new one.", "expired")
                if code in ("access_denied", "authorization_declined"):
                    raise GraphError("The sign-in was declined.", "declined")
                raise GraphError("Microsoft refused the sign-in" + (f" ({code})" if code else "") + ".", "refused")
        except GraphError as exc:
            with self._lock:
                if not cancel.is_set():
                    self.flow_state = "expired" if exc.code == "expired" else "failed"
                    self.flow_message = str(exc)
        except Exception:  # noqa: BLE001
            with self._lock:
                if not cancel.is_set():
                    self.flow_state, self.flow_message = "failed", "The sign-in could not be completed."
        finally:
            with self._lock:
                if self._pending is p:
                    self._pending = None
            _redact_forget(p["device_code"])

    # ---- tokens -------------------------------------------------------------------------------------------------
    def _adopt(self, tok: object, cfg: C.GraphConfig, *, refreshing: bool = False, cancel: threading.Event | None = None) -> None:
        """Keep the tokens of an answer. A sign-in passes its `cancel` event: when it was canceled, Disconnect was pressed or the client ID
        or tenant changed since it started, the tokens are dropped unseen (never stored, never registered)."""
        if not isinstance(tok, dict) or not isinstance(tok.get("access_token"), str) or not tok["access_token"]:
            raise GraphError("Microsoft's answer had no sign-in token.", "bad_reply")
        with self._lock:
            if cancel is not None:
                stale = cancel.is_set() or self._cancel is not cancel
                if not stale:
                    cur = self.cfg
                    if cur.client_id != cfg.client_id or cur.tenant != cfg.tenant:
                        stale = True
                        cancel.set()
                        self.flow_state = "canceled"
                        self.flow_message = "The settings changed while you were signing in, so the sign-in was dropped. Press Connect again."
                if stale:
                    raise GraphError("The sign-in was canceled.", "canceled")
            refresh = tok.get("refresh_token")
            prior = self._token_doc() or {}
            if not isinstance(refresh, str) or not refresh:
                refresh = prior.get("refresh_token") if refreshing else ""
            if not refresh:
                raise GraphError("Microsoft did not allow staying signed in (no offline_access). Check the permissions of the app registration.", "no_refresh")
            _redact_register(tok["access_token"], refresh)
            old_refresh, old_access = prior.get("refresh_token"), self._access
            scope = tok.get("scope") if isinstance(tok.get("scope"), str) else prior.get("scope", "")
            self._vault().put(C.TOKEN_NAME, {"refresh_token": refresh, "scope": str(scope)[:2000], "account": prior.get("account", "") if refreshing else ""})
            self._reg_rt = refresh
            exp = tok.get("expires_in")
            self._access = tok["access_token"]
            self._expires = self.clock() + (exp if isinstance(exp, (int, float)) and exp > 0 else 3000)
            if old_refresh and old_refresh != refresh:
                _redact_forget(old_refresh)   # the old value is dead; the new one stays registered
            if old_access and old_access != self._access:
                _redact_forget(old_access)
        if not refreshing:
            self._learn_account(refresh, str(scope)[:2000])

    def _learn_account(self, refresh: str, scope: str) -> None:
        """The signed-in account's name, looked up OUTSIDE the lock (a slow answer must not block Cancel). It is stored only when the same
        sign-in is still the stored one: a Disconnect pressed meanwhile is never undone."""
        try:
            me = self.call("GET", "/me?$select=displayName,userPrincipalName,mail")
            m = me.json() if me.status == 200 else {}
            who = str(m.get("userPrincipalName") or m.get("mail") or m.get("displayName") or "")[:200]
            if who:
                with self._lock:
                    d = self._token_doc()
                    if d and d.get("refresh_token") == refresh:
                        self._vault().put(C.TOKEN_NAME, {"refresh_token": refresh, "scope": scope, "account": who})
        except GraphError:
            pass

    def _refresh(self) -> None:
        d = self._token_doc()
        cfg = self.cfg
        if not d or not d.get("refresh_token") or not cfg.client_id:
            raise GraphError("Not signed in to Microsoft 365.", "not_connected")
        r = self.http.send("POST", self._login("token", cfg), headers={"Content-Type": "application/x-www-form-urlencoded"},
                           data={"grant_type": "refresh_token", "client_id": cfg.client_id, "refresh_token": d["refresh_token"]})
        if r.status != 200:
            code = _oauth_error(r)
            if code in ("invalid_grant", "interaction_required", "invalid_client", "unauthorized_client", "consent_required"):
                self.disconnect()
                raise GraphError("The Microsoft sign-in is no longer valid. Sign in again in Settings.", "signed_out")
            raise GraphError("Could not refresh the Microsoft sign-in.", "refresh_failed")
        self._adopt(r.json(), cfg, refreshing=True)

    def access_token(self, *, force: bool = False) -> str:
        with self._lock:
            if force or not self._access or self.clock() >= self._expires - 90:
                self._refresh()
            return self._access

    def disconnect(self) -> None:
        """Delete the stored refresh token and forget the access token. The settings stay."""
        with self._lock:
            self._cancel.set()
            d = self._token_doc() or {}
            old = (d.get("refresh_token"), self._access)
            self._access, self._expires, self._default_drive = "", 0.0, ""
            try:
                v = C.open_vault(self.home)
                if v is not None:
                    v.delete(C.TOKEN_NAME)
            finally:
                _redact_forget(*old)
            if self.flow_state == "waiting":
                self.flow_state = "idle"

    # ---- calls --------------------------------------------------------------------------------------------------
    def call(self, method: str, path: str, *, headers: dict | None = None, json: object = None, content: bytes | None = None,
             max_bytes: int | None = None, idempotent: bool = False):
        """An authenticated Graph call (`path` is below /v1.0, or a full @odata.nextLink on the Graph host). A 401 refreshes once.
        Only a GET and a call marked `idempotent` (a PUT that replaces a file's content) are repeated after a 429 or 503."""
        url = path if path.startswith("https://") else self.http.graph_url(path)
        kw = {"headers": headers, "json": json, "content": content, "retry": idempotent}
        if max_bytes is not None:
            kw["max_bytes"] = max_bytes
        r = self.http.send(method, url, token=self.access_token(), **kw)
        if r.status == 401:
            r = self.http.send(method, url, token=self.access_token(force=True), **kw)
        return r

    def my_drive_id(self) -> str:
        if not self._default_drive:
            r = self.call("GET", "/me/drive?$select=id")
            d = r.json() if r.status == 200 else {}
            if not C.valid_id(d.get("id")):
                raise GraphError("Could not find your OneDrive.", "no_drive")
            self._default_drive = d["id"]
        return self._default_drive


_services: dict[str, GraphService] = {}
_services_lock = threading.Lock()


def get(home) -> GraphService:
    key = str(Path(home).resolve())
    with _services_lock:
        s = _services.get(key)
        if s is None:
            s = _services[key] = GraphService(home)
        return s


def reset_for_tests() -> None:
    with _services_lock:
        for s in _services.values():
            try:
                s.cancel_connect()
            except Exception:  # noqa: BLE001
                pass
        _services.clear()
