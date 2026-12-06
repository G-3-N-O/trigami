"""Finding share hosts on the local network (optional: needs the `zeroconf` package).

Nothing here runs unless the user clicks "Look for computers" or passes `--find`, and a host
advertises itself only while it is sharing on a non-loopback address. What is advertised is
the computer's label and port; the certificate fingerprint prefix is for a human to compare, and
it proves nothing by itself (pairing does the proving)."""

from __future__ import annotations

import socket
import time

SERVICE_TYPE = "_trigami-share._tcp.local."


class DiscoveryUnavailable(Exception):
    """The optional zeroconf package is not installed."""


class _ZeroconfBackend:
    def __init__(self):
        try:
            import zeroconf
        except ImportError:
            raise DiscoveryUnavailable("Looking for computers needs the optional 'zeroconf' package "
                                       "(pip install \"trigami[share]\"). You can type an address instead.") from None
        self.z = zeroconf

    def browse(self, timeout: float) -> list[dict]:
        zc = self.z.Zeroconf()
        names: list[str] = []

        class Listener:
            def add_service(self, _zc, type_, name):
                names.append(name)

            def update_service(self, *a):
                pass

            def remove_service(self, *a):
                pass
        browser = self.z.ServiceBrowser(zc, SERVICE_TYPE, Listener())
        try:
            time.sleep(timeout)
            found = []
            for name in list(names):
                try:
                    info = zc.get_service_info(SERVICE_TYPE, name, timeout=1500)
                except Exception:
                    continue
                if info is None:
                    continue
                props = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
                         for k, v in (info.properties or {}).items()}
                try:
                    addresses = list(info.parsed_addresses())
                except Exception:
                    continue
                for addr in addresses:
                    try:  # one odd record never hides the others
                        found.append({"name": props.get("name") or name.split(".")[0], "address": str(addr),
                                      "port": int(info.port), "id": props.get("id", "")})
                    except Exception:
                        continue
            return found
        finally:
            browser.cancel()
            zc.close()

    def advertise(self, label: str, addresses: list[str], port: int, fp_prefix: str):
        v4 = [a for a in addresses if ":" not in a]
        if not v4:
            return None
        # Announce only on the interfaces that carry the addresses being shared, never on every network.
        zc = self.z.Zeroconf(interfaces=v4)
        info = self.z.ServiceInfo(
            SERVICE_TYPE, f"{label}.{SERVICE_TYPE}", port=port,
            addresses=[socket.inet_aton(a) for a in v4],
            properties={"name": label, "id": fp_prefix})
        zc.register_service(info)

        class Handle:
            def close(self_inner):
                try:
                    zc.unregister_service(info)
                finally:
                    zc.close()
        return Handle()


def find_hosts(timeout: float = 3.0, backend=None) -> list[dict]:
    """Share hosts seen on the network, as {name, address, port, id}. Raises DiscoveryUnavailable."""
    return (backend or _ZeroconfBackend()).browse(timeout)


def advertise(label: str, addresses: list[str], port: int, fp_prefix: str, backend=None):
    """Announce this host (only for non-loopback addresses). Returns a handle with close(), or None
    when there is nothing to announce or zeroconf is missing."""
    shown = [a for a in addresses if not a.startswith("127.") and a != "::1"]
    if not shown:
        return None
    try:
        return (backend or _ZeroconfBackend()).advertise(label, shown, port, fp_prefix)
    except DiscoveryUnavailable:
        return None
