"""A trusted HTTPS certificate when this computer is reached over Tailscale (build 45, version 1.7.2).

Phones refuse to register the notification helper (a service worker) on a self-signed certificate, so web push
cannot work on the window's own certificate. Tailscale can issue a real (Let's Encrypt) certificate for this
computer's `*.ts.net` name when HTTPS is switched on for the tailnet. This module asks for it with
`tailscale cert`, keeps it in <home>/gui-tls/tailscale/, renews it when fewer than 30 days remain, and lets the
window's HTTPS listener choose it by SNI: a request for the `*.ts.net` name gets this certificate, every other
name or address keeps the window's own self-signed certificate, which is never touched here (it is pinned by
people who trusted it once).

Nothing here changes Tailscale's settings. If `tailscale cert` fails (HTTPS not enabled in the tailnet, Tailscale
not installed or stopped), the reason is logged once, shown in the app, and the self-signed certificate keeps
serving."""

from __future__ import annotations

import datetime
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..textclip import clip as _textclip

SUBDIR = "tailscale"
CERT_NAME = "cert.pem"
KEY_NAME = "key.pem"
RENEW_DAYS = 30          # fetch again when fewer days than this remain
CHECK_SECONDS = 24 * 3600  # how often a running window looks at the expiry date
CERT_TIMEOUT = 180       # `tailscale cert` may talk to Let's Encrypt the first time


def split_pem(text: str) -> list[str]:
    """Every certificate block in a PEM text, in order (a full chain is the leaf first, then the intermediates)."""
    out: list[str] = []
    cur: list[str] | None = None
    for line in text.splitlines():
        s = line.strip()
        if s == "-----BEGIN CERTIFICATE-----":
            cur = [s]
        elif s == "-----END CERTIFICATE-----" and cur is not None:
            cur.append(s)
            out.append("\n".join(cur) + "\n")
            cur = None
        elif cur is not None and s:
            cur.append(s)
    return out


def leaf_of(text: str) -> str:
    """The first (leaf) certificate of a PEM text, or "" when there is none."""
    blocks = split_pem(text)
    return blocks[0] if blocks else ""


def cert_facts(cert_pem: str) -> tuple[datetime.datetime | None, list[str]]:
    """(expiry, DNS names) of the leaf certificate; (None, []) when it cannot be read."""
    try:
        from cryptography import x509
        cert = x509.load_pem_x509_certificate(leaf_of(cert_pem).encode("ascii"))
        end = cert.not_valid_after_utc
        try:
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            names = [n.lower() for n in san.get_values_for_type(x509.DNSName)]
        except x509.ExtensionNotFound:
            names = []
        return end, names
    except Exception:
        return None, []


def days_left(cert_pem: str, now: datetime.datetime | None = None) -> float | None:
    end, _ = cert_facts(cert_pem)
    if end is None:
        return None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return (end - now).total_seconds() / 86400


def needs_renewal(cert_pem: str, domain: str, now: datetime.datetime | None = None, renew_days: int = RENEW_DAYS) -> bool:
    """True when the certificate cannot be read, does not name `domain`, or has `renew_days` or fewer days left."""
    end, names = cert_facts(cert_pem)
    if end is None or domain.lower() not in names:
        return True
    left = days_left(cert_pem, now)
    return left is None or left <= renew_days


def cert_domain(status_json: str | None) -> str:
    """The *.ts.net name this computer may get a certificate for, from `tailscale status --json` ("" when none)."""
    if not status_json:
        return ""
    try:
        data = json.loads(status_json)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    for name in data.get("CertDomains") or []:
        if isinstance(name, str):
            n = name.strip().rstrip(".").lower()
            if n.endswith(".ts.net") and all(c.isalnum() or c in ".-" for c in n):
                return n
    return ""


def tailscale_exe() -> str:
    exe = shutil.which("tailscale")
    if not exe and sys.platform == "win32":
        p = r"C:\Program Files\Tailscale\tailscale.exe"
        exe = p if os.path.isfile(p) else ""
    return exe or ""


def run_tailscale(args: list[str], timeout: float = 8) -> tuple[int, str, str]:
    """(exit code, stdout, stderr). Exit code -1 when Tailscale is missing, slow or cannot be started."""
    exe = tailscale_exe()
    if not exe:
        return -1, "", "Tailscale is not installed"
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        done = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout, creationflags=flags)
    except subprocess.TimeoutExpired:
        return -1, "", "Tailscale did not answer in time"
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", str(exc)
    return done.returncode, done.stdout or "", done.stderr or ""


def _replace(src: Path, dst: Path, tries: int = 5) -> None:
    """os.replace, tried again a few times: on Windows a virus scanner or backup tool can hold the target open."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.2)


def _log_line(line: str) -> None:
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


def _short(text: str) -> str:
    return _textclip(text or "", 240, marker="", collapse_ws=True)


class TailscaleCert:
    """Keeps the Tailscale certificate and chooses it by SNI.

    `run(args, timeout) -> (code, out, err)` runs the tailscale program (injectable for tests). `log(line)`
    receives one line for each new problem (the same problem is logged once)."""

    def __init__(self, home: Path, *, run=run_tailscale, log=None, clock=None) -> None:
        self.dir = Path(home) / "gui-tls" / SUBDIR
        self.run = run
        self.log = log or _log_line
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self.domain = ""
        self.port = 0
        self.server = None
        self._lock = threading.Lock()
        self._ctx: ssl.SSLContext | None = None   # the context for the *.ts.net name, once there is a certificate
        self._state = "starting"                  # starting | ready | unavailable | off
        self._reason = ""
        self._expires: datetime.datetime | None = None
        self._logged: set[str] = set()
        self._refresh_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- paths ----------------------------------------------------------------------------------------
    @property
    def cert_path(self) -> Path:
        return self.dir / CERT_NAME

    @property
    def key_path(self) -> Path:
        return self.dir / KEY_NAME

    # ---- what the listener uses -------------------------------------------------------------------------
    def attach(self, ctx: ssl.SSLContext) -> None:
        """Make `ctx` (the listener's context, holding the self-signed certificate) switch to the Tailscale
        certificate for the *.ts.net name. Every other name keeps `ctx` as it is."""
        ctx.sni_callback = self._sni

    def _sni(self, sock, server_name, _ctx) -> None:
        other = self._ctx
        if other is not None and self._expires is not None and self._expires <= self.clock():
            other = None  # never serve a certificate past its end; the self-signed one is better than an expired one
        if other is not None and self.domain and (server_name or "").rstrip(".").lower() == self.domain:
            try:
                sock.context = other
            except Exception:
                pass
        return None

    def context_for(self, name: str) -> ssl.SSLContext | None:
        """The context the SNI callback would switch to for `name` (None: keep the self-signed one). Tests use it."""
        if self._ctx is not None and self.domain and (name or "").rstrip(".").lower() == self.domain:
            return self._ctx
        return None

    # ---- status -----------------------------------------------------------------------------------------
    def status(self) -> dict:
        with self._lock:
            state, reason, exp = self._state, self._reason, self._expires
        url = f"https://{self.domain}:{self.port}" if state == "ready" and self.domain and self.port else ""
        if state == "ready":
            line = f"Trusted address: {url}"
        elif state == "starting":
            line = "Trusted address: checking Tailscale..."
        else:
            line = "No trusted address: " + (reason or "Tailscale is not available.")
        return {"state": state, "url": url, "domain": self.domain, "line": line, "reason": reason,
                "expires": exp.date().isoformat() if exp else ""}

    def _set(self, state: str, reason: str = "") -> None:
        with self._lock:
            self._state, self._reason = state, reason

    def _ready(self) -> None:
        self._accept_name()  # the Host check first, so a URL shown as ready is never answered with "bad host"
        self._set("ready")

    def _problem(self, reason: str) -> None:
        self._set("unavailable", reason)
        if reason not in self._logged:  # said once, not at every daily check
            self._logged.add(reason)
            try:
                self.log("note: no trusted Tailscale certificate: " + reason + " The window keeps using its own certificate.")
            except Exception:
                pass

    # ---- the certificate files ----------------------------------------------------------------------------
    def _load(self) -> bool:
        """Put the files on disk into the SNI context. False when they are missing or unusable."""
        try:
            cert_pem = self.cert_path.read_text(encoding="ascii")
            if not self.key_path.is_file():
                return False
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(str(self.cert_path), str(self.key_path))  # the full chain is sent
        except (OSError, ssl.SSLError, ValueError):
            return False
        end, _ = cert_facts(cert_pem)
        with self._lock:
            self._ctx, self._expires = ctx, end
        return True

    def _fetch(self) -> str:
        """Ask Tailscale for the certificate. "" on success, else the reason."""
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            try:
                from .store import ensure_private_dir
                ensure_private_dir(self.dir)
            except Exception:
                pass
        except OSError as exc:
            return f"could not make {self.dir}: {exc}"
        tmp_cert, tmp_key = self.dir / "new-cert.pem", self.dir / "new-key.pem"
        code, _out, err = self.run(["cert", "--cert-file", str(tmp_cert), "--key-file", str(tmp_key), self.domain], CERT_TIMEOUT)
        try:
            if code != 0 or not tmp_cert.is_file() or not tmp_key.is_file():
                return _short(err) or "tailscale cert failed (is HTTPS switched on for your tailnet?)."
            text = tmp_cert.read_text(encoding="ascii")
            if needs_renewal(text, self.domain, self.clock(), renew_days=0):
                return "Tailscale returned a certificate that does not name " + self.domain + " or is already out of date."
            _replace(tmp_key, self.key_path)
            _replace(tmp_cert, self.cert_path)
            return ""
        except OSError as exc:
            return f"could not save the certificate: {exc}"
        finally:
            for p in (tmp_cert, tmp_key):
                try:
                    p.unlink()
                except OSError:
                    pass

    def refresh(self, force: bool = False) -> dict:
        """One check: find the domain, fetch the certificate when missing or near its end, load it. Never raises."""
        try:
            with self._refresh_lock:
                return self._refresh(force)
        except Exception as exc:  # a bug here must never take the window down
            self._problem(f"unexpected error ({type(exc).__name__}).")
            return self.status()

    def _refresh(self, force: bool) -> dict:
        code, out, err = self.run(["status", "--json"], 8)
        if code != 0:
            if self.domain and self._ctx is not None:   # Tailscale stopped for now: keep serving what we have
                return self.status()
            self._problem(_short(err) or "Tailscale is not installed or not running.")
            return self.status()
        domain = cert_domain(out)
        if not domain:
            self._problem("this computer has no Tailscale HTTPS name. Turn on HTTPS certificates for your tailnet in the "
                          "Tailscale admin console (DNS page), then restart Trigami.")
            return self.status()
        self.domain = domain
        have = self._load()
        stale = True
        if have:
            try:
                stale = needs_renewal(self.cert_path.read_text(encoding="ascii"), domain, self.clock())
            except OSError:
                stale = True
        if stale or force:
            problem = self._fetch()
            if problem:
                if have and not needs_renewal(self.cert_path.read_text(encoding="ascii"), domain, self.clock(), renew_days=0):
                    # Renewal failed but the current certificate is still valid: keep it and say so once.
                    if problem not in self._logged:
                        self._logged.add(problem)
                        self.log("note: could not renew the Tailscale certificate: " + problem)
                    self._ready()
                    return self.status()
                self._problem(problem)
                with self._lock:
                    self._ctx = None
                return self.status()
            if not self._load():
                self._problem("the certificate Tailscale made could not be loaded.")
                return self.status()
        self._ready()
        return self.status()

    # ---- lifetime -----------------------------------------------------------------------------------------
    def start(self, server=None) -> None:
        """Look for the certificate in the background (the first `tailscale cert` can take a while), then check
        once a day while the window runs."""
        self.server = server
        self.port = getattr(server, "port", 0) if server is not None else self.port
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="trigami-tscert", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.refresh()
            if self._stop.wait(CHECK_SECONDS):
                break

    def _accept_name(self) -> None:
        """Let the window answer requests addressed to the *.ts.net name (the Host header check)."""
        srv = self.server
        if srv is not None and self.domain and self._ctx is not None:
            srv.allow_host(self.domain)
            srv.extra_hosts.add(f"{self.domain}:{self.port}")

    def stop(self) -> None:
        self._stop.set()


def trusted_status(app) -> dict:
    """What Settings shows: the trusted address, or why there is none."""
    tc = getattr(app, "tailscale_cert", None)
    if tc is not None:
        return tc.status()
    if getattr(app, "tls_info", None) is None:
        line = "No trusted address needed: this window listens on this computer only."
    else:
        line = "No trusted address: Tailscale certificates are turned off for this run."
    return {"state": "off", "url": "", "domain": "", "line": line, "reason": line, "expires": ""}


__all__ = ["TailscaleCert", "split_pem", "leaf_of", "needs_renewal", "cert_domain", "days_left"]
