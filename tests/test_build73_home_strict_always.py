"""Build 73 (1.14.1), item 137: with "Trust devices on my home network" ON, a signed-in home-network device counts as this computer's own
screen for everything EXCEPT the short named list `localaccess.STRICT_ALWAYS` (and a GET only where `localaccess.HOME_READS` says so).

Because a name that is missing from the list is ALLOWED from home, a typo would fail open: so the set is pinned exactly, every entry must
be emitted by a real call site (found by scanning the source), and the two modules that are wholly on the list (the admin helper and
remote access) are pinned name by name."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from trigami import home_trust
from trigami.ui import console_link, localaccess, localonly
from trigami.ui.store import ApiError

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "trigami" / "ui"

EXPECTED = {
    "mcp:home_trust_on", "mcp:tripwire_approve", "mcp:tripwire_delete", "mcp:tripwire_trust",
    "adminhelper:admin_helper",
    "mcp:notify_settings_view",
    "remote:setting", "remote:setup", "remote:host", "remote:trust", "remote:enable", "remote:password", "remote:scratch_remove",
    "mcp:wisdom_remote_setting",
    "mcp:phone_token", "mcp:phone_on", "mcp:phone_pair_start", "telegram:intake_on",
    "mcp:notify_email_redirect", "mcp:model_key_redirect", "mcp:server_secret_redirect",
    "vault:switch_on", "vault:switches_on", "vault:unlock_all", "vault:level_raise", "vault:delete_all",   # build 77, group 6
    "update:install",   # build 83, group 7
    "braveheart:on", "braveheart:lines", "braveheart:windows_admin",   # build 84, group 8
}


def _calls(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            f = node.func
            yield (f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")), node


def _const(node, i):
    return node.args[i].value if len(node.args) > i and isinstance(node.args[i], ast.Constant) and isinstance(node.args[i].value, str) else None


def emitted_names() -> dict[str, set[str]]:
    """{file name: every literal decision name its call sites produce}."""
    out: dict[str, set[str]] = {}
    for path in sorted(UI.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        own_prefix = None  # a module that defines its own `_local_only` makes names with strict("<module>", ...)
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef) and fn.name in ("_local_only", "_local"):
                for n in ast.walk(fn):
                    if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "strict" and _const(n, 0):
                        own_prefix = _const(n, 0)
        uses_mcp = path.name == "mcp_api.py" or "mcp_api import _local_only" in text or "import _local_only as lo" in text
        names = out.setdefault(path.name, set())
        for name, node in _calls(path):
            if name == "strict" and _const(node, 0) and _const(node, 1):
                names.add(f"{_const(node, 0)}:{_const(node, 1)}")
            elif name in ("_local_only", "_local") and _const(node, 1):
                prefix = own_prefix or ("mcp" if uses_mcp else None)
                if prefix:
                    names.add(f"{prefix}:{_const(node, 1)}")
            elif name == "_run" and path.name == "phone_api.py" and _const(node, 1):  # phone_api builds f"phone_{what}"
                names.add(f"mcp:phone_{_const(node, 1)}")
            elif name == "_from_this_computer_or_phone" and _const(node, 2):  # tripwire_api builds f"tripwire_{what}"
                names.add(f"mcp:tripwire_{_const(node, 2)}")
    return out


def test_strict_always_is_pinned_to_the_exact_expected_set():
    assert isinstance(localaccess.STRICT_ALWAYS, dict)
    assert set(localaccess.STRICT_ALWAYS) == EXPECTED
    assert not hasattr(localaccess, "HOME_OK")


def test_every_entry_is_emitted_by_a_real_call_site_so_a_typo_cannot_fail_open():
    seen = set().union(*emitted_names().values())
    missing = set(localaccess.STRICT_ALWAYS) - seen
    assert not missing, f"no call site produces {sorted(missing)}"


def test_every_entry_is_a_plain_sentence_that_says_where_it_stays():
    for name, text in localaccess.STRICT_ALWAYS.items():
        assert text.endswith(".") and "{name}" in text and "stays at" in text and "Sit at" not in text, name
        assert text.format(name="X") != text


@pytest.mark.parametrize("fname, module", [("adminhelper_api.py", "adminhelper"), ("remote_api.py", "remote")])
def test_every_name_in_the_admin_helper_and_remote_modules_is_on_the_list(fname, module):
    names = {n for n in emitted_names()[fname] if n.startswith(module + ":")}
    assert names, fname
    assert names <= set(localaccess.STRICT_ALWAYS), sorted(names - set(localaccess.STRICT_ALWAYS))
    assert {n for n in localaccess.STRICT_ALWAYS if n.startswith(module + ":")} == names  # and nothing extra


def test_the_tripwire_acts_that_the_home_switch_depends_on_are_on_the_list():
    assert {"mcp:tripwire_approve", "mcp:tripwire_delete", "mcp:tripwire_trust"} <= set(localaccess.STRICT_ALWAYS)
    assert "mcp:home_trust_on" in localaccess.STRICT_ALWAYS


def test_home_reads_names_never_overlap_the_deny_list_and_are_exact_strings():
    assert not (localaccess.HOME_READS & set(localaccess.STRICT_ALWAYS))
    assert isinstance(localaccess.HOME_READS, frozenset)
    assert all(isinstance(n, str) and n for n in localaccess.HOME_READS)


# ---- behavior ----------------------------------------------------------------------------------------------------------------
@pytest.fixture
def home(tmp_path):
    return tmp_path


@pytest.fixture
def app(home):
    return SimpleNamespace(home=home, bind_host="127.0.0.1", workspace=None, events=[], run_id=None,
                           bus=SimpleNamespace(publish=lambda *a, **k: None), broker=SimpleNamespace(), settings_for=lambda: None)


@pytest.fixture(autouse=True)
def _reset():
    yield
    console_link.set_request_remote(None)
    console_link.set_request_home(False)
    console_link.set_request_method("")


def req(*, remote=True, home=True, method="POST"):
    console_link.set_request_remote(remote)
    console_link.set_request_home(home)
    console_link.set_request_method(method)


FORMERLY_STRICT = ["plugin.shelf_api:POST /api/shelf/save-page", "office:trusted_add", "office:mode", "mcp:server", "mcp:secret",
                   "schedule:add", "desktop:switch", "graph:connect", "vault:add", "setup:basalt_install", "share:share_wake",
                   "mcp:wisdom_settings", "mcp:autostart_set", "mcp:model_edit", "mcp:memory_edit", "license_activate"]


def test_a_formerly_strict_name_is_allowed_from_a_home_post_with_the_switch_on(app, home):
    home_trust.set(home, True)
    req()
    for name in FORMERLY_STRICT:
        assert localaccess.acts_as_local(app, name) is True, name
        assert localaccess.via(app, name) == "home", name
        assert localaccess.require_local(app, name, {}) == "home"
    for old in ("phone_console_pair", "phone_console_pair_cancel", "wisdom_approve", "wisdom_delete", "skill_approve",
                "wisdom_settings_tighten", "skill_draft_settings_tighten"):
        assert localaccess.acts_as_local(app, old) is True, old  # the seven old names keep working


def test_every_deny_item_is_refused_from_home_with_the_switch_on_and_says_why(app, home):
    home_trust.set(home, True)
    req()
    for name in sorted(localaccess.STRICT_ALWAYS):
        assert localaccess.acts_as_local(app, name) is False, name
        assert localaccess.shows_local(app, name) is False, name  # pages are told "not here" as well
        with pytest.raises(ApiError) as e:
            localaccess.require_local(app, name, {})
        assert e.value.status == 403
        msg = e.value.message
        assert "stays at" in msg and "own screen" in msg and "Sit at" not in msg, name
        assert msg.startswith(localaccess.STRICT_ALWAYS[name].format(name=localonly._name())), name


def test_a_deny_item_is_allowed_on_this_computers_own_screen(app, home):
    home_trust.set(home, True)
    req(remote=False, home=False)
    for name in localaccess.STRICT_ALWAYS:
        assert localaccess.require_local(app, name, {}) == "screen"


def test_a_get_is_refused_for_a_strict_gate_but_a_listed_read_is_answered(app, home):
    home_trust.set(home, True)
    req(method="GET")
    assert localaccess.acts_as_local(app, "mcp:memory_picture_view") is False
    assert localaccess.acts_as_local(app, "plugin.shelf_api:POST /api/shelf/save-page") is False
    assert localaccess.shows_local(app, "mcp:memory_picture_view") is True  # for what a page is told
    for name in ("plugin.shelf_api:GET /api/shelf", "office:list", "vault:list", "desktop:status", "graph:status"):
        assert localaccess.acts_as_local(app, name) is True, name
    req(method="HEAD")
    assert localaccess.acts_as_local(app, "mcp:memory_picture_view") is False
    req(method="GET")
    assert localaccess.acts_as_local(app, "mcp:notify_settings_view") is False  # a secret on a GET stays off


def test_with_the_switch_off_everything_is_refused_from_home(app, home):
    req()
    for name in FORMERLY_STRICT + sorted(localaccess.STRICT_ALWAYS):
        assert localaccess.acts_as_local(app, name) is False, name
    with pytest.raises(ApiError) as e:
        localaccess.require_local(app, "mcp:server", {})
    assert "Trust devices on my home network" in e.value.message and "Sit at" not in e.value.message


def test_a_proxy_or_another_network_is_refused_even_with_the_switch_on(app, home):
    home_trust.set(home, True)
    req(home=False)
    for name in FORMERLY_STRICT:
        assert localaccess.acts_as_local(app, name) is False, name
    with pytest.raises(ApiError) as e:
        localaccess.require_local(app, "mcp:server", {})
    assert "proxy" in e.value.message and "another network" in e.value.message


def test_the_switch_can_go_off_from_home_but_never_on(app, home):
    from trigami.ui import safety_api
    home_trust.set(home, True)
    req()
    assert safety_api.post_home_trust(app, None, {"enabled": False})[1]["enabled"] is False
    with pytest.raises(ApiError) as e:
        safety_api.post_home_trust(app, None, {"enabled": True})
    assert e.value.status == 403 and "stays at" in e.value.message and home_trust.get(home) is False


def test_remote_machine_and_admin_helper_routes_are_refused_from_home(app, home):
    from trigami.ui import adminhelper_api, remote_api
    home_trust.set(home, True)
    req()
    with pytest.raises(ApiError):
        adminhelper_api._local_only(app)
    for what in ("setting", "setup", "host", "trust", "enable", "password", "scratch_remove"):
        with pytest.raises(ApiError):
            remote_api._local_only(app, what, {})
    with pytest.raises(ApiError):
        from trigami.ui import notify_api
        console_link.set_request_method("GET")
        notify_api.get_settings(app, None)


def test_a_new_secret_may_be_stored_from_home(app, home):
    from trigami.ui import mcp_api
    home_trust.set(home, True)
    req()
    mcp_api._local_only(app, "secret", {"server": "x"})  # does not raise: storing a NEW secret is not on the list


def test_the_shared_helpers_keep_their_physical_meaning(app, home):
    from trigami.ui import remote_api, skills_api, wisdom_api
    home_trust.set(home, True)
    req()
    assert remote_api._is_remote_request(app) is True
    assert wisdom_api._is_local(app) is False and skills_api._is_local(app) is False


def test_schedule_and_autostart_pages_follow_the_new_rule(app, home):
    from trigami.ui import autostart_api, schedule_api
    home_trust.set(home, True)
    req(method="GET")
    assert schedule_api.get_list.__module__  # the read check is shows_local with a schedule name
    assert localaccess.shows_local(app, localaccess.strict("schedule", "list")) is True
    assert localaccess.shows_local(app, localaccess.strict("autostart", "status")) is True
    home_trust.set(home, False)
    assert localaccess.shows_local(app, localaccess.strict("schedule", "list")) is False
    assert autostart_api.get_autostart  # imported fine
