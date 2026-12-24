"""Glue for the owner's side: pick the shared model from the registry, build and run the service.
Used by `trigami share` and by the GUI's Share screen."""

from __future__ import annotations

import ipaddress
import socket
import threading
from pathlib import Path

from .service import OWNER_NOTE, ShareService
from .store import ShareError, ShareStore

DISPLAY_NAME = "Trigami share"


def firewall_line(addresses: list[str], port: int) -> str:
    """The one command that lets the paired computers in. This program never changes the firewall;
    the owner reads this line and runs it in an administrator PowerShell if they want to."""
    local = ",".join(addresses)
    return (f'New-NetFirewallRule -DisplayName "{DISPLAY_NAME}" -Direction Inbound -Action Allow '
            f"-Protocol TCP -LocalPort {port} -LocalAddress {local} -Profile Private")


def candidate_addresses() -> list[dict]:
    """This computer's own addresses that make sense to share on, labeled. Read-only: no packets
    leave the machine (a UDP connect only picks a route)."""
    found: dict[str, str] = {}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found[info[4][0]] = ""
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1: nothing is sent, the OS just names the route
            found[s.getsockname()[0]] = ""
    except OSError:
        pass
    out = []
    for a in sorted(found):
        ip = ipaddress.ip_address(a)
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            continue
        kind = "Tailscale" if ip in ipaddress.ip_network("100.64.0.0/10") else "Local network"
        out.append({"address": a, "kind": kind})
    return out


def check_shareable(entry) -> None:
    from ..tuning import is_hosted, is_local_host
    if getattr(entry, "pair", ""):
        raise ShareError("That model lives on another computer, so it cannot be shared onward.")
    if entry.protocol != "openai":
        raise ShareError("Only models served over the OpenAI-style protocol can be shared (llama.cpp, LM Studio, vLLM...).")
    if is_hosted(entry) or not is_local_host(entry.base_url):
        raise ShareError("Only a model running on this computer can be shared.")


class ShareHost:
    """One running share (or none)."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self.store = ShareStore(self.home)
        self.service: ShareService | None = None
        self.addresses: list[tuple[str, int]] = []
        self._lock = threading.Lock()
        self._adv = None

    @property
    def running(self) -> bool:
        return self.service is not None

    def start(self, entry, *, label: str, binds: list[str], port: int, wake_start: list[str],
              wake_stop: list[str], idle_minutes: int) -> list[tuple[str, int]]:
        check_shareable(entry)
        with self._lock:
            if self.service is not None:
                raise ShareError("Sharing is already on.")
            svc = ShareService(
                self.store, upstream_base=entry.base_url, model_name=entry.model, upstream_key=entry.api_key(),
                binds=binds, port=port, label=label, wake_start=wake_start, wake_stop=wake_stop,
                idle_s=None if not idle_minutes else idle_minutes * 60.0, context_window=entry.context_window,
                reasoning=getattr(entry, "reasoning", "none"), constrain=getattr(entry, "constrain", "auto") == "always",
                tool_mode=getattr(entry, "tool_mode", ""), model_labels={entry.model: getattr(entry, "label", "")})
            self.addresses = svc.start()
            self.service = svc
            try:  # announce on the network only when listening beyond this computer
                from .certs import fingerprint_prefix
                from .discovery import advertise
                self._adv = advertise(label, [a for a, _p in self.addresses], self.addresses[0][1],
                                      fingerprint_prefix(svc.fingerprint))
            except Exception:
                self._adv = None
            return self.addresses

    def stop(self) -> None:
        with self._lock:
            svc, self.service, self.addresses = self.service, None, []
        adv, self._adv = self._adv, None
        if adv is not None:
            try:
                adv.close()
            except Exception:
                pass
        if svc is not None:
            svc.stop()

    def unpair(self, device_id: str) -> bool:
        """Remove a computer. Its runs keep the model loaded no longer."""
        gone = self.store.unpair(device_id)
        svc = self.service
        if svc is not None:
            svc.holds.sweep(device=device_id)
        return gone

    def set_idle_minutes(self, minutes: int) -> None:
        """Apply a new idle shutdown to the running share, if any (0 means never)."""
        svc = self.service
        if svc is not None:
            svc.set_idle_minutes(minutes)

    def view(self) -> dict:
        cfg = self.store.config()
        svc = self.service
        out = {"running": svc is not None, "config": cfg, "note": OWNER_NOTE,
               "devices": self.store.devices(), "candidates": candidate_addresses()}
        if svc is not None:
            from .certs import fingerprint_prefix
            out.update({
                "listening": [{"address": a, "port": p} for a, p in self.addresses],
                "pairing": svc.pairing.current(), "events": svc.pairing.events[-5:],
                "fingerprint": fingerprint_prefix(svc.fingerprint), "state": svc.wake.state(),
                "firewall": firewall_line([a for a, _p in self.addresses], self.addresses[0][1])})
        return out
