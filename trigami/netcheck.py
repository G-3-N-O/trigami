"""One answer to "is this host name or address this computer's own loopback?".

Used where a host string decides access: the GUI's Host-header check (ui/server) and the share service. The MCP store allows a few
more names for plain-HTTP tool servers and asks for them with `allow_localhost_names`. Other code that asks a different question
(a private network, this computer's own addresses, a request from this computer) keeps its own check."""

from __future__ import annotations

import ipaddress

# Extra spellings of this computer that only MCP tool-server addresses accept.
MCP_LOOPBACK_NAMES = frozenset({"localhost", "ip6-localhost"})


def is_loopback(host: str, *, allow_localhost_names: bool = False) -> bool:
    """True for "localhost" or a loopback IP literal (127.x, ::1, ::ffff:127.x), with or without [] around it, any case.
    A port, a trailing dot or any other name is False. With allow_localhost_names, also "ip6-localhost" and any "*.localhost"."""
    h = (host or "").strip("[]").lower()
    if h == "localhost" or (allow_localhost_names and (h in MCP_LOOPBACK_NAMES or h.endswith(".localhost"))):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False
