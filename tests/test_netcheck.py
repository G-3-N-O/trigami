"""netcheck.is_loopback replaces three copies of the same rule. The old functions are frozen here (from git HEAD before the change)
and compared over a wide set of spellings; the MCP extra names stay MCP-only."""

import ipaddress

import pytest

from trigami import netcheck
from trigami.mcp import store as mcp_store
from trigami.share import service as share_service
from trigami.ui import server as ui_server


def old_share_loopback(host):  # share/service._loopback
    h = (host or "").strip("[]").lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def old_gui_is_loopback_host(host):  # ui/server.is_loopback_host (no None guard: None raised AttributeError)
    h = host.strip("[]").lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


OLD_LOOPBACK_NAMES = frozenset({"localhost", "ip6-localhost"})


def old_mcp_is_loopback_literal(host):  # mcp/store.is_loopback_literal
    h = host.strip("[]").lower()
    if h in OLD_LOOPBACK_NAMES or h.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


SAMPLES = [
    "localhost", "LOCALHOST", "localhost.", "Localhost", "127.0.0.1", "127.1", "127.255.255.254", "::1", "[::1]",
    "0:0:0:0:0:0:0:1", "::ffff:127.0.0.1", "0.0.0.0", "::", "foo.localhost", "a.b.localhost", "localhost.com",
    "evil-localhost", "127.0.0.1.nip.io", "localhost:8780", "127.0.0.1:80", "[::1]:80", "10.0.0.1", "192.168.1.1",
    "example.com", "", " ", " localhost", "localhost ", "127.0.0.1 ", "\t", "\n127.0.0.1", "%%%", "x" * 5000, "[[::1]]",
    "[::1", "::1]", "0:0:0:0:0:0:0:1".upper(), "::FFFF:127.0.0.1", "ip6-localhost", "IP6-LOCALHOST", ".localhost", "localhost.localhost",
    "::ffff:7f00:1", "2130706433", "0x7f.0.0.1", "127.0.0.1%lo", "fe80::1%eth0", "[fe80::1]", "8.8.8.8", "[2001:db8::1]",
    "ü.localhost", "127.０.0.1",
]


@pytest.mark.parametrize("host", SAMPLES)
def test_gui_and_share_checks_match_the_old_ones(host):
    new = netcheck.is_loopback(host)
    assert new == old_share_loopback(host)
    assert new == old_gui_is_loopback_host(host)
    assert ui_server.is_loopback_host(host) == old_gui_is_loopback_host(host)
    assert share_service._loopback(host) == old_share_loopback(host)


@pytest.mark.parametrize("host", SAMPLES)
def test_mcp_check_matches_the_old_one(host):
    assert mcp_store.is_loopback_literal(host) == old_mcp_is_loopback_literal(host)
    assert netcheck.is_loopback(host, allow_localhost_names=True) == old_mcp_is_loopback_literal(host)


def test_the_extra_names_never_reach_the_gui_host_check():
    for host in ("foo.localhost", "a.b.localhost", "ip6-localhost", ".localhost"):
        assert netcheck.is_loopback(host) is False
        assert ui_server.is_loopback_host(host) is False
        assert share_service._loopback(host) is False
        assert mcp_store.is_loopback_literal(host) is True


def test_ports_and_trailing_dots_are_not_loopback():
    for host in ("localhost:8780", "127.0.0.1:80", "[::1]:80", "localhost.", "localhost.com", "evil-localhost"):
        assert netcheck.is_loopback(host) is False


def test_none_is_not_loopback_the_old_gui_check_raised():
    assert old_share_loopback(None) is False
    with pytest.raises(AttributeError):
        old_gui_is_loopback_host(None)
    assert netcheck.is_loopback(None) is False  # the one difference: fail closed instead of crashing


def test_mcp_names_constant_is_unchanged():
    assert mcp_store.LOOPBACK_NAMES == OLD_LOOPBACK_NAMES
