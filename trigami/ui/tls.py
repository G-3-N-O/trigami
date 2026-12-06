"""HTTPS for the browser UI when it listens beyond this computer (build 38).

A window reachable over the network serves HTTPS with a certificate made on this computer the first time it
is needed. Plain HTTP is used only on loopback (127.0.0.1, ::1, localhost), where the traffic never leaves
the computer. The certificate is separate from the model-sharing certificate (trigami/share/certs.py): that
one is pinned by paired computers and must never change because of a new address here.

The certificate is self-signed, so a browser warns until the person trusts it once (docs/guide/remote-access.md
shows how, and Settings shows its SHA-256 fingerprint to compare). It names this computer's host name, its full
DNS name, "localhost" and the address the window listens on. A new address or host name makes a new
certificate (and so a new fingerprint and a new trust step); the same address keeps the same certificate.

All cryptography comes from the `cryptography` package and Python's `ssl` module. The private key file is
written into the private config folder (owner only)."""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import json
import os
import socket
import ssl
from dataclasses import dataclass
from pathlib import Path

DIR_NAME = "gui-tls"
CERT_NAME = "cert.pem"
KEY_NAME = "key.pem"
INFO_NAME = "names.json"
DAYS = 825  # the longest lifetime browsers accept for a server certificate they are told to trust


class TlsError(Exception):
    """HTTPS could not be set up. The message is fit to print."""


@dataclass
class TlsInfo:
    cert_path: Path
    key_path: Path
    fingerprint: str  # SHA-256 of the DER certificate, upper-case hex pairs joined by colons
    names: list[str]  # DNS names in the certificate
    addresses: list[str]  # IP addresses in the certificate
    created: bool  # True when this call made a new certificate

    @property
    def thumb_sha1(self) -> str:
        try:
            return thumbprint_of(self.cert_path.read_text(encoding="ascii"))
        except (OSError, ValueError):
            return ""

    def context(self, trusted=None) -> ssl.SSLContext:
        """The server context (the whole chain in the file is loaded and sent). `trusted` is a
        tscert.TailscaleCert: requests for its *.ts.net name get that certificate (SNI); every other name keeps this one."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(self.cert_path), str(self.key_path))
        if trusted is not None:
            trusted.attach(ctx)
        return ctx


def _leaf_der(cert_pem: str) -> bytes:
    """DER of the first (leaf) certificate in a PEM text. The file may hold a full chain (leaf, then
    intermediates), as `tailscale cert` writes; ssl.PEM_cert_to_DER_cert alone rejects that (build 45)."""
    from .tscert import leaf_of
    leaf = leaf_of(cert_pem)
    if not leaf:
        raise ValueError("no certificate in the file")
    return ssl.PEM_cert_to_DER_cert(leaf)


def fingerprint_of(cert_pem: str) -> str:
    h = hashlib.sha256(_leaf_der(cert_pem)).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def thumbprint_of(cert_pem: str) -> str:
    """The SHA-1 "thumbprint" Windows shows when a certificate is imported (for comparing by eye only)."""
    return hashlib.sha1(_leaf_der(cert_pem)).hexdigest().upper()


def host_names(gethostname=socket.gethostname, getfqdn=None) -> list[str]:
    """This computer's names for the certificate: the short host name, the full DNS name (when it differs and
    answers quickly) and localhost. Lower case, no duplicates."""
    out: list[str] = []
    try:
        short = (gethostname() or "").strip().lower()
    except OSError:
        short = ""
    if short:
        out.append(short)
    if getfqdn is not None:
        try:
            full = (getfqdn() or "").strip().lower()
        except OSError:
            full = ""
        if full and full != short and "." in full:
            out.append(full)
    out.append("localhost")
    return list(dict.fromkeys(n for n in out if _dns_ok(n)))


def _dns_ok(name: str) -> bool:
    if not name or len(name) > 253:
        return False
    return all(part and len(part) <= 63 and all(c.isalnum() or c == "-" for c in part) for part in name.split("."))


def _addresses(bind_host: str) -> list[str]:
    h = bind_host.strip("[]")
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return []
    if ip.is_unspecified:
        return []
    return [str(ip)]


def _generate(names: list[str], addresses: list[str]) -> tuple[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    cn = f"Trigami on {names[0]}" if names else "Trigami"
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn[:60])])
    sans: list[x509.GeneralName] = [x509.DNSName(n) for n in names]
    sans += [x509.IPAddress(ipaddress.ip_address(a)) for a in addresses]
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
            key_agreement=False, key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False),
            critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode("ascii")
    return cert_pem, key_pem


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def _still_valid(cert_pem: str, days_left: int = 30) -> bool:
    try:
        from cryptography import x509
        cert = x509.load_pem_x509_certificate(cert_pem.encode("ascii"))
        end = cert.not_valid_after_utc
    except Exception:
        return False
    return end - datetime.datetime.now(datetime.timezone.utc) > datetime.timedelta(days=days_left)


def ensure(home: Path, bind_host: str, *, names: list[str] | None = None, generate=_generate) -> TlsInfo:
    """The certificate for a window listening on `bind_host`, made when missing, expiring within 30 days, or
    naming different hosts or addresses. Raises TlsError when the `cryptography` package is missing."""
    names = list(names) if names is not None else host_names(getfqdn=_quick_fqdn)
    addresses = _addresses(bind_host)
    folder = Path(home) / DIR_NAME
    cert_path, key_path, info_path = folder / CERT_NAME, folder / KEY_NAME, folder / INFO_NAME
    want = {"names": names, "addresses": addresses}
    try:
        have = json.loads(info_path.read_text(encoding="utf-8"))
        cert_pem = cert_path.read_text(encoding="ascii")
        if have == want and key_path.is_file() and _still_valid(cert_pem):
            return TlsInfo(cert_path, key_path, fingerprint_of(cert_pem), names, addresses, False)
    except (OSError, ValueError):
        pass
    try:
        cert_pem, key_pem = generate(names, addresses)
    except ImportError:
        raise TlsError("HTTPS for a window on the network needs the cryptography package "
                       "(pip install \"trigami[share]\"). Or listen on 127.0.0.1 only, or add --http for plain HTTP "
                       "(not recommended).") from None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            from .store import ensure_private_dir
            ensure_private_dir(folder)
        except Exception:
            pass
        _write_private(key_path, key_pem)
        _write_private(cert_path, cert_pem)
        info_path.write_text(json.dumps(want), encoding="utf-8")
    except OSError as exc:
        raise TlsError(f"could not save the HTTPS certificate in {folder}: {exc}") from None
    return TlsInfo(cert_path, key_path, fingerprint_of(cert_pem), names, addresses, True)


def _quick_fqdn() -> str:
    """The full DNS name, from the host name and the primary DNS suffix only (no reverse lookup, which can stall)."""
    short = socket.gethostname()
    try:
        info = socket.getaddrinfo(short, None, flags=socket.AI_CANONNAME)
        canon = (info[0][3] if info else "") or ""
    except OSError:
        canon = ""
    return canon if canon.lower().startswith(short.lower() + ".") else ""


__all__ = ["TlsError", "TlsInfo", "ensure", "fingerprint_of", "host_names"]
