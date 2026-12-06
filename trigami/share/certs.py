"""The share listener's self-signed certificate, fingerprints and TLS contexts.

All cryptography comes from the `cryptography` package and Python's `ssl` module (nothing is
hand-rolled). The certificate is a long-lived ECDSA P-256 leaf that is its own root. Clients never
trust a name or a certificate authority: they pin this exact certificate (its SHA-256 fingerprint),
learned during pairing."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import ipaddress
import socket
import ssl
from pathlib import Path


def fingerprint_der(der: bytes) -> bytes:
    """The 32-byte SHA-256 of a DER certificate (what clients pin)."""
    return hashlib.sha256(der).digest()


def fingerprint_pem(pem: str) -> bytes:
    return fingerprint_der(ssl.PEM_cert_to_DER_cert(pem))


def fingerprint_prefix(fp: bytes) -> str:
    """Eight hex characters in two groups, for people to compare by eye (a backup check only)."""
    h = fp.hex()[:8].upper()
    return f"{h[:4]}-{h[4:]}"


def generate(common_name: str, addresses: list[str]) -> tuple[str, str]:
    """(certificate PEM, private key PEM). The names and addresses go in the SAN for tidiness;
    pinning does not depend on them."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name[:60] or "trigami-share")])
    sans: list[x509.GeneralName] = [x509.DNSName("trigami-share")]
    for a in addresses:
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(a.strip("[]"))))
        except ValueError:
            continue
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
            key_agreement=False, key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False),
            critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode("ascii")
    return cert_pem, key_pem


def server_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(cert_path), str(key_path))
    return ctx


class _PinnedContext(ssl.SSLContext):
    """Trusts one certificate AND, after every handshake, compares the SHA-256 of the certificate the
    peer actually presented with the pin, so a chain-validation surprise can never let another
    certificate through."""

    pin: bytes = b""

    def wrap_socket(self, sock, *args, **kwargs):
        tls = super().wrap_socket(sock, *args, **kwargs)
        try:
            der = tls.getpeercert(binary_form=True)
            if not der or not hmac.compare_digest(fingerprint_der(der), self.pin):
                raise ssl.SSLError("the certificate is not the pinned one")
        except BaseException:
            try:
                tls.close()
            except OSError:
                pass
            raise
        return tls


def pinned_context(cert_pem: str) -> ssl.SSLContext:
    """A client context that trusts exactly one certificate. Built on SSLContext directly (not
    create_default_context, which would add the system roots)."""
    ctx = _PinnedContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.pin = fingerprint_pem(cert_pem)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False  # the pin is the identity; hosts are reached by address
    ctx.verify_mode = ssl.CERT_REQUIRED
    # The pinned certificate is a leaf, not a CA: older OpenSSL builds only accept a trusted leaf as an
    # anchor with this flag. The fingerprint comparison after the handshake is the real gate.
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    ctx.load_verify_locations(cadata=cert_pem)
    return ctx


def fetch_peer_certificate(host: str, port: int, timeout: float = 8.0) -> str:
    """The PEM certificate the server at host:port presents, with NO verification. Used only at the
    start of pairing; what it returns is not trusted until the pairing proof binds it."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host.strip("[]"), port), timeout=timeout) as raw:
        with ctx.wrap_socket(raw) as tls:
            der = tls.getpeercert(binary_form=True)
    if not der:
        raise ssl.SSLError("the server presented no certificate")
    return ssl.DER_cert_to_PEM_cert(der)
