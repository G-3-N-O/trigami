"""Open the console on a phone (Settings > Phone and alerts; ARCHITECTURE 1.7).

The console is this same GUI server, reached from the phone over Tailscale. This module only:

* makes a one-time pairing code (in memory, one at a time, 10 minutes, single use) and turns it into
  a link plus a QR code. The phone opens `/?p=CODE`; the server swaps the code for the normal session
  cookie and redirects, so neither the code nor the long-lived token stays in the address bar. The QR
  and the page never contain the long-lived token.
* works out which address the phone should use, read-only: `https://<pc>.ts.net` when Tailscale Serve
  already points at this server (a secure context, so "Install" and notifications work), else
  `http://<address>:<port>` when the server listens on a specific address, else nothing yet.
* says whether a request came from this computer's own window (`request_is_remote`).

It never changes Tailscale's settings: it shows the command and the user runs it.

Open core (2.0): the pairing code and the pairing link are Trigami Pro (`trigami_pro.console`). Without that package `codes(app)`
accepts nothing, `start_pairing` answers 403 with a plain sentence, and the server refuses the phone console's own routes
from another device. Opening Trigami from another computer (the normal GUI and API, with the token) stays Free."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import replace
from urllib.parse import urlsplit

from ..config import remote_problems
from ._qrcodegen import DataTooLongError, QrCode
from .store import ApiError

PAIRING_TTL_S = 600.0
MAX_FAILS = 10
COOKIE_MAX_AGE = 365 * 24 * 3600
# Build 67: a proxy or a tunnel announces itself with one of these. A header counts when it is present at all, with or without a
# value (a proxy that sends an empty one is still a proxy). Used for `peer_is_remote` and for the home-network test.
_PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-forwarded-host", "x-real-ip", "tailscale-user-login",
                  "via", "x-forwarded-proto", "x-forwarded-port", "x-forwarded-server", "x-original-forwarded-for", "forwarded-for",
                  "x-forwarded", "x-client-ip", "client-ip", "true-client-ip", "cf-connecting-ip", "x-cluster-client-ip",
                  "fastly-client-ip", "x-proxyuser-ip", "tailscale-user-name", "tailscale-user-profile-pic")

_request = threading.local()  # set by the server for the request being handled on this thread


def set_request_remote(value: bool | None) -> None:
    _request.remote = value


def request_is_remote() -> bool | None:
    """True when the request now being handled did not come from this computer's own window; None
    outside a server request (callers then fall back to the bind address)."""
    return getattr(_request, "remote", None)


def set_request_home(value: bool) -> None:
    _request.home = bool(value)


def request_on_home_network() -> bool:
    """True only for a request the server judged to come from a device on this computer's own home network (see
    `peer_on_home_network`). Set per request AFTER the token check; False everywhere else (outside a request too)."""
    return bool(getattr(_request, "home", False))


def set_request_tls(value: bool | None) -> None:
    """Optional: the server may say per request whether it arrived over TLS. When it does not, `request_is_tls` asks the listener."""
    _request.tls = value


def request_is_tls(handler=None, app=None) -> bool:
    """True only when the request now being handled arrived over TLS (build 77). Fails closed: any doubt reads False.
    Order: a value the server set for this request; else `handler.server.tls`; else the app's own server (a request from another
    device can only come through that listener, because the extra window listener is loopback)."""
    try:
        said = getattr(_request, "tls", None)
        if said is not None:
            return bool(said)
        srv = getattr(handler, "server", None) if handler is not None else getattr(app, "server", None)
        return getattr(srv, "ssl_context", None) is not None  # GuiServer serves HTTPS exactly when it holds an ssl_context
    except Exception:
        return False


def set_request_method(method: str) -> None:
    _request.method = method


def request_method() -> str:
    """The HTTP method of the request being handled ("" outside one)."""
    return getattr(_request, "method", "") or ""


def _has_proxy_header(headers) -> bool:
    try:
        names = {str(k).lower() for k in headers.keys()}
    except Exception:
        return True  # headers that cannot be read are not trusted
    return any(n in names for n in _PROXY_HEADERS)


def peer_is_remote(peer_ip: str, local_ip: str, host_header: str, headers) -> bool:
    """A request is local only if it came from this PC (loopback, or from the same address it was sent
    to), carries no proxy headers (Tailscale Serve and other proxies connect from loopback but add
    them) and used a localhost name or this PC's own address in Host."""
    from .server import is_loopback_host
    if _has_proxy_header(headers):
        return True
    peer = (peer_ip or "").split("%")[0]
    if not (is_loopback_host(peer) or (peer and peer == (local_ip or "").split("%")[0])):
        return True
    host = host_header.strip().lower()
    name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
    return not (is_loopback_host(name) or name.strip("[]") == (local_ip or "").split("%")[0])


# ---- "Trust devices on my home network" (build 67; design section A and ruling 3) ----------------------------------------
_PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
_VPN_WORDS = (  # looked for, case-insensitively, in the adapter's description and name (build 76: item 141 L12 added the vendor clients)
    "tailscale", "zerotier", "wireguard", "wintun", "openvpn", "tap-windows", "tap-win32", "tap0901", "vpn",
    "anyconnect",                                   # Cisco AnyConnect Secure Mobility Client
    "globalprotect", "pangp",                       # Palo Alto GlobalProtect ("PANGP Virtual Ethernet Adapter")
    "fortinet", "forticlient", "fortissl",          # Fortinet FortiClient
    "pulse secure", "juniper", "ivanti",            # Pulse Secure, Juniper Network Connect, Ivanti Secure Access
)
_CACHE_S = 30.0
_net_cache: dict = {"at": 0.0, "ifs": None, "gws": None}
_net_lock = threading.Lock()
_V4 = r"(\d+\.\d+\.\d+\.\d+)"


def _is_vpn_adapter(desc: str, adapter: str = "") -> bool:
    low = f"{desc} {adapter}".lower()
    return any(w in low for w in _VPN_WORDS)


def _norm_ip(text):
    """An ip_address from text ('[::1]', 'fe80::1%eth0' and '::ffff:10.0.0.5' all work); an IPv4-mapped IPv6 address becomes the IPv4 one."""
    ip = ipaddress.ip_address(str(text or "").strip().strip("[]").split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _private_unicast(ip) -> bool:
    """10/8, 172.16/12, 192.168/16 or fc00::/7 and nothing else: never loopback, link-local, 100.64/10 (Tailscale, carrier NAT),
    multicast or unspecified."""
    return any(ip.version == n.version and ip in n for n in _PRIVATE_NETS) and not (ip.is_multicast or ip.is_unspecified or ip.is_loopback)


def _read_interfaces() -> list:
    """[(description, adapter name, ip_interface)] for this computer's addresses, from ifaddr (bundled with zeroconf)."""
    import ifaddr
    out = []
    for ad in ifaddr.get_adapters():
        desc = str(getattr(ad, "nice_name", "") or "")
        for a in ad.ips:
            raw = a.ip[0] if isinstance(a.ip, tuple) else a.ip
            try:
                out.append((desc, str(ad.name or ""), ipaddress.ip_interface(f"{str(raw).split('%')[0]}/{int(a.network_prefix)}")))
            except ValueError:
                continue
    return out


def _sys32(exe: str) -> str:
    """Full path of a Windows system program, so a program of the same name earlier on PATH (or in the current folder) is never run."""
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", exe)


def _run_hidden(args: list[str]) -> str:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    done = subprocess.run(args, capture_output=True, text=True, timeout=5, creationflags=flags)
    if done.returncode != 0:
        raise OSError(f"{args[0]} exited with {done.returncode}")  # an unreadable route table must never read as "no gateway" (fail closed)
    return done.stdout


def _read_gateways() -> list:
    """[(default gateway, interface address or adapter name)] for the IPv4 default routes. IPv6 gateways are link-local in practice and a
    link-local peer is never a home peer, so they are not read. Raises when the table cannot be read."""
    rows: list[tuple[str, str]] = []
    if sys.platform == "win32":  # `route print -4` rows are numbers only, so any language: "0.0.0.0 0.0.0.0 <gateway> <interface address> <metric>"
        for line in _run_hidden([_sys32("ROUTE.EXE"), "print", "-4"]).splitlines():
            m = re.match(rf"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+{_V4}\s+{_V4}\s+\d+", line)
            if m:
                rows.append((m.group(1), m.group(2)))
    elif sys.platform == "darwin":  # `netstat -rn -f inet`: "default  192.168.1.1  UGScg  en0"
        for line in _run_hidden(["/usr/sbin/netstat", "-rn", "-f", "inet"]).splitlines():
            cols = line.split()
            if len(cols) >= 4 and cols[0] == "default" and re.fullmatch(_V4, cols[1]):
                rows.append((cols[1], cols[3]))
    else:  # Linux: /proc/net/route, hex in little-endian byte order
        with open("/proc/net/route", encoding="ascii") as f:
            for line in f.read().splitlines()[1:]:
                cols = line.split()
                if len(cols) >= 8 and cols[1] == "00000000" and cols[7] == "00000000":
                    rows.append((str(ipaddress.ip_address(int(cols[2], 16).to_bytes(4, "little"))), cols[0]))
    return rows


def _network_facts() -> tuple:
    """(interfaces, default gateways), cached for 30 seconds. Raises when either cannot be read (the caller then answers "not home")."""
    now = time.monotonic()
    with _net_lock:
        if _net_cache["ifs"] is not None and now - _net_cache["at"] < _CACHE_S:
            return _net_cache["ifs"], _net_cache["gws"]
    ifs, gws = _read_interfaces(), _read_gateways()
    with _net_lock:
        _net_cache.update(at=now, ifs=ifs, gws=gws)
    return ifs, gws


def forget_network_cache() -> None:
    with _net_lock:
        _net_cache.update(at=0.0, ifs=None, gws=None)


def peer_on_home_network(peer_ip: str, local_ip: str, host_header: str, headers, *, bind_host: str, allowed_hosts, extra_hosts=()) -> bool:
    """True when the request came from another device on a private network this computer is itself on, and nothing suggests a proxy,
    a tunnel or port forwarding. ALL of these must hold (design section A, ruling 3); any error answers False.

      1. no proxy header at all (`_PROXY_HEADERS`, present with or without a value);
      2. the peer and the local address the connection arrived on are private unicast, and they differ;
      3. the server is bound to that one specific address (a 0.0.0.0 or :: bind is never home), and Host is the bind address or a
         certificate name: never a localhost name, never an `extra_hosts` (Tailscale Serve) name;
      4. the local address is one of this computer's interfaces and that interface's network contains the peer, with a prefix of at
         least /16 (IPv4) or /64 (IPv6), and its description names no VPN or tunnel (Tailscale, ZeroTier, WireGuard, Wintun, OpenVPN,
         TAP, VPN, Cisco AnyConnect, GlobalProtect, FortiClient, Pulse/Ivanti); "Hyper-V" and "vEthernet" are NOT on that list (a VM's LAN adapter is one);
      5. the peer is not that interface's default gateway (traffic a router forwards in).
    """
    try:
        from .server import is_loopback_host
        if _has_proxy_header(headers):
            return False
        peer, local = _norm_ip(peer_ip), _norm_ip(local_ip)
        if not (_private_unicast(peer) and _private_unicast(local)) or peer == local:
            return False
        bind = _norm_ip(bind_host)  # raises for a name or "": not one specific address
        if bind != local or bind.is_loopback or bind.is_unspecified:
            return False
        host = str(host_header or "").strip().lower()
        if host in {str(h).lower() for h in (extra_hosts or ())} or host not in {str(h).lower() for h in allowed_hosts}:
            return False
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        if is_loopback_host(name):
            return False
        ifs, gws = _network_facts()
        for desc, adapter, iface in ifs:
            if iface.ip != local or iface.version != peer.version:
                continue
            if _is_vpn_adapter(desc, adapter):
                return False
            if iface.network.prefixlen < (16 if iface.version == 4 else 64) or peer not in iface.network:
                return False
            return not any(gw == str(peer) and via in (str(local), adapter) for gw, via in gws)
        return False
    except Exception:
        return False


# ---- the one-time code (Trigami Pro) ----------------------------------------------------------
PRO_ONLY = "The phone console is a Pro feature (see Settings > About)"  # no final period: the page shows "Paused: <reason>."


def _pro():
    """trigami_pro.console, or None: this copy runs as Free (no code is ever made or accepted)."""
    from .. import pro_hook
    return pro_hook.module("console")


class _NoCodes:
    """The Free edition's stand-in: nothing to make, nothing to accept."""

    def create(self) -> tuple[str, float]:
        raise ApiError(403, PRO_ONLY)

    def cancel(self) -> None:
        pass

    def remaining(self) -> int:
        return 0

    def consume(self, code: str) -> bool:
        return False


def codes(app):
    """The app's one-time pairing codes (trigami_pro.console.PairingCodes), or a stand-in that accepts nothing."""
    pro = _pro()
    return pro.codes(app) if pro is not None else _NoCodes()


def __getattr__(name: str):
    if name == "PairingCodes":  # the class itself lives in the Pro package
        pro = _pro()
        if pro is not None:
            return pro.PairingCodes
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ---- Tailscale, read-only ----------------------------------------------------------------------
def run_tailscale(args: list[str]) -> str | None:
    """Run `tailscale <args>` and return stdout, or None when it is missing, stopped or slow."""
    exe = shutil.which("tailscale")
    if not exe and sys.platform == "win32":
        exe = r"C:\Program Files\Tailscale\tailscale.exe"
    if not exe:
        return None
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        done = subprocess.run([exe, *args], capture_output=True, text=True, timeout=6, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def tailscale_info(run) -> dict:
    """{'found', 'name', 'ip'} from `tailscale status --json` (name is the *.ts.net name, '' if unknown)."""
    out = {"found": False, "name": "", "ip": ""}
    raw = run(["status", "--json"])
    if not raw:
        return out
    try:
        me = json.loads(raw).get("Self") or {}
    except ValueError:
        return out
    if not isinstance(me, dict):
        return out
    out["found"] = True
    name = me.get("DNSName")
    if isinstance(name, str):
        out["name"] = name.strip().rstrip(".").lower()
    for ip in me.get("TailscaleIPs") or []:
        if isinstance(ip, str) and "." in ip:
            out["ip"] = ip
            break
    return out


def serve_points_here(run, port: int) -> bool:
    raw = run(["serve", "status", "--json"])
    return bool(raw) and (f"127.0.0.1:{port}" in raw or f"localhost:{port}" in raw)


def https_base(app, run=None) -> str:
    """'https://name.ts.net' when Tailscale Serve already forwards to this server, or when gui.json has
    `phone_url`. Adds the name to the Host allowlist so the phone's requests are answered."""
    run = run or getattr(app, "tailscale_run", run_tailscale)
    configured = app.config.load().get("phone_url")
    if isinstance(configured, str) and configured.startswith("https://") and urlsplit(configured).hostname:
        _allow(app, urlsplit(configured).hostname)
        return configured.rstrip("/")
    info = tailscale_info(run)
    if info["name"] and serve_points_here(run, getattr(app, "port", 0)):
        _allow(app, info["name"])
        return "https://" + info["name"]
    return ""


def _allow(app, host: str) -> None:
    srv = getattr(app, "server", None)
    if srv is not None:
        srv.allow_host(host)


def address(app) -> dict:
    """The address a phone should use: {'kind': 'https'|'http'|'none', 'base', 'host', 'tailscale'}."""
    from .server import is_loopback_host
    run = getattr(app, "tailscale_run", run_tailscale)
    info = tailscale_info(run)
    base = https_base(app, run)
    kind = "https" if base else "none"
    if not base:  # build 45: the Tailscale name with a real certificate (a phone trusts it, so push works)
        tc = getattr(app, "tailscale_cert", None)
        trusted = tc.status().get("url", "") if tc is not None else ""
        if trusted:
            base, kind = trusted, "https"
    bind = getattr(app, "bind_host", "127.0.0.1")
    port = getattr(app, "port", 0)
    if not base and not is_loopback_host(bind) and bind not in ("0.0.0.0", "::"):
        # Build 38: a network bind serves HTTPS with this PC's own certificate (the phone must trust it once).
        scheme = "https" if getattr(app, "tls_info", None) is not None else "http"
        base = f"{scheme}://[{bind}]:{port}" if ":" in bind else f"{scheme}://{bind}:{port}"
        kind = "local-https" if scheme == "https" else "http"
    return {"kind": kind, "base": base, "host": urlsplit(base).netloc if base else "", "tailscale": info}


def blocked_reason(app) -> str:
    """Why a phone may not be paired right now ('' = fine): a phone is a remote channel, so
    `remote_problems` runs with `remote` forced on, exactly as for Telegram approvals. Phone is a Pro feature."""
    from .. import licensing
    if _pro() is None:
        return licensing.why_not("phone") or PRO_ONLY
    if not licensing.allows("phone"):
        return licensing.why_not("phone")
    s = app.settings_for()
    if s is None:
        return "your safety settings could not be read, so phone access is not offered"
    problems = remote_problems(replace(s, remote=True))
    return problems[0].replace("remote is on while", "phone access is paused while", 1) if problems else ""


# ---- the QR code -------------------------------------------------------------------------------
def qr_data_uri(text: str) -> str:
    """The text as a QR code, as an SVG data: URI (the page's CSP allows data: images)."""
    try:
        qr = QrCode.encode_text(text, QrCode.Ecc.MEDIUM)
    except DataTooLongError:
        raise ApiError(500, "the link is too long for a QR code") from None
    border = 4
    n = qr.get_size()
    cells = "".join(f"M{x + border},{y + border}h1v1h-1z" for y in range(n) for x in range(n) if qr.get_module(x, y))
    size = n + border * 2
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" shape-rendering="crispEdges">'
           f'<rect width="100%" height="100%" fill="#fff"/><path d="{cells}" fill="#000"/></svg>')
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("ascii")).decode("ascii")


# ---- what the API returns ----------------------------------------------------------------------
def view(app) -> dict:
    addr = address(app)
    t = addr["tailscale"]
    port = getattr(app, "port", 0)
    from .server import is_loopback_host
    loopback = is_loopback_host(getattr(app, "bind_host", "127.0.0.1"))
    return {
        "kind": addr["kind"],  # https: install + notifications work; http: home-screen shortcut only; none: not reachable yet
        "host": addr["host"],
        "tailscale_found": t["found"],
        "serve_command": f"tailscale serve --bg --https=443 http://127.0.0.1:{port}" if loopback and port else "",
        "blocked": blocked_reason(app),
        "pairing_seconds": codes(app).remaining(),
        "restart_rescan": loopback,  # a loopback launch makes a new token each time, so old sessions end on restart
        "pro": _pro() is not None,
    }


def start_pairing(app) -> dict:
    pro = _pro()
    if pro is None:
        raise ApiError(403, PRO_ONLY)
    return pro.start_pairing(app)


def cancel_pairing(app) -> None:
    codes(app).cancel()
