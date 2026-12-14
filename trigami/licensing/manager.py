"""Reads and writes the license state, talks to the activation function, and answers "may this feature run?".

State lives in `<config home>/license.json` (inside the hard-deny set: no tool the model has can read or edit
it). It holds the customer's signed license key, the signed activation token for THIS PC, and a few dates.
Nothing in it is a secret from the person, and nothing here is heavy copy protection: the worst a clever user
achieves by editing it is to switch Pro features on for themselves, which the signatures prevent without the
private key.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path

from .. import brand
from . import keys as _keys
from . import propkg
from .entitlement import DAY, FREE_MESSAGE, Entitlement, evaluate, recheck_due
from .token import KEY_PREFIX, TOKEN_PREFIX, TokenError, verify

FILE = "license.json"
SALT = "trigami-machine-v1|"
CODE_RE = re.compile(r"[A-Za-z0-9._\-]{8,4096}")


class LicenseError(Exception):
    """A plain, friendly sentence for the person. `code` is machine readable."""

    def __init__(self, message: str, code: str = "error", detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.detail = detail or {}


def machine_id() -> str:
    """A salted hash of the OS machine GUID. The raw GUID never leaves the PC."""
    raw = ""
    try:
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as k:
                raw = str(winreg.QueryValueEx(k, "MachineGuid")[0])
        else:
            for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
                if os.path.exists(p):
                    raw = Path(p).read_text().strip()
                    break
    except OSError:
        raw = ""
    if not raw:
        raw = f"{socket.gethostname()}|{os.environ.get('USERNAME', '')}"
    import hashlib
    return hashlib.sha256((SALT + raw).encode()).hexdigest()[:32]


def _default_post(url: str, body: dict, timeout: float = 12.0) -> tuple[int, dict]:
    import httpx
    r = httpx.post(url, json=body, timeout=timeout, headers={"User-Agent": f"Trigami/{_version()}"})
    try:
        data = r.json()
    except ValueError:
        data = {}
    return r.status_code, data if isinstance(data, dict) else {}


def _version() -> str:
    from .. import __version__
    return __version__


FRIENDLY = {
    "invalid_code": "That key was not found. Check that it was copied whole, with no spaces added.",
    "revoked": "That license was canceled or refunded, so it cannot be used.",
    "limit_reached": "All of this license's PC slots are in use. Remove one of the PCs below, then try again.",
    "bad_request": "Trigami could not understand the answer. Update to the newest version and try again.",
    "trial_used": "A trial was already used on this PC.",
    "rate_limited": "Too many trials were started from this network today. Please try again tomorrow.",
    "not_activated": "This PC was removed from the license. Enter the key again to use Pro here.",
    "server": "The license server had a problem. Please try again in a few minutes.",
}


class LicenseManager:
    def __init__(self, home: Path, *, post=None, clock=time.time, mid: str | None = None, release_date: str | None = None):
        self.path = Path(home) / FILE
        self._post = post or _default_post
        self._clock = clock
        self._mid = mid
        self.release_date = release_date or brand.RELEASE_DATE
        self._lock = threading.Lock()
        self._cache: tuple[float, Entitlement] | None = None

    # ---- state file ---------------------------------------------------------------------------------
    @property
    def mid(self) -> str:
        if self._mid is None:
            self._mid = machine_id()
        return self._mid

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)
        self._cache = None

    # ---- answers --------------------------------------------------------------------------------------
    def entitlement(self) -> Entitlement:
        now = self._clock()
        with self._lock:
            c = self._cache
            if c and now - c[0] < 5:
                return c[1]
            st = self._read()
            ent = evaluate(st, now=now, release_date=self.release_date, machine_id=self.mid)
            if now > float(st.get("last_seen") or 0) + 3600:  # remember the latest time we saw, so a rolled-back clock cannot extend the grace
                st["last_seen"] = now
                try:
                    self._write(st)
                except OSError:
                    pass
            self._cache = (now, ent)
            return ent

    @property
    def configured(self) -> bool:
        """Can this build check licenses? Only once a public key is embedded (or, in a QA build, a test key is given).
        A build that cannot check licenses runs as Free: no Pro feature turns on without a verified activation."""
        try:
            return bool(_keys.license_keys()[0])
        except Exception:
            return False

    def allows(self, feature: str) -> bool:
        if feature in _keys.plans().get("free_features", []):
            return True
        if not propkg.present() or not self.configured:
            return False
        try:
            return self.entitlement().allows(feature)
        except Exception:
            return False

    def snapshot(self) -> dict:
        """Everything the screens show. No key text beyond a short tail."""
        e = self.entitlement()
        st = self._read()
        plans = _keys.plans()
        checkout = plans["checkout"]
        configured = self.configured
        has_pro_pkg = propkg.present()
        usable = configured and has_pro_pkg
        pro_on = usable and e.pro_on
        if not usable:
            message = FREE_MESSAGE
            if e.pro_on and not has_pro_pkg:
                message = ("Your Pro license is saved, but this copy of Trigami was built from the public source and "
                           "does not include the Pro features. Install the signed build from trigami.dev to use them.")
        else:
            message = e.message
        return {
            "configured": configured, "pro_package": has_pro_pkg,
            "status": e.status if usable else ("free" if e.status in ("active", "trial") else e.status),
            "plan": e.plan if pro_on else "free",
            "plan_title": plans["plans"].get(e.plan, {}).get("title", "Free") if pro_on else "Free",
            "message": message,
            "updates_until": e.updates_until, "valid_until": e.valid_until,
            "trial_ends": e.trial_ends, "days_left": e.days_left, "test_mode": e.test_mode,
            "can_trial": usable and e.can_trial and e.status in ("free", "revoked"),
            "pro_on": pro_on, "features": sorted(e.features) if pro_on else [],
            "feature_names": {k: v for k, v in plans["features"].items()},
            "last_check": st.get("last_check") or 0, "last_error": st.get("last_error") or "",
            "machines": st.get("machines") or {"used": 0, "limit": 0, "list": []},
            "this_pc": self.mid[:8], "key_tail": (st.get("key") or "")[-6:],
            "has_key": bool(st.get("key")), "recheck_days": plans["recheck_days"], "grace_days": plans["grace_days"],
            "trial_days": plans["trial_days"], "price": {k: v.get("price_label", "") for k, v in plans["plans"].items()},
            "max_machines": plans["plans"]["pro"]["max_machines"],
            "links": {"buy_pro": checkout["pro_buy"]},
            "support_email": plans["support_email"],
            "version": _version(), "build": brand.BUILD, "release_date": self.release_date,
        }

    # ---- talking to the server -----------------------------------------------------------------------------
    def _call(self, op: str, body: dict) -> dict:
        base = _keys.plans()["api_base"].rstrip("/")
        if (_keys.test_keys_allowed() and os.environ.get(_keys.LICENSE_TEST_ENV)
                and os.environ.get("TRIGAMI_LICENSE_API_BASE")):
            base = os.environ["TRIGAMI_LICENSE_API_BASE"].rstrip("/")  # QA builds only: a local stand-in server
        if "YOUR-PROJECT" in base:
            raise LicenseError("The license server address is not set up in this build yet.", "not_configured")
        try:
            status, data = self._post(f"{base}/activate", {"op": op, **body})
        except Exception as exc:  # no network, DNS, timeout, TLS
            raise LicenseError("Could not reach the license server. Check your internet connection and try again. "
                               "Pro that is already on keeps working while you are offline.", "network") from exc
        if status == 200 and data.get("ok"):
            return data
        code = str(data.get("error") or ("server" if status >= 500 else "bad_request"))
        raise LicenseError(FRIENDLY.get(code, data.get("message") or FRIENDLY["server"]), code, data)

    def _adopt(self, data: dict, st: dict) -> None:
        keys, _ = _keys.license_keys()
        token = data.get("token") or ""
        tok = verify(token, TOKEN_PREFIX, keys)  # never trust the server's answer without checking the signature
        if tok.get("mid") != self.mid:
            raise LicenseError("The server answered for a different PC.", "bad_request")
        if tok.get("test") and not _keys.test_keys_allowed():
            raise LicenseError("That key came from a test purchase and works only in test builds.", "invalid_code")
        st["token"] = token
        if data.get("key"):
            verify(data["key"], KEY_PREFIX, keys)
            st["key"] = data["key"]
        now = self._clock()
        st["last_check"] = now
        # A fresh answer from the server resets the "latest time we saw": never later than the real time or the new
        # token's issue time, so a clock that was once set forward cannot keep Pro locked after a good check.
        st["last_seen"] = min(float(st.get("last_seen") or 0), max(now, float(tok.get("iat") or 0)))
        st["last_error"] = ""
        st["revoked"] = False
        st.pop("notice", None)
        if isinstance(data.get("machines"), dict):
            m = data["machines"]
            st["machines"] = {"used": int(m.get("used", 0)), "limit": int(m.get("limit", 0)),
                              "list": [{"id": str(x.get("id", ""))[:12], "name": str(x.get("name", ""))[:60],
                                        "last_seen": str(x.get("last_seen", ""))[:25],
                                        "this": str(x.get("id", "")) == self.mid[:12]}
                                       for x in (m.get("list") or [])[:20] if isinstance(x, dict)]}

    def _need_pro_package(self) -> None:
        if not propkg.present():
            raise LicenseError("This copy of Trigami was built from the public source and does not include the Pro "
                               "features, so a key cannot turn them on here. Install the signed build from trigami.dev.",
                               "no_pro_package")

    def activate(self, code: str) -> dict:
        self._need_pro_package()
        code =(code or "").strip().replace(" ", "").replace("\n", "")
        if not CODE_RE.fullmatch(code):
            raise LicenseError("That does not look like a Trigami key.", "invalid_code")
        if code.startswith(KEY_PREFIX + "."):  # a bad signature is caught here, before any network call
            keys, _ = _keys.license_keys()
            try:
                payload = verify(code, KEY_PREFIX, keys)
            except TokenError as exc:
                raise LicenseError(str(exc), "invalid_code") from None
            if payload.get("test") and not _keys.test_keys_allowed():  # refused before it can take a PC slot
                raise LicenseError("That key came from a test purchase and works only in test builds.", "invalid_code")
        data = self._call("activate", {"code": code, "mid": self.mid, "name": socket.gethostname()[:60],
                                       "app": _version()})
        with self._lock:
            st = self._read()
            self._adopt(data, st)
            if not st.get("key") and code.startswith(KEY_PREFIX + "."):
                st["key"] = code
            self._write(st)
        return self.snapshot()

    def start_trial(self) -> dict:
        self._need_pro_package()
        st0 = self._read()
        if st0.get("token") and self.entitlement().status in ("active", "trial"):
            raise LicenseError("You already have an active license or trial.", "already")
        data = self._call("trial", {"mid": self.mid, "app": _version()})
        with self._lock:
            st = self._read()
            self._adopt(data, st)
            st["trial_used"] = True
            self._write(st)
        return self.snapshot()

    def refresh(self, force: bool = False) -> dict:
        st = self._read()
        if not st.get("token"):
            return self.snapshot()
        if not force and not recheck_due(st, self._clock()):
            return self.snapshot()
        is_trial = False
        try:
            keys, _ = _keys.license_keys()
            is_trial = verify(st["token"], TOKEN_PREFIX, keys).get("kind") == "trial"
        except TokenError:
            pass
        if is_trial:  # a trial token is fixed; there is nothing to refresh
            return self.snapshot()
        code = st.get("key") or ""
        original = (code, st["token"])
        try:
            data = self._call("refresh", {"code": code, "mid": self.mid, "name": socket.gethostname()[:60], "app": _version()})
        except LicenseError as exc:
            with self._lock:
                st = self._read()
                if (st.get("key") or "", st.get("token")) != original:
                    # Never apply an old server error to a replacement activation.
                    raise LicenseError("The license changed during the check. Check again.", "changed") from None
                if exc.code in ("revoked", "not_activated"):  # the server said no: Pro off, the core is untouched.
                    # (An unknown key, e.g. a wiped or mispointed database, does NOT remove Pro: the grace runs.)
                    st.pop("token", None)
                    st["revoked"] = True
                    st["notice"] = FRIENDLY[exc.code]
                st["last_error"] = str(exc)[:200]
                self._write(st)
            if exc.code in ("network", "not_configured", "server"):
                return self.snapshot()
            raise
        with self._lock:
            st = self._read()
            if (st.get("key") or "", st.get("token")) == original:
                self._adopt(data, st)
                self._write(st)
        return self.snapshot()

    def deactivate(self, target: str = "", code: str = "") -> dict:
        """Free a PC slot. With no target: this PC (the license is removed from it). With a target: another PC's
        short id from the machine list (it stops being valid the next time it checks in)."""
        st = self._read()
        code = (code or "").strip().replace(" ", "") or st.get("key") or ""
        if not code:
            raise LicenseError("There is no license on this PC.", "invalid_code")
        mine = not target or target == self.mid[:12]
        self._call("deactivate", {"code": code, "mid": self.mid, "target": "" if mine else target})
        with self._lock:
            st = self._read()
            if mine:
                for k in ("token", "key", "machines", "last_error", "revoked", "notice"):
                    st.pop(k, None)
            else:
                m = st.get("machines") or {}
                st["machines"] = {**m, "list": [x for x in m.get("list", []) if x["id"] != target],
                                  "used": max(0, int(m.get("used", 1)) - 1)}
            self._write(st)
        return self.snapshot()

    def forget(self) -> None:
        """Remove the license from this PC without telling the server (offline). Frees nothing remotely."""
        with self._lock:
            st = self._read()
            for k in ("token", "key", "machines"):
                st.pop(k, None)
            self._write(st)

    # ---- the background check ------------------------------------------------------------------------------
    def start_background(self, interval: float = 6 * 3600) -> threading.Thread:
        def loop():
            while True:
                try:
                    self.refresh()
                except Exception:
                    pass
                time.sleep(interval)
        t = threading.Thread(target=loop, name="license-check", daemon=True)
        t.start()
        return t
