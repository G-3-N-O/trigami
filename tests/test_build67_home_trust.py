"""Build 67 (1.12.2), worker W1: "Trust devices on my home network" (docs/designs/TRUST_HOME_NETWORK_DESIGN_1.12.2.md, section A and the rulings).

Covers the peer rule table, the switch's storage and the tripwire, the one decision function (`trigami/ui/localaccess.py`) with the
names of every call site, each HOME_OK action (allowed from a faked home request with the switch on, refused with it off and when the
request came through a proxy), a sample of strict actions that stay at this computer's screen, typed lessons and skills that stay
waiting, the bulk rules and the new routes. Requests are faked through `console_link.set_request_*`, the way the server sets them."""
import ast
import ipaddress
import itertools
import os
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import home_trust, tripwire
from trigami.skills import SkillStore
from trigami.ui import api as ui_api
from trigami.ui import console_api, console_link, localaccess, localonly, mcp_api, safety_api, skills_api, wisdom_api
from trigami.ui.store import ApiError
from trigami.wisdom import Wisdom, content_hash

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "trigami" / "ui"
SWITCH_WORDS = "Trust devices on my home network"
BODY = "When to use: the log folder grows large.\n\nSteps\n1. Open the log folder.\n2. Move the old files into an archive folder.\n\nHow to check: the folder is smaller.\n"


# ---- the peer rule table -----------------------------------------------------------------------------------------------------
ALLOWED = {"127.0.0.1:8780", "localhost:8780", "[::1]:8780", "192.168.1.10:8780", "[fd00::10]:8780"}
V4 = [("Intel(R) Ethernet Connection", "eth0", ipaddress.ip_interface("192.168.1.10/24"))]
V6 = [("Intel(R) Ethernet Connection", "eth0", ipaddress.ip_interface("fd00::10/64"))]


@pytest.fixture
def net(monkeypatch):
    st = SimpleNamespace(ifs=V4, gws=[])
    monkeypatch.setattr(console_link, "_network_facts", lambda: (st.ifs, st.gws))
    return st


def peer(net, *, peer="192.168.1.50", local="192.168.1.10", host="192.168.1.10:8780", headers=None, bind=None, allowed=ALLOWED, extra=(),
         ifs=None, gws=None):
    if ifs is not None:
        net.ifs = ifs
    if gws is not None:
        net.gws = gws
    return console_link.peer_on_home_network(peer, local, host, headers or {}, bind_host=local if bind is None else bind,
                                             allowed_hosts=allowed, extra_hosts=extra)


class TestPeerRules:
    def test_the_plain_home_case(self, net):
        assert peer(net) is True

    @pytest.mark.parametrize("p", ["10.1.2.3", "172.16.0.9", "172.31.255.1", "192.168.1.77"])
    def test_private_ranges_count(self, net, p):
        net.ifs = [("Ethernet", "e", ipaddress.ip_interface(p + "/16"))]
        assert peer(net, peer=p.rsplit(".", 1)[0] + ".99", local=p, host=f"{p}:8780", allowed={f"{p}:8780"}) is True

    @pytest.mark.parametrize("p", ["8.8.8.8", "100.64.1.2", "100.127.255.1", "169.254.1.5", "127.0.0.1", "172.32.0.1", "224.0.0.1", "0.0.0.0",
                                   "fe80::1", "fe80::1%eth0", "2001:db8::5", "::1", "ff02::1", "::"])
    def test_a_peer_that_is_not_private_unicast_never_counts(self, net, p):
        assert peer(net, peer=p) is False

    @pytest.mark.parametrize("loc", ["8.8.8.8", "100.64.1.2", "169.254.1.5", "127.0.0.1", "fe80::2"])
    def test_a_local_address_that_is_not_private_unicast_never_counts(self, net, loc):
        assert peer(net, local=loc, bind=loc, host=f"{loc}:8780", allowed={f"{loc}:8780"}) is False

    def test_ipv4_mapped_ipv6_is_normalized(self, net):
        assert peer(net, peer="::ffff:192.168.1.50") is True
        assert peer(net, peer="::ffff:8.8.8.8") is False
        assert peer(net, peer="::ffff:100.64.0.9") is False

    def test_ipv6_needs_a_unique_local_address_and_a_64_prefix(self, net):
        v6 = dict(peer="fd00::55", local="fd00::10", host="[fd00::10]:8780")
        assert peer(net, ifs=V6, **v6) is True
        assert peer(net, ifs=[("Eth", "e", ipaddress.ip_interface("fd00::10/48"))], **v6) is False  # on-link /64 or longer (ruling 3c)
        assert peer(net, ifs=[("Eth", "e", ipaddress.ip_interface("fd00::10/56"))], **v6) is False
        assert peer(net, ifs=[("Eth", "e", ipaddress.ip_interface("fd00::10/80"))], **{**v6, "peer": "fd00::5"}) is True
        assert peer(net, ifs=V6, **{**v6, "peer": "fd00:0:0:1::55"}) is False  # outside the interface's network

    @pytest.mark.parametrize("prefix,ok", [(8, False), (15, False), (16, True), (24, True), (17, True)])
    def test_ipv4_prefix_limits(self, net, prefix, ok):
        ifs = [("Eth", "e", ipaddress.ip_interface(f"192.168.1.10/{prefix}"))]
        assert peer(net, ifs=ifs) is ok

    def test_the_peer_must_be_inside_the_interfaces_network(self, net):
        assert peer(net, peer="192.168.2.50") is False  # /24 does not hold it
        assert peer(net, peer="192.168.2.50", ifs=[("Eth", "e", ipaddress.ip_interface("192.168.1.10/16"))]) is True

    def test_the_local_address_must_belong_to_an_interface(self, net):
        assert peer(net, ifs=[("Eth", "e", ipaddress.ip_interface("192.168.9.9/24"))]) is False
        assert peer(net, ifs=[]) is False

    def test_the_peer_is_never_the_local_address_or_the_gateway(self, net):
        assert peer(net, peer="192.168.1.10") is False
        assert peer(net, peer="192.168.1.1", gws=[("192.168.1.1", "192.168.1.10")]) is False  # traffic a router forwards in (ruling 3d)
        assert peer(net, peer="192.168.1.1", gws=[("192.168.1.1", "eth0")]) is False
        assert peer(net, peer="192.168.1.50", gws=[("192.168.1.1", "192.168.1.10")]) is True
        assert peer(net, peer="192.168.1.1", gws=[("192.168.1.1", "10.9.9.9")]) is True  # another interface's gateway

    @pytest.mark.parametrize("desc", ["Tailscale Tunnel", "ZeroTier Virtual Port", "WireGuard Tunnel", "Wintun Userspace Tunnel",
                                      "OpenVPN Data Channel Offload", "TAP-Windows Adapter V9", "Contoso VPN Client"])
    def test_a_vpn_or_tunnel_adapter_never_counts(self, net, desc):
        assert peer(net, ifs=[(desc, "x", ipaddress.ip_interface("192.168.1.10/24"))]) is False

    @pytest.mark.parametrize("desc", ["Hyper-V Virtual Ethernet Adapter", "vEthernet (LAN)", "Realtek PCIe GbE Family Controller"])
    def test_a_vms_lan_adapter_still_counts(self, net, desc):  # a Windows test PC's LAN adapter is a Hyper-V one
        assert peer(net, ifs=[(desc, "x", ipaddress.ip_interface("192.168.1.10/24"))]) is True

    def test_a_wildcard_or_other_bind_never_gives_home(self, net):
        assert peer(net, bind="0.0.0.0") is False
        assert peer(net, bind="::") is False
        assert peer(net, bind="127.0.0.1") is False
        assert peer(net, bind="192.168.1.99") is False
        assert peer(net, bind="") is False
        assert peer(net, bind="my-computer") is False

    def test_the_host_header_is_the_bind_address_or_a_certificate_name(self, net):
        assert peer(net, host="localhost:8780") is False
        assert peer(net, host="127.0.0.1:8780") is False
        assert peer(net, host="[::1]:8780") is False
        assert peer(net, host="evil.example:8780", allowed=ALLOWED | {"evil.example:8780"}, extra={"evil.example:8780"}) is False  # extra_hosts
        assert peer(net, host="evil.example:8780") is False  # not allowed at all
        assert peer(net, host="devbox.local:8780", allowed=ALLOWED | {"devbox.local:8780"}) is True  # a certificate name
        assert peer(net, host="devbox.local:8780", allowed=ALLOWED | {"devbox.local:8780"}, extra={"devbox.local:8780"}) is False
        assert peer(net, host="192.168.1.10:8780") is True

    @pytest.mark.parametrize("name", console_link._PROXY_HEADERS)
    def test_every_proxy_header_counts_even_when_empty(self, net, name):
        assert peer(net, headers={name: ""}) is False
        assert peer(net, headers={name: "1.2.3.4"}) is False
        assert peer(net, headers={name.upper(): ""}) is False
        assert console_link.peer_is_remote("127.0.0.1", "127.0.0.1", "127.0.0.1:80", {name: ""}) is True  # the wider list is used here too

    def test_an_unrelated_header_does_not_matter(self, net):
        assert peer(net, headers={"user-agent": "x", "accept": "*/*"}) is True

    def test_any_error_gives_false(self, monkeypatch, net):
        def boom():
            raise OSError("no table")
        monkeypatch.setattr(console_link, "_network_facts", boom)
        assert peer(net) is False
        assert console_link.peer_on_home_network(None, None, None, None, bind_host=None, allowed_hosts=None) is False
        assert console_link.peer_on_home_network("192.168.1.50", "192.168.1.10", "x", object(), bind_host="192.168.1.10", allowed_hosts=ALLOWED) is False

    def test_the_default_gateway_is_read_from_route_print_without_a_window(self, monkeypatch):
        sample = ("IPv4 Route Table\n Network Destination        Netmask          Gateway       Interface  Metric\n"
                  "          0.0.0.0          0.0.0.0      192.168.1.1     192.168.1.10     25\n"
                  "          0.0.0.0          0.0.0.0         On-link        10.0.0.2    281\n"
                  "        127.0.0.0        255.0.0.0         On-link         127.0.0.1    331\n")
        import inspect
        no_window = "CREATE_NO_WINDOW" in inspect.getsource(console_link._run_hidden)
        seen = {}

        def fake(args):
            seen["args"] = args
            return sample
        monkeypatch.setattr(console_link, "_run_hidden", fake)
        monkeypatch.setattr(console_link.sys, "platform", "win32")
        assert console_link._read_gateways() == [("192.168.1.1", "192.168.1.10")]
        assert os.path.basename(seen["args"][0]).lower() == "route.exe" and os.path.isabs(seen["args"][0]) and no_window

    def test_an_unreadable_route_table_fails_closed(self, monkeypatch):
        monkeypatch.setattr(console_link, "_read_interfaces", lambda: V4)
        monkeypatch.setattr(console_link.sys, "platform", "win32")
        args = dict(bind_host="192.168.1.10", allowed_hosts=ALLOWED)
        ok = SimpleNamespace(returncode=0, stdout="          0.0.0.0          0.0.0.0      192.168.1.1     192.168.1.10     25\n")
        for done, expect in ((SimpleNamespace(returncode=1, stdout=""), False), (SimpleNamespace(returncode=0, stdout=ok.stdout), True)):
            console_link.forget_network_cache()
            monkeypatch.setattr(console_link.subprocess, "run", lambda *a, _d=done, **k: _d)
            assert console_link.peer_on_home_network("192.168.1.50", "192.168.1.10", "192.168.1.10:8780", {}, **args) is expect
        console_link.forget_network_cache()

    def test_the_interfaces_come_from_ifaddr_and_are_cached(self, monkeypatch):
        ifs = console_link._read_interfaces()
        assert isinstance(ifs, list)
        calls = {"n": 0}
        monkeypatch.setattr(console_link, "_read_interfaces", lambda: (calls.__setitem__("n", calls["n"] + 1) or V4))
        monkeypatch.setattr(console_link, "_read_gateways", lambda: [])
        console_link.forget_network_cache()
        try:
            console_link._network_facts()
            console_link._network_facts()
            assert calls["n"] == 1
        finally:
            console_link.forget_network_cache()

    def test_existing_peer_is_remote_behavior_is_unchanged(self):
        pr = console_link.peer_is_remote
        assert pr("127.0.0.1", "127.0.0.1", "127.0.0.1:80", {}) is False
        assert pr("100.64.1.2", "100.64.1.2", "100.64.1.2:80", {}) is False
        assert pr("100.64.9.9", "100.64.1.2", "100.64.1.2:80", {}) is True
        assert pr("127.0.0.1", "127.0.0.1", "127.0.0.1:80", {"x-forwarded-for": "100.1.1.1"}) is True


# ---- the request flags -------------------------------------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _reset_flags():
    yield
    console_link.set_request_remote(None)
    console_link.set_request_home(False)
    console_link.set_request_method("")


def fake_request(*, remote: bool, home: bool = False, method: str = "POST") -> None:
    console_link.set_request_remote(remote)
    console_link.set_request_home(home)
    console_link.set_request_method(method)


def test_the_home_flag_defaults_to_false_outside_a_request():
    assert console_link.request_on_home_network() is False
    assert console_link.request_method() == ""


def test_the_server_resets_the_flag_first_and_sets_it_after_the_token_check():
    src = (UI / "server.py").read_text(encoding="utf-8")
    handle = src[src.index("    def _handle(self, method: str)"):]
    assert handle.index("set_request_home(False)") < handle.index("self._slurp_body()") < handle.index("bad host")
    assert handle.index("if not (cookie_ok or header_ok)") < handle.index("peer_on_home_network(") < handle.index("api.dispatch(")
    assert handle.count("peer_on_home_network(") == 1


# ---- the switch's storage ----------------------------------------------------------------------------------------------------
@pytest.fixture
def home(tmp_path):
    return tmp_path


def meta_set(home, key, value):
    from trigami.wisdom_db import set_meta
    w = Wisdom(home)
    with w._txn() as c:
        set_meta(c, key, value)


def raw_set(home, key, value):
    import sqlite3
    c = sqlite3.connect(Path(home) / "lessons" / "wisdom.sqlite3")
    try:
        c.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        c.commit()
    finally:
        c.close()


def raw_get(home, keys):
    import sqlite3
    c = sqlite3.connect(Path(home) / "lessons" / "wisdom.sqlite3")
    try:
        return {k: (lambda r: None if r is None else r[0])(c.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()) for k in keys}
    finally:
        c.close()


class TestStorage:
    def test_missing_reads_off(self, home):
        assert home_trust.get(home) is False
        Wisdom(home)
        assert home_trust.get(home) is False

    def test_on_and_off_round_trip(self, home):
        assert home_trust.set(home, True) is True
        assert home_trust.get(home) is True
        assert home_trust.set(home, False) is False
        assert home_trust.get(home) is False

    def test_an_unsigned_row_reads_off(self, home):
        Wisdom(home)
        meta_set(home, home_trust.KEY, "1")  # a program that can only write the database
        assert home_trust.get(home) is False

    def test_a_bad_mac_or_a_changed_value_reads_off(self, home):
        home_trust.set(home, False)
        meta_set(home, home_trust.KEY, "1")  # the signed value was "0"
        assert home_trust.get(home) is False
        home_trust.set(home, True)
        assert home_trust.get(home) is True
        meta_set(home, home_trust.KEY + "_mac2", "0" * 64)
        assert home_trust.get(home) is False

    def test_a_counter_that_went_backward_reads_off(self, home):
        home_trust.set(home, True)
        home_trust.set(home, True)
        meta_set(home, home_trust.KEY + "_ctr", "1")
        assert home_trust.get(home) is False

    def test_only_the_exact_text_one_reads_on(self, home):
        from trigami.wisdom import _write_signed
        w = Wisdom(home)
        for text in ("true", "01", "1 ", "yes", ""):
            with w._txn() as c:
                _write_signed(c, home_trust.KEY, text)
            assert home_trust.get(home) is False

    def test_a_tripwire_hold_reads_off(self, home, monkeypatch):
        home_trust.set(home, True)
        monkeypatch.setattr(tripwire, "held", lambda h, kind: {home_trust.KEY: "changed"})
        assert home_trust.get(home) is False
        monkeypatch.setattr(tripwire, "held", lambda h, kind: {tripwire.HOLD_ALL: "broken"})
        assert home_trust.get(home) is False

    def test_a_blessed_value_that_is_not_one_reads_off(self, home, monkeypatch):
        home_trust.set(home, True)
        monkeypatch.setattr(tripwire, "blessed_value", lambda h, kind, key: "0")  # a replayed older signed row after a restart
        assert home_trust.get(home) is False
        monkeypatch.setattr(tripwire, "blessed_value", lambda h, kind, key: None)
        assert home_trust.get(home) is False

    def test_any_read_error_reads_off(self, home, monkeypatch):
        home_trust.set(home, True)

        def boom(*a, **k):
            raise RuntimeError("x")
        monkeypatch.setattr("trigami.wisdom.read_signed", boom)
        assert home_trust.get(home) is False

    def test_on_survives_a_tripwire_scan(self, home):
        home_trust.set(home, True)
        tripwire.scan(home)
        assert home_trust.get(home) is True
        items = {i["id"] for i in tripwire.scan(home)["items"]}
        assert f"setting:{home_trust.KEY}" not in items
        assert home_trust.get(home) is True

    def test_a_change_outside_trigami_is_held_and_reads_off(self, home, monkeypatch):
        home_trust.set(home, False)
        tripwire.scan(home)
        raw_set(home, home_trust.KEY, "1")  # written by a program that is not Trigami: the ledger never saw it
        tripwire._clear()
        held = tripwire.held(home, "setting")
        assert home_trust.KEY in held or tripwire.HOLD_ALL in held
        assert home_trust.get(home) is False
        # and the hold alone is enough: even a value whose signature verified would read off while the tripwire holds the key
        home_trust.set(home, True)
        assert home_trust.get(home) is True
        monkeypatch.setattr(tripwire, "held", lambda h, kind: {home_trust.KEY: "changed"})
        assert home_trust.get(home) is False

    def test_a_replayed_older_signed_row_reads_off_after_a_restart(self, home):
        from trigami import wisdom
        keys = [home_trust.KEY + s for s in ("", "_mac", "_ctr", "_mac2")]
        home_trust.set(home, True)
        old = raw_get(home, keys)
        assert old[keys[0]] == "1" and all(v is not None for v in old.values())
        home_trust.set(home, False)
        assert home_trust.get(home) is False
        for k, v in old.items():
            raw_set(home, k, v)  # the ON row, signature and counter, put back
        wisdom._HWM.clear()  # a restart forgets the highest counter this process saw
        tripwire._clear()
        tripwire._cache.clear()
        assert raw_get(home, keys[:1]) == {keys[0]: "1"}
        assert home_trust.get(home) is False  # the ledger last blessed "0"

    def test_the_key_is_one_of_the_tripwires_protected_settings(self):
        assert home_trust.KEY in tripwire.SETTING_KEYS
        assert tripwire.SETTING_DEFAULT[home_trust.KEY] == "0"
        assert tripwire._LOOSE[home_trust.KEY] == {"0": 0, "1": 1}
        assert tripwire.looser(home_trust.KEY, "1", "0") is True and tripwire.looser(home_trust.KEY, "0", "1") is False
        assert "setting" in tripwire.LOCAL_ONLY_KINDS  # approving or deleting a change to it is strict


# ---- the decision function and the names -------------------------------------------------------------------------------------
RULING_5 = {"phone_console_pair", "phone_console_pair_cancel", "wisdom_approve", "wisdom_delete", "skill_approve",
            "wisdom_settings_tighten", "skill_draft_settings_tighten"}


@pytest.fixture
def app(home):
    events = []
    ns = SimpleNamespace(home=home, bind_host="127.0.0.1", workspace=None, events=events, run_id=None,
                         bus=SimpleNamespace(publish=lambda *a, **k: events.append(a)), broker=SimpleNamespace(),
                         settings_for=lambda: None)
    return ns


def calls_in(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            yield name, node


def test_home_ok_is_gone_and_the_deny_list_took_its_place():
    """Build 73 (1.14.1): the seven old names are no longer a list; they are simply not denied (tests/test_build73_home_strict_always.py)."""
    assert not hasattr(localaccess, "HOME_OK")
    assert isinstance(localaccess.STRICT_ALWAYS, dict)
    assert not (set(localaccess.STRICT_ALWAYS) & RULING_5)


def test_every_home_ok_name_has_exactly_one_call_site_and_nothing_else_names_one():
    sites: dict[str, list[str]] = {}
    for path in sorted(UI.glob("*.py")):
        for name, node in calls_in(path):
            if name in ("require_local", "acts_as_local", "via") and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                sites.setdefault(node.args[1].value, []).append(f"{path.name}:{node.lineno}")
    assert set(sites) == RULING_5, sites
    for what, where in sites.items():
        assert len(where) == 1, (what, where)


def test_the_wrappers_never_pass_a_bare_home_ok_name():
    """Every other local-only check goes through `_local_only` / `strict(...)`, so its name carries a module and can never be a HOME_OK entry."""
    for path in sorted(UI.glob("*.py")):
        for name, node in calls_in(path):
            if name == "_local_only" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                assert node.args[1].value not in RULING_5, (path.name, node.lineno)
    assert all(":" in localaccess.strict(m, w) for m, w in itertools.product(("mcp", "remote"), RULING_5))
    assert not any(localaccess.strict("mcp", w) in RULING_5 for w in RULING_5)


def test_no_f_string_name_can_produce_a_home_ok_entry():
    """license_{x}, phone_{x} and tripwire_{x} are built from literals at their call sites; none of them is a HOME_OK name, and the
    strict wrapper qualifies them anyway."""
    whats = {"license_": set(), "phone_": set(), "tripwire_": set()}
    for fname, prefix, fn in (("license_api.py", "license_", "_act"), ("phone_api.py", "phone_", "_run"), ("tripwire_api.py", "tripwire_", "_from_this_computer_or_phone")):
        for name, node in calls_in(UI / fname):
            if name == fn and len(node.args) >= 2:
                for a in node.args[1:]:
                    if isinstance(a, ast.Constant) and isinstance(a.value, str):
                        whats[prefix].add(a.value)
    assert all(whats.values()), whats
    for prefix, found in whats.items():
        for w in found:
            assert prefix + w not in RULING_5, prefix + w
    assert "console_pair" not in whats["phone_"] and "console_pair_cancel" not in whats["phone_"]
    # and the f-strings in the source are exactly the three prefixes
    allowed = {"license_", "phone_", "tripwire_"}
    for path in sorted(UI.glob("*.py")):
        for name, node in calls_in(path):
            if name == "_local_only" and len(node.args) >= 2 and isinstance(node.args[1], ast.JoinedStr):
                head = node.args[1].values[0]
                assert isinstance(head, ast.Constant) and head.value in allowed, (path.name, node.lineno)


def test_via_and_acts_as_local(app, home):
    fake_request(remote=False)
    assert localaccess.via(app, "wisdom_approve") == "screen" and localaccess.acts_as_local(app, "anything")
    fake_request(remote=True, home=True)
    assert localaccess.via(app, "wisdom_approve") == "remote"  # the switch is off
    home_trust.set(home, True)
    assert localaccess.via(app, "wisdom_approve") == "home"
    assert localaccess.via(app, "license_activate") == "home"  # build 73: not on the deny list, so the home network may
    assert localaccess.via(app, "mcp:wisdom_approve") == "home"
    assert localaccess.via(app, "mcp:home_trust_on") == "remote"  # on the deny list
    fake_request(remote=True, home=False)
    assert localaccess.via(app, "wisdom_approve") == "remote"
    fake_request(remote=None, home=False)
    assert localaccess.physically_remote(app) is False  # outside a request the bind address decides (loopback)
    app.bind_host = "192.168.1.10"
    assert localaccess.physically_remote(app) is True


def test_require_local_refuses_a_home_ok_name_on_a_get(app, home):
    home_trust.set(home, True)
    fake_request(remote=True, home=True, method="GET")
    for name in RULING_5:
        with pytest.raises(ApiError) as e:
            localaccess.require_local(app, name, {})
        assert e.value.status == 403
        assert localaccess.acts_as_local(app, name) is False
        assert localaccess.via(app, name) == "remote"
    assert localaccess.shows_local(app, "wisdom_approve") is True  # only for what a page is told
    fake_request(remote=True, home=True, method="POST")
    assert localaccess.require_local(app, "wisdom_settings_tighten", {}) == "home"
    fake_request(remote=False, method="GET")
    assert localaccess.require_local(app, "wisdom_settings_tighten", {}) == "screen"


def test_a_refusal_is_audited_with_how_it_was_seen(app, home):
    seen = []
    fake_request(remote=True, home=False)
    with pytest.raises(ApiError):
        localaccess.require_local(app, localaccess.strict("mcp", "approve"), {"server": "x"}, audit=lambda a, what, args, **kw: seen.append((what, kw)))
    assert seen[0][0] == "approve" and seen[0][1]["verdict"] == "deny" and "via remote" in seen[0][1]["reason"]
    with pytest.raises(ApiError):  # the default writer
        localaccess.require_local(app, localaccess.strict("setup", "basalt_install"), {})
    lines = [json.loads(x) for x in (home / "audit.jsonl").read_text().splitlines()]
    assert any(x["tool"] == "local_only_basalt_install" and x["verdict"] == "deny" for x in lines)


class TestRefusalText:
    def test_a_name_the_switch_covers_with_the_switch_off_says_how_to_turn_it_on(self, app):
        for name in ("wisdom_approve", "mcp:approve", "plugin.shelf_api:POST /api/shelf/save-page"):
            msg = localonly.refusal_message(app, name)
            assert "own screen" in msg and f"Settings > Safety > {SWITCH_WORDS}" in msg and "once, then do this from here" in msg
            assert "Sit at" not in msg

    def test_a_name_the_switch_covers_with_the_switch_on_says_proxy_or_another_network(self, app, home):
        home_trust.set(home, True)
        fake_request(remote=True, home=False, method="POST")
        msg = localonly.refusal_message(app, "skill_approve")
        assert "same home network" in msg and "proxy" in msg and "another network" in msg and "Settings > Safety" not in msg
        assert "Sit at" not in localonly.refusal_message(app, "mcp:approve")

    def test_a_read_that_is_not_for_another_device_says_so(self, app, home):
        home_trust.set(home, True)
        fake_request(remote=True, home=True, method="GET")
        msg = localonly.refusal_message(app, "mcp:notify_settings_view")
        assert "alert address" in msg  # a deny-list name says what it is
        msg = localonly.refusal_message(app, "mcp:memory_picture_view")
        assert "only shown on" in msg and "proxy" not in msg

    def test_a_deny_list_name_says_what_it_is_and_why_it_stays_here(self, app, home):
        for on in (False, True):
            home_trust.set(home, on)
            msg = localonly.refusal_message(app, "adminhelper:admin_helper")
            assert "admin helper" in msg and "own screen" in msg and "Sit at" not in msg
            assert f"Settings > Safety > {SWITCH_WORDS}" not in msg  # turning the switch on would not help

    def test_a_check_home_trust_never_applies_to_gets_the_plain_text(self, app):
        msg = localonly.refusal_message(app)
        assert msg.startswith("This can only be done from ") and "?t= code" in msg and "Sit at" not in msg

    def test_the_phone_hint_names_the_real_tab_and_card(self):
        # UI review 7: the old "(Settings > Phone > Optional: ...)" text is gone; the page turns `goto: "phone"` into a button
        assert localonly.PHONE_HINT == "Connect your phone's Telegram first (Settings > Phone and alerts)."
        assert localonly.PHONE_GOTO == "phone"
        js = (UI / "static" / "app.js").read_text(encoding="utf-8")
        assert 'title: "Phone and alerts"' in js and "Optional: also get approvals in Telegram" in js
        for name in ("wisdom_api", "skills_api", "remote_api", "tripwire_api"):
            src = (UI / f"{name}.py").read_text(encoding="utf-8")
            assert "Settings > Connections" not in src and "PHONE_HINT" in src


# ---- the HOME_OK actions ------------------------------------------------------------------------------------------------------
_n = itertools.count(1)
WORDS = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet", "kilo", "lima", "mike", "november"]


def new_lesson(home, *, pending=True):
    n = next(_n)
    w = Wisdom(home)
    why, x = w.add_user(f"the {WORDS[n % 14]} report {n} fails when its folder is closed", f"open the {WORDS[(n + 3) % 14]} folder {n} first, then export again",
                        scope="global", source="user", pending=pending)
    assert x, why
    row = next(r for r in w.all() if r["id"] == x["id"])
    return w, row["id"], content_hash(row)


def new_skill(home, *, files=None, local=False):
    name = f"rotate-logs-{next(_n)}"
    ok, why = SkillStore(home).add_user(name, "Rotate the log folder", BODY, "logs", files=files, local=local)
    assert ok, why
    st = SkillStore(home)
    return st, name, skills_api._live_hash(st, st.get(name))


def run_action(name, app, home, monkeypatch):
    """Run the one route that carries `name`; returns a callable that raises ApiError when refused and a check of what it did."""
    if name == "phone_console_pair":
        monkeypatch.setattr(console_link, "start_pairing", lambda a: {"link": "x", "qr": "", "expires_in": 1, "kind": "http", "host": "h"})
        return lambda: console_api.post_pair(app, None), lambda r: r[0] == 200
    if name == "phone_console_pair_cancel":
        monkeypatch.setattr(console_link, "cancel_pairing", lambda a: None)
        monkeypatch.setattr(console_link, "view", lambda a: {})
        return lambda: console_api.delete_pair(app, None), lambda r: r[0] == 200
    if name == "wisdom_approve":
        w, lid, h = new_lesson(home)
        return (lambda: wisdom_api.post_approve(app, None, {"lessons": [{"id": lid, "hash": h}]}),
                lambda r: r[1]["approved"] == [lid] and next(x for x in w.all() if x["id"] == lid)["verified_by"] == "home")
    if name == "wisdom_delete":
        w, lid, _h = new_lesson(home)
        return lambda: wisdom_api.post_delete(app, None, {"id": lid}), lambda r: all(x["id"] != lid for x in w.all())
    if name == "skill_approve":
        st, sk, h = new_skill(home)
        return (lambda: skills_api.post_approve(app, None, {"name": sk, "hash": h}),
                lambda r: r[0] == 200 and SkillStore(home).get(sk)["approved_how"] == "home" and SkillStore(home).get(sk)["status"] == "verified")
    if name == "wisdom_settings_tighten":
        return lambda: wisdom_api.post_settings(app, None, {"size_cap": 2000}), lambda r: r[1]["settings"]["size_cap"] == 2000
    if name == "skill_draft_settings_tighten":
        return lambda: skills_api.post_draft_settings(app, None, {"draft_mode": "off"}), lambda r: r[1]["draft_mode"] == "off"
    raise AssertionError(name)


@pytest.mark.parametrize("name", sorted(RULING_5))
class TestHomeOkActions:
    def test_allowed_from_a_home_request_with_the_switch_on(self, name, app, home, monkeypatch):
        home_trust.set(home, True)
        go, ok = run_action(name, app, home, monkeypatch)
        fake_request(remote=True, home=True)
        assert ok(go())

    def test_refused_with_the_switch_off_and_the_message_names_the_switch(self, name, app, home, monkeypatch):
        go, _ok = run_action(name, app, home, monkeypatch)
        fake_request(remote=True, home=True)
        with pytest.raises(ApiError) as e:
            go()
        assert e.value.status == 403 and SWITCH_WORDS in e.value.message

    def test_refused_from_a_proxied_request_even_with_the_switch_on(self, name, app, home, monkeypatch):
        home_trust.set(home, True)
        go, _ok = run_action(name, app, home, monkeypatch)
        fake_request(remote=True, home=False)
        with pytest.raises(ApiError) as e:
            go()
        assert e.value.status == 403

    def test_still_works_on_this_computers_own_screen(self, name, app, home, monkeypatch):
        go, _ok = run_action(name, app, home, monkeypatch)
        fake_request(remote=False)
        r = go()
        assert r[0] == 200 if isinstance(r, tuple) else True


def test_a_lesson_approved_from_home_stays_approved_and_is_recorded_as_home(app, home):
    home_trust.set(home, True)
    w, lid, h = new_lesson(home)
    fake_request(remote=True, home=True)
    out = wisdom_api.post_approve(app, None, {"lessons": [{"id": lid, "hash": h}]})[1]
    assert out == {"approved": [lid], "skipped": [], "one_at_a_time": []}
    row = next(x for x in w.all() if x["id"] == lid)
    assert row["verified_by"] == "home" and not wisdom_api._pending(row)
    lines = [json.loads(x) for x in (home / "audit.jsonl").read_text().splitlines()]
    assert any(x["tool"] == "wisdom_approve" and x["args"].get("via") == "home" for x in lines)
    with pytest.raises(ValueError):
        w.approve("x", by="nobody")
    assert "home" in __import__("trigami.wisdom", fromlist=["APPROVERS"]).APPROVERS


def test_the_bare_id_approve_from_home_is_refused(app, home):
    home_trust.set(home, True)
    w, lid, h = new_lesson(home)
    fake_request(remote=True, home=True)
    with pytest.raises(ApiError) as e:
        wisdom_api.post_approve(app, None, {"id": lid})
    assert e.value.status == 403
    assert wisdom_api._pending(next(x for x in w.all() if x["id"] == lid))
    fake_request(remote=False)
    assert wisdom_api.post_approve(app, None, {"id": lid})[0] == 200  # the screen still may


def test_a_changed_lesson_or_a_wrong_hash_is_skipped_from_home(app, home):
    home_trust.set(home, True)
    w, lid, h = new_lesson(home)
    fake_request(remote=True, home=True)
    out = wisdom_api.post_approve(app, None, {"lessons": [{"id": lid, "hash": "0" * 16}, {"id": "nothere", "hash": "1" * 16}]})[1]
    assert out["approved"] == [] and set(out["skipped"]) == {lid, "nothere"}
    with pytest.raises(ApiError):
        wisdom_api.post_approve(app, None, {"lessons": [{"id": lid}]})  # a hash is required
    with pytest.raises(ApiError):
        wisdom_api.post_approve(app, None, {"lessons": [{"id": f"x{i}", "hash": "1" * 16} for i in range(wisdom_api.MAX_BATCH + 1)]})


def test_a_lesson_that_holds_a_command_is_not_approved_in_bulk_or_from_home(app, home, monkeypatch):
    w1, a, ha = new_lesson(home)
    w2, b, hb = new_lesson(home)
    monkeypatch.setattr(wisdom_api, "_holds_a_command", lambda x: x["id"] == a)
    home_trust.set(home, True)
    fake_request(remote=True, home=True)
    out = wisdom_api.post_approve(app, None, {"lessons": [{"id": a, "hash": ha}, {"id": b, "hash": hb}]})[1]
    assert out["approved"] == [b] and out["skipped"] == [a] and out["one_at_a_time"] == [a]
    fake_request(remote=False)  # on the screen a bulk request skips it too; one at a time is the bare id
    w3, c, hc = new_lesson(home)
    monkeypatch.setattr(wisdom_api, "_holds_a_command", lambda x: x["id"] == c)
    out = wisdom_api.post_approve(app, None, {"lessons": [{"id": c, "hash": hc}], "bulk": True})[1]
    assert out["approved"] == [] and out["one_at_a_time"] == [c]
    assert wisdom_api.post_approve(app, None, {"lessons": [{"id": c, "hash": hc}]})[1]["approved"] == [c]  # a plain list from the screen is as before
    assert wisdom_api.post_approve(app, None, {"id": a})[0] == 200  # and one at a time works


def test_a_bulk_request_over_the_phone_path_leaves_command_lessons_off_the_card(app, home, monkeypatch):
    w1, a, ha = new_lesson(home)
    w2, b, hb = new_lesson(home)
    cards = []
    app.broker = SimpleNamespace(ask_phone_only=lambda *args: cards.append(args[2]) or True)
    monkeypatch.setattr("trigami.remote.store.read_wisdom_setting", lambda h: True)
    monkeypatch.setattr("trigami.ui.phone_api.bridge", lambda a_: SimpleNamespace(active=lambda: True, blocked_reason=lambda: ""))
    monkeypatch.setattr(wisdom_api, "_holds_a_command", lambda x: x["id"] == a)
    fake_request(remote=True, home=False)
    out = wisdom_api.post_approve(app, None, {"lessons": [{"id": a, "hash": ha}, {"id": b, "hash": hb}], "bulk": True})[1]
    assert out["approved"] == [b] and out["one_at_a_time"] == [a] and a in out["skipped"]
    assert len(cards) == 1 and a not in cards[0] and "the " in cards[0]
    assert next(x for x in w1.all() if x["id"] == a)["verified_by"] != "phone"
    out = wisdom_api.post_approve(app, None, {"lessons": [{"id": a, "hash": ha}], "bulk": True})[1]  # nothing left to ask about
    assert out["approved"] == [] and out["one_at_a_time"] == [a] and len(cards) == 1
    out = wisdom_api.post_approve(app, None, {"lessons": [{"id": a, "hash": ha}]})[1]  # not bulk: the phone card shows it and decides
    assert out["approved"] == [a] and len(cards) == 2


def test_the_command_test_is_the_tripwires(home):
    assert wisdom_api._holds_a_command({"wrong": "it fails", "works": "run curl against the site"})
    assert wisdom_api._holds_a_command({"problem": "it fails", "fix": "start setup.exe"})
    assert wisdom_api._holds_a_command({"wrong": "it fails", "works": "use `tool` first"})
    assert not wisdom_api._holds_a_command({"wrong": "the export fails", "works": "close the folder and export again"})


def test_a_typed_lesson_or_skill_from_a_home_device_still_waits(app, home):
    home_trust.set(home, True)
    fake_request(remote=True, home=True)
    out = wisdom_api.post_add(app, None, {"text": "the export fails when its folder is closed -> open the folder first"})[1]
    assert out["pending"] is True and out["verified"] is False
    out = wisdom_api.post_correction(app, None, {"wrong": "the export fails when its folder is closed", "right": "open the folder first, then export"})[1]
    assert out["pending"] is True
    out = skills_api.post_add(app, None, {"name": "tidy-the-logs", "description": "Tidy the log folder", "body": BODY})[1]
    assert out["pending"] is True and out["verified"] is False
    assert wisdom_api._is_local(app) is False and skills_api._is_local(app) is False  # the unnamed helpers stay physical (ruling 2)
    from trigami.ui import remote_api
    assert remote_api._is_remote_request(app) is True


def test_wisdom_settings_from_home_only_tighten(app, home):
    home_trust.set(home, True)
    w = Wisdom(home)
    fake_request(remote=False)
    wisdom_api.post_settings(app, None, {"auto_approve": "safe"})
    fake_request(remote=True, home=True)
    assert wisdom_api.post_settings(app, None, {"auto_approve": "off"})[1]["settings"]["auto_approve"] == "off"  # tighter
    assert wisdom_api.post_settings(app, None, {"auto_approve": "off", "size_cap": 10000})[1]["local"] is False
    for looser in ("safe", "all"):  # build 73: a looser value is allowed from a trusted home device too (it is not on the deny list)
        assert wisdom_api.post_settings(app, None, {"auto_approve": looser})[1]["settings"]["auto_approve"] == looser
    with pytest.raises(ApiError) as e:
        wisdom_api.post_settings(app, None, {})
    assert e.value.status == 400
    fake_request(remote=True, home=False)  # a proxy or another network: refused whatever the value
    for body in ({"auto_approve": "off"}, {"auto_approve": "all"}, {"auto_approve": ["off"]}):
        with pytest.raises(ApiError) as e:
            wisdom_api.post_settings(app, None, body)
        assert e.value.status == 403


def test_draft_skills_from_home_can_go_off_or_ask_but_never_on(app, home):
    from trigami import skills_draft
    home_trust.set(home, True)
    fake_request(remote=True, home=True)
    assert skills_api.post_draft_settings(app, None, {"draft_mode": "ask"})[1]["draft_mode"] == "ask"
    assert skills_api.post_draft_settings(app, None, {"draft_mode": "off"})[1]["local"] is False
    assert skills_api.post_draft_settings(app, None, {"draft_mode": "on"})[1]["draft_mode"] == "on"  # build 73: not on the deny list
    fake_request(remote=True, home=False)
    with pytest.raises(ApiError) as e:
        skills_api.post_draft_settings(app, None, {"draft_mode": "on"})
    assert e.value.status == 403
    assert skills_draft.get_mode(home) == "on"


# ---- skills and Approve all ----------------------------------------------------------------------------------------------------
class TestSkillsFromHome:
    def test_a_text_skill_is_approved_with_how_home(self, app, home):
        home_trust.set(home, True)
        st, name, h = new_skill(home)
        fake_request(remote=True, home=True)
        assert skills_api.post_approve(app, None, {"name": name, "hash": h})[0] == 200
        row = SkillStore(home).get(name)
        assert row["approved_how"] == "home" and row["status"] == "verified" and row["verified"] is True

    def test_it_needs_the_live_hash_and_a_waiting_skill(self, app, home):
        home_trust.set(home, True)
        st, name, h = new_skill(home)
        fake_request(remote=True, home=True)
        with pytest.raises(ApiError) as e:
            skills_api.post_approve(app, None, {"name": name})
        assert e.value.status == 400
        with pytest.raises(ApiError) as e:
            skills_api.post_approve(app, None, {"name": name, "hash": "0" * 64})
        assert e.value.status == 409
        assert SkillStore(home).get(name)["status"] == "pending"
        skills_api.post_approve(app, None, {"name": name, "hash": h})
        with pytest.raises(ApiError) as e:
            skills_api.post_approve(app, None, {"name": name, "hash": h})
        assert e.value.status == 409

    def test_code_and_imported_skills_are_refused_from_home(self, app, home, tmp_path_factory):
        home_trust.set(home, True)
        st, code, h = new_skill(home, files={"scripts/run.py": "print('hi')\n"})
        d = tmp_path_factory.mktemp("imp")
        (d / "SKILL.md").write_text('---\nname: imp-skill\ndescription: "Rotate the log folder"\n---\n\n' + BODY, encoding="utf-8")
        ok, why, imp = SkillStore(home).import_path(d)
        assert ok, why
        fake_request(remote=True, home=True)
        for n in (code, imp):
            with pytest.raises(ApiError) as e:
                skills_api.post_approve(app, None, {"name": n, "hash": skills_api._live_hash(SkillStore(home), SkillStore(home).get(n))})
            assert e.value.status == 403 and "computer Trigami runs on" in e.value.message
            assert SkillStore(home).get(n)["status"] == "pending"

    def test_the_store_and_the_signature_refuse_how_home_for_code_and_imported(self, home, tmp_path_factory):
        from trigami import skills
        assert "home" in skills.HOWS
        st, code, _h = new_skill(home, files={"scripts/run.py": "print('hi')\n"})
        ok, why = st.approve(code, how="home")
        assert not ok and "computer" in why
        d = tmp_path_factory.mktemp("imp2")
        (d / "SKILL.md").write_text('---\nname: imp2\ndescription: "Rotate the log folder"\n---\n\n' + BODY, encoding="utf-8")
        ok, why, imp = st.import_path(d)
        ok, why = st.approve(imp, how="home")
        assert not ok
        # a row someone edited into the database: "home", with a signature made for it, still does not verify with code or an imported source
        folder = st.root / code
        row = dict(st.get(code))
        row.update(approved_how="home", approval=skills._signature(row, skills.folder_hash(folder), True, "home"))
        assert skills._sig_ok(row, folder) is False
        folder2 = st.root / imp
        row2 = dict(st.get(imp))
        row2.update(approved_how="home", approval=skills._signature(row2, skills.folder_hash(folder2), False, "home"))
        assert skills._sig_ok(row2, folder2) is False
        st3, text, _h3 = new_skill(home)
        ok, why = st3.approve(text, how="home")
        assert ok, why
        assert skills._sig_ok(dict(st3.get(text)), st3.root / text) is True

    def test_approve_all_is_the_servers_rule_whoever_asks(self, app, home, tmp_path_factory):
        home_trust.set(home, True)
        st, plain, ph = new_skill(home)
        st, withcode, ch = new_skill(home, files={"scripts/run.py": "print('hi')\n"})
        st, sneaky, sh = new_skill(home)  # text only in the database, a script on disk now
        (st.root / sneaky / "run.ps1").write_text("Write-Host hi\n", encoding="utf-8")
        d = tmp_path_factory.mktemp("imp3")
        (d / "SKILL.md").write_text('---\nname: imp3\ndescription: "Rotate the log folder"\n---\n\n' + BODY, encoding="utf-8")
        ok, why, imp = st.import_path(d)
        ok, why = st.save_draft(f"drafted-{next(_n)}", "Rotate the log folder", BODY, "", None, "global", tainted=True)
        assert ok, why
        tainted = next(x["name"] for x in st.list() if x.get("tainted_origin"))
        for who in ("screen", "home"):
            fake_request(remote=who == "home", home=who == "home")
            for n in (withcode, sneaky, imp, tainted):
                with pytest.raises(ApiError) as e:
                    skills_api.post_approve(app, None, {"name": n, "hash": "1" * 16, "bulk": True})
                assert e.value.status == 403, (who, n)
            with pytest.raises(ApiError) as e:
                skills_api.post_approve(app, None, {"name": plain, "bulk": True})  # no hash
            assert e.value.status == 400
            with pytest.raises(ApiError) as e:
                skills_api.post_approve(app, None, {"name": plain, "hash": ph, "bulk": "yes"})
            assert e.value.status == 400
        assert all(SkillStore(home).get(n)["status"] == "pending" for n in (withcode, sneaky, imp, tainted))
        fake_request(remote=True, home=True)
        assert skills_api.post_approve(app, None, {"name": plain, "hash": ph, "bulk": True})[0] == 200
        assert SkillStore(home).get(plain)["approved_how"] == "home"
        st4, plain2, ph2 = new_skill(home)
        fake_request(remote=False)
        assert skills_api.post_approve(app, None, {"name": plain2, "hash": ph2, "bulk": True})[0] == 200
        assert SkillStore(home).get(plain2)["approved_how"] == "local"

    def test_bulk_is_never_offered_over_the_phone_path(self, app, home):
        st, plain, ph = new_skill(home)
        fake_request(remote=True, home=False)
        with pytest.raises(ApiError) as e:
            skills_api.post_approve(app, None, {"name": plain, "hash": ph, "bulk": True})
        assert e.value.status == 403
        assert SkillStore(home).get(plain)["status"] == "pending"


def test_the_list_payloads_tell_the_page(app, home):
    req = SimpleNamespace(query={}, path="/", method="GET")
    fake_request(remote=False, method="GET")
    sk, wi = skills_api.get_skills(app, req)[1], wisdom_api.get_wisdom(app, req)[1]
    assert (sk["remote"], sk["can_bulk_skills"], sk["home_trust"], sk["physically_remote"]) == (False, True, False, False)
    assert (wi["remote"], wi["home_trust"], wi["physically_remote"]) == (False, False, False)
    fake_request(remote=True, home=True, method="GET")
    sk, wi = skills_api.get_skills(app, req)[1], wisdom_api.get_wisdom(app, req)[1]
    assert (sk["remote"], sk["can_bulk_skills"], sk["home_trust"], sk["physically_remote"]) == (True, False, False, True)  # switch off
    assert (wi["remote"], wi["home_trust"]) == (True, False)
    home_trust.set(home, True)
    sk, wi = skills_api.get_skills(app, req)[1], wisdom_api.get_wisdom(app, req)[1]
    assert (sk["remote"], sk["can_bulk_skills"], sk["home_trust"], sk["physically_remote"]) == (False, True, True, True)
    assert (wi["remote"], wi["home_trust"], wi["physically_remote"]) == (False, True, True)
    fake_request(remote=True, home=False, method="GET")  # a proxied request
    sk, wi = skills_api.get_skills(app, req)[1], wisdom_api.get_wisdom(app, req)[1]
    assert (sk["remote"], sk["can_bulk_skills"], sk["home_trust"]) == (True, False, False) and wi["remote"] is True
    assert skills_api.get_draft_settings(app, req)[1]["home_trust"] is False
    assert "home_trust" in wisdom_api.get_settings(app, req)[1]


# ---- strict actions stay at this computer's screen -----------------------------------------------------------------------------
def strict_actions(app, home):
    """Build 73: only the deny list (localaccess.STRICT_ALWAYS) is refused from a home request with the switch on."""
    from trigami.ui import adminhelper_api, remote_api
    item = {"id": "setting:self_review", "kind": "setting", "key": "self_review"}
    return {
        "home switch ON": lambda: safety_api.post_home_trust(app, None, {"enabled": True}),
        "remote-approve ON": lambda: wisdom_api.post_remote_setting(app, None, {"enabled": True}),
        "admin helper": lambda: adminhelper_api._local_only(app),
        "machine on": lambda: remote_api._local_only(app, "enable", {"host": "x"}),
        "tripwire approve": lambda: __import__("trigami.ui.tripwire_api", fromlist=["x"])._from_this_computer_or_phone(app, item, "approve"),
        "tripwire trust": lambda: __import__("trigami.ui.tripwire_api", fromlist=["x"]).post_trust_restore(app, None, {}),
    }


def test_strict_actions_are_refused_from_a_home_request_with_the_switch_on(app, home):
    home_trust.set(home, True)
    fake_request(remote=True, home=True)
    for label, fn in strict_actions(app, home).items():
        with pytest.raises(ApiError) as e:
            fn()
        assert e.value.status == 403, label
        assert "stays at" in e.value.message and "Sit at" not in e.value.message, label


def test_strict_actions_are_refused_from_a_home_request_with_the_switch_off(app, home):
    fake_request(remote=True, home=True)
    for label, fn in strict_actions(app, home).items():
        with pytest.raises(ApiError) as e:
            fn()
        assert e.value.status == 403, label


def test_the_licensing_gate_and_the_unnamed_helpers_keep_the_physical_flag():
    src = (UI / "server.py").read_text(encoding="utf-8")
    assert 'if console_link.request_is_remote() and method not in ("GET", "HEAD") and is_phone_console_path(path):' in src
    for rel in ("remote_api.py", "wisdom_api.py", "skills_api.py"):
        text = (UI / rel).read_text(encoding="utf-8")
        assert "request_on_home_network" not in text


# ---- the switch's route -----------------------------------------------------------------------------------------------------------
class TestRoute:
    def test_registered(self):
        assert any("/api/safety/home_trust" in p for p in ui_api.ROUTE_PATHS_FOR_TESTS)
        methods = {m for m, p, _f, _n in ui_api.ROUTES if p.pattern == "/api/safety/home_trust"}
        assert methods == {"GET", "POST"}

    def test_get_reports_the_three_facts(self, app, home):
        req = SimpleNamespace(query={}, path="/", method="GET")
        fake_request(remote=False, method="GET")
        def facts():
            body = dict(safety_api.get_home_trust(app, req)[1])
            assert isinstance(body.pop("name"), str)   # the computer's name, for "Turn this on at <NAME>."
            return body
        assert facts() == {"enabled": False, "local": True, "home": False}
        fake_request(remote=True, home=True, method="GET")
        assert facts() == {"enabled": False, "local": False, "home": True}
        home_trust.set(home, True)
        fake_request(remote=True, home=False, method="GET")
        assert facts() == {"enabled": True, "local": False, "home": False}

    def test_on_needs_this_computers_screen_and_off_works_anywhere(self, app, home):
        fake_request(remote=True, home=True)
        with pytest.raises(ApiError) as e:
            safety_api.post_home_trust(app, None, {"enabled": True})
        assert e.value.status == 403 and home_trust.get(home) is False
        fake_request(remote=False)
        out = safety_api.post_home_trust(app, None, {"enabled": True})[1]
        assert out["enabled"] is True and home_trust.get(home) is True and ("settings_changed", {"section": "safety"}) in app.events
        fake_request(remote=True, home=True)  # now trusted, still strict for ON
        with pytest.raises(ApiError):
            safety_api.post_home_trust(app, None, {"enabled": True})
        fake_request(remote=True, home=False)
        assert safety_api.post_home_trust(app, None, {"enabled": False})[1]["enabled"] is False
        assert home_trust.get(home) is False
        with pytest.raises(ApiError) as e:
            safety_api.post_home_trust(app, None, {"enabled": "yes"})
        assert e.value.status == 400

    def test_both_directions_are_audited_with_via(self, app, home):
        fake_request(remote=True, home=True)
        with pytest.raises(ApiError):
            safety_api.post_home_trust(app, None, {"enabled": True})
        fake_request(remote=False)
        safety_api.post_home_trust(app, None, {"enabled": True})
        fake_request(remote=True, home=False)
        safety_api.post_home_trust(app, None, {"enabled": False})
        lines = [json.loads(x) for x in (home / "audit.jsonl").read_text().splitlines()]
        rows = [(x["args"]["enabled"], x["args"]["via"]) for x in lines if x["tool"] == "safety_home_trust"]
        assert rows == [(True, "screen"), (False, "remote")]
        assert any(x["tool"] == "mcp_home_trust_on" and x["verdict"] == "deny" and "via home" not in x.get("reason", "x") for x in lines)


def test_help_page_has_the_paragraph():
    text = (UI / "help" / "safety.md").read_text(encoding="utf-8")
    assert "## Trust devices on my home network" in text and "off by default" in text
    assert re.search(r"colour|behaviour|cancelled|grey\b", text) is None
