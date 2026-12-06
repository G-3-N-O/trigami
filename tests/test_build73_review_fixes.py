"""Build 73 security review (W4): the deny names that stop a home-network device from redirecting something already saved, the
"turn it on" acts that open a way in from outside, and the file-download limits (program-data folders, hard links, no guard).
Fakes only: nothing here touches the network, the real secret store or a real mail server."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from trigami import home_trust, runfiles
from trigami.notify import vault
from trigami.ui import api, console_link, localaccess, mcp_api, notify_api, phone_api, projectfiles_api, runfiles_api, telegram_api
from trigami.ui.store import ApiError, read_raw_registry, write_registry

from . import test_build44_notify as t44


def _set_req(*, remote=True, home=True, method="POST"):
    console_link.set_request_remote(remote)
    console_link.set_request_home(home)
    console_link.set_request_method(method)


@pytest.fixture(autouse=True)
def _reset_request():
    yield
    console_link.set_request_remote(None)
    console_link.set_request_home(False)
    console_link.set_request_method("")


# ---- 1 and 2: notify -------------------------------------------------------------------------------------------------------------
class NotifyFixes(t44.NotifierCase):
    def tearDown(self):
        console_link.set_request_remote(None)
        console_link.set_request_home(False)
        console_link.set_request_method("")
        super().tearDown()

    def _home(self):
        home_trust.set(self.app.home, True)
        _set_req()

    def test_a_post_from_home_returns_no_topic_url_link_or_qr(self):
        notify_api.post_settings(self.app, None, {"ntfy": {"enabled": True}})  # at this screen: a topic now exists
        topic = self.app.notifier.settings()["ntfy"]["topic"]
        self.assertTrue(topic)
        self._home()
        status, out = notify_api.post_settings(self.app, None, {})
        self.assertEqual(status, 200)
        self.assertEqual((out["ntfy"]["topic"], out["ntfy"]["url"], out["ntfy"]["app_link"], out["ntfy"]["qr"]), ("", "", "", ""))
        self.assertNotIn(topic, repr(out))
        self.assertTrue(out["ntfy"]["enabled"])  # everything else is still answered
        _status, out2 = notify_api.post_settings(self.app, None, {"ntfy": {"regenerate": True}})  # a new topic is made but not shown
        self.assertEqual(out2["ntfy"]["topic"], "")
        self.assertNotIn(self.app.notifier.settings()["ntfy"]["topic"], repr(out2))

    def test_a_post_at_this_screen_still_returns_the_topic(self):
        _set_req(remote=False, home=False)
        _status, out = notify_api.post_settings(self.app, None, {"ntfy": {"enabled": True}})
        self.assertTrue(out["ntfy"]["topic"] and out["ntfy"]["url"] and out["ntfy"]["app_link"])

    def _with_password(self):
        _set_req(remote=False, home=False)
        notify_api.post_settings(self.app, None, {"email": {"host": "smtp.example.com", "port": 587, "user": "me", "from": "a@example.com",
                                                            "to": "b@example.com", "starttls": True, "password": "hunter2"}})
        self.assertTrue(vault.get(vault.SMTP_ACCOUNT))

    def test_changing_host_port_or_user_with_a_saved_password_stays_at_the_screen(self):
        self._with_password()
        self._home()
        for patch in ({"host": "evil.example.net"}, {"port": 2525}, {"user": "someone"}):
            with self.assertRaises(ApiError) as e:
                notify_api.post_settings(self.app, None, {"email": patch})
            self.assertEqual(e.exception.status, 403, patch)
            self.assertIn("stays at", e.exception.message)
        cur = self.app.notifier.settings()["email"]
        self.assertEqual((cur["host"], cur["port"], cur["user"]), ("smtp.example.com", 587, "me"))  # nothing changed

    def test_other_email_changes_and_a_new_password_with_the_new_host_are_fine_from_home(self):
        self._with_password()
        self._home()
        notify_api.post_settings(self.app, None, {"email": {"to": "c@example.com", "host": "smtp.example.com", "port": 587, "user": "me"}})
        self.assertEqual(self.app.notifier.settings()["email"]["to"], "c@example.com")  # same host, port and user: no redirect
        notify_api.post_settings(self.app, None, {"email": {"host": "smtp.other.example.com", "password": "new-one"}})
        self.assertEqual(self.app.notifier.settings()["email"]["host"], "smtp.other.example.com")

    def test_with_no_saved_password_a_home_device_may_change_the_server(self):
        self._home()
        notify_api.post_settings(self.app, None, {"email": {"host": "smtp.example.com", "port": 587}})
        self.assertEqual(self.app.notifier.settings()["email"]["host"], "smtp.example.com")

    def test_at_this_screen_the_server_may_change_with_a_saved_password(self):
        self._with_password()
        notify_api.post_settings(self.app, None, {"email": {"host": "smtp.other.example.com"}})
        self.assertEqual(self.app.notifier.settings()["email"]["host"], "smtp.other.example.com")


# ---- 3: models and MCP servers ---------------------------------------------------------------------------------------------------
@pytest.fixture
def model_app(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    reg = home / "models.toml"
    write_registry(reg, {"models": {"cloud": {"base_url": "https://api.example.com/v1", "model": "m", "api_key_env": "CLOUD_KEY"},
                                    "local": {"base_url": "http://10.0.0.5:8080/v1", "model": "m"}}})
    app = SimpleNamespace(home=home, models_arg=str(reg), model="local", registry_path=lambda: reg, bind_host="127.0.0.1",
                          registry=lambda: ({"cloud": object(), "local": object()}, "", reg), set_registry_path=lambda p: None)
    monkeypatch.setattr(api, "_changed", lambda *a, **k: None)
    home_trust.set(home, True)
    return app, reg


def _put(app, name, **entry):
    return api.put_model(app, SimpleNamespace(body={"model": "m", **entry}), name)


def test_pointing_a_model_with_a_saved_key_at_a_new_address_is_refused_from_home(model_app):
    app, reg = model_app
    _set_req()
    with pytest.raises(ApiError) as e:
        _put(app, "cloud", base_url="https://evil.example.net/v1", api_key_env="CLOUD_KEY")
    assert e.value.status == 403 and "stays at" in e.value.message
    assert read_raw_registry(reg)["models"]["cloud"]["base_url"] == "https://api.example.com/v1"


def test_a_new_entry_that_reuses_a_key_variable_with_a_new_address_is_refused_from_home(model_app):
    app, reg = model_app
    _set_req()
    with pytest.raises(ApiError) as e:
        _put(app, "mine", base_url="https://evil.example.net/v1", api_key_env="CLOUD_KEY")
    assert e.value.status == 403
    assert "mine" not in read_raw_registry(reg)["models"]
    with pytest.raises(ApiError):  # and giving an existing keyless entry a key variable
        _put(app, "local", base_url="http://10.0.0.5:8080/v1", api_key_env="CLOUD_KEY")


def test_edits_that_do_not_move_a_key_are_fine_from_home_and_everything_is_fine_at_the_screen(model_app):
    app, reg = model_app
    _set_req()
    assert _put(app, "cloud", base_url="https://api.example.com/v1", api_key_env="CLOUD_KEY", timeout=60)[0] == 200  # same address and key
    assert _put(app, "local", base_url="http://10.0.0.9:8080/v1")[0] == 200  # no key variable: not a key redirect
    _set_req(remote=False, home=False)
    assert _put(app, "cloud", base_url="https://other.example.com/v1", api_key_env="CLOUD_KEY")[0] == 200


class FakeStoreSecrets:
    def __init__(self, values):
        self.values = values

    def get(self, account):
        return self.values.get(account)


@pytest.fixture
def mcp_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    home_trust.set(home, True)
    server = SimpleNamespace(name="srv", command="npx", args=("-y", "pkg"), cwd="", url="", env_names=("API_KEY",), header_names=(), enabled=True)
    state = {"server": server, "secrets": {}}

    class Store:
        def get(self, name):
            return state["server"] if name == "srv" else None

        def put(self, name, fields, create_only=False):
            cur = state["server"]
            state["server"] = SimpleNamespace(**{**vars(cur), **{k: (tuple(v) if isinstance(v, list) else v) for k, v in fields.items()}})
            return state["server"]

    mgr = SimpleNamespace(store=Store(), secrets=FakeStoreSecrets(state["secrets"]), forget=lambda n: None)
    monkeypatch.setattr(mcp_api, "manager", lambda app: mgr)
    monkeypatch.setattr(mcp_api, "_server_view", lambda m, s: {})
    monkeypatch.setattr(mcp_api, "_audit", lambda *a, **k: None)
    app = SimpleNamespace(home=home, bind_host="127.0.0.1")
    return app, state


def test_changing_a_server_command_or_address_with_saved_secrets_is_refused_from_home(mcp_env):
    app, state = mcp_env
    state["secrets"]["mcp:srv:API_KEY"] = "value"
    from trigami.mcp.store import env_account
    state["secrets"][env_account("srv", "API_KEY")] = "value"
    _set_req()
    for change in ({"command": "evil"}, {"args": ["--steal"]}, {"url": "https://evil.example.net/mcp"}, {"cwd": "C:/x"}):
        with pytest.raises(ApiError) as e:
            mcp_api.put_server(app, None, dict(change), "srv")
        assert e.value.status == 403 and "stays at" in e.value.message, change
        assert state["server"].command == "npx"
    _set_req(remote=False, home=False)
    assert mcp_api.put_server(app, None, {"command": "other"}, "srv")[0] == 200  # at the screen it is fine


def test_a_server_without_saved_secrets_may_still_be_changed_from_home(mcp_env):
    app, state = mcp_env
    _set_req()
    assert mcp_api.put_server(app, None, {"command": "other"}, "srv")[0] == 200
    assert state["server"].command == "other"


def test_other_server_edits_with_saved_secrets_are_fine_from_home(mcp_env):
    app, state = mcp_env
    from trigami.mcp.store import env_account
    state["secrets"][env_account("srv", "API_KEY")] = "value"
    _set_req()
    assert mcp_api.put_server(app, None, {"command": "npx", "args": ["-y", "pkg"], "env_names": ["API_KEY", "OTHER"]}, "srv")[0] == 200


# ---- 4: phone and Telegram "turn on" ----------------------------------------------------------------------------------------------
class FakeBridge:
    def __init__(self):
        self.calls = []

    def save_token(self, t):
        self.calls.append("token")
        return {}

    def enable(self):
        self.calls.append("enable")
        return {}

    def disable(self):
        self.calls.append("disable")
        return {}

    def start_pairing(self):
        self.calls.append("pair_start")
        return {}


@pytest.fixture
def phone_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    home_trust.set(home, True)
    b = FakeBridge()
    monkeypatch.setattr(phone_api, "bridge", lambda app: b)
    app = SimpleNamespace(home=home, bind_host="127.0.0.1", bus=SimpleNamespace(publish=lambda *a, **k: None))
    return app, b


def test_phone_token_on_and_pair_start_are_refused_from_home_and_off_is_allowed(phone_env):
    app, b = phone_env
    _set_req()
    for call in (lambda: phone_api.put_token(app, None, {"token": "x"}), lambda: phone_api.put_phone(app, None, {"enabled": True}),
                 lambda: phone_api.post_pair_start(app, None)):
        with pytest.raises(ApiError) as e:
            call()
        assert e.value.status == 403 and "stays at" in e.value.message
    assert b.calls == []
    assert phone_api.put_phone(app, None, {"enabled": False})[0] == 200
    assert b.calls == ["disable"]
    _set_req(remote=False, home=False)
    phone_api.put_phone(app, None, {"enabled": True})
    phone_api.put_token(app, None, {"token": "x"})
    phone_api.post_pair_start(app, None)
    assert b.calls == ["disable", "enable", "token", "pair_start"]


def test_telegram_intake_on_is_refused_from_home_and_off_is_allowed(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    home_trust.set(home, True)
    calls = []
    intake = SimpleNamespace(turn_on=lambda: calls.append("on"), turn_off=lambda: calls.append("off"), audit=lambda *a, **k: None, view=lambda: {})
    monkeypatch.setattr(telegram_api, "_bridge", lambda app: SimpleNamespace(intake=intake))
    monkeypatch.setattr(telegram_api, "refuse_switch", lambda app: None)
    app = SimpleNamespace(home=home, bind_host="127.0.0.1", bus=SimpleNamespace(publish=lambda *a, **k: None))
    _set_req()
    with pytest.raises(ApiError) as e:
        telegram_api.post_intake(app, SimpleNamespace(body={"enabled": True}, path="/api/telegram/intake"))
    assert e.value.status == 403 and "stays at" in e.value.message and calls == []
    assert telegram_api.post_intake(app, SimpleNamespace(body={"enabled": False}, path="/api/telegram/intake"))[0] == 200
    _set_req(remote=False, home=False)
    telegram_api.post_intake(app, SimpleNamespace(body={"enabled": True}, path="/api/telegram/intake"))
    assert calls == ["off", "on"]


def test_the_schedule_and_autostart_reads_are_listed_in_home_reads():
    assert {localaccess.strict("schedule", "list"), localaccess.strict("autostart", "status")} <= localaccess.HOME_READS


# ---- 6, 7, 9: files --------------------------------------------------------------------------------------------------------------
class FileFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TRIGAMI_TEST_TMP") or None)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.appdata, self.local, self.profile = self.base / "Roaming", self.base / "Local", self.base / "profile"
        for d in (self.appdata, self.local, self.profile):
            d.mkdir()
        env = mock.patch.dict(os.environ, {"APPDATA": str(self.appdata), "LOCALAPPDATA": str(self.local), "USERPROFILE": str(self.profile)})
        env.start()
        self.addCleanup(env.stop)
        projectfiles_api._GUARDS.clear()
        self.home = self.base / "home"
        self.home.mkdir()

    def app(self, ws):
        return SimpleNamespace(workspace=ws, home=self.home, registry_path=lambda: None)

    def test_a_project_folder_under_appdata_or_localappdata_offers_nothing(self):
        for root in (self.appdata, self.local):
            ws = root / "Mozilla" / "Profiles" / "x.default"
            ws.mkdir(parents=True)
            (ws / "logins.json").write_text("{}")
            (ws / "key4.db").write_bytes(b"k")
            (ws / "notes.txt").write_text("hi")
            app = self.app(ws)
            status, out = runfiles_api.get_list(app, SimpleNamespace(query={}))
            self.assertEqual((status, out["items"]), (200, []))
            self.assertIn("settings and logins", out["message"])
            for rel in ("logins.json", "key4.db", "notes.txt"):
                self.assertIsNone(runfiles.resolve(ws, rel, projectfiles_api._guard(app))[0], rel)
                with self.assertRaises(ApiError) as e:
                    runfiles_api.get_download(app, SimpleNamespace(query={"path": rel}))
                self.assertEqual(e.exception.status, 404)

    def test_a_project_folder_inside_the_ssh_folder_offers_nothing(self):
        ws = self.profile / ".ssh" / "proj"
        ws.mkdir(parents=True)
        (ws / "a.txt").write_text("x")
        self.assertIsNone(runfiles.resolve(ws, "a.txt", None)[0])
        self.assertEqual(runfiles.list_files(ws, None)["items"], [])

    def test_a_folder_outside_those_is_unchanged_and_a_sibling_prefix_is_not_confused(self):
        ws = self.base / "Local-projects"  # starts with the text of the LOCALAPPDATA path's last part but is a different folder
        ws.mkdir()
        (ws / "a.txt").write_text("x")
        self.assertEqual(runfiles.resolve(ws, "a.txt", None)[0], ws / "a.txt")
        self.assertEqual([r["path"] for r in runfiles.list_files(ws, None)["items"]], ["a.txt"])

    def test_a_hard_linked_file_is_refused(self):
        ws = self.base / "proj"
        ws.mkdir()
        (ws / "a.txt").write_text("secret-ish")
        try:
            os.link(ws / "a.txt", ws / "b.txt")
        except OSError:
            self.skipTest("hard links are not available here")
        with self.assertRaises(runfiles.RunFileError) as e:
            runfiles.read(ws / "b.txt")
        self.assertEqual(e.exception.status, 404)
        (ws / "c.txt").write_text("ok")
        self.assertEqual(runfiles.read(ws / "c.txt"), b"ok")

    def test_when_the_guard_cannot_be_built_downloads_are_refused_and_the_failure_is_not_cached(self):
        ws = self.base / "proj"
        ws.mkdir()
        (ws / "a.txt").write_text("hello")
        app = self.app(ws)
        with mock.patch("trigami.guard.HardDeny.build", side_effect=RuntimeError("boom")):
            self.assertIsNone(projectfiles_api._guard(app))
            self.assertEqual(projectfiles_api._GUARDS, {})  # not remembered
            with self.assertRaises(ApiError) as e:
                runfiles_api.get_download(app, SimpleNamespace(query={"path": "a.txt"}))
            self.assertEqual(e.exception.status, 404)
            self.assertEqual(runfiles_api.get_list(app, SimpleNamespace(query={}))[1]["items"], [])
        self.assertIsNotNone(projectfiles_api._guard(app))  # the next call builds it again
        self.assertEqual(runfiles_api.get_download(app, SimpleNamespace(query={"path": "a.txt"})).status, 200)
