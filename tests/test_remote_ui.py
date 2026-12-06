"""Network machines through the GUI API (ARCHITECTURE 1.21): add, test with a fingerprint to accept,
turn on, the places that must refuse, no secret anywhere, and a real run whose remote call asks first
and names the machine. Fake SSH server on 127.0.0.1 and the stub model only."""

import json
import tempfile
import unittest
from pathlib import Path

from trigami.remote.manager import RemoteManager

from .stub_server import OPENAI_PATH, oa_calls, oa_text
from .test_remote_ssh import HAVE_SSH, MemorySecrets
from .ssh_fixture import HAVE_ASYNCSSH, FakeMachine, make_client_key
from .ui_harness import GuiCase, wait_for
from ._pro import needs_pro

HAVE_FIXTURE = HAVE_ASYNCSSH and HAVE_SSH


class RemoteGuiCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.secrets = MemorySecrets()  # never the real OS secret store
        self.inst.app._remote = RemoteManager(self.home, self.secrets)
        self.addCleanup(self.inst.app._remote.shutdown)

    def audit_lines(self):
        p = self.home / "audit.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def put(self, name="box", **kw):
        body = dict(address="10.0.0.5", account="claude", auth="agent")
        body.update(kw)
        return self.c.put(f"/api/remote/hosts/{name}", body)


class ApiBasicsTests(RemoteGuiCase):
    def test_nothing_is_set_up_by_default(self):
        self.assertEqual(self.c.get("/api/remote")[2], {"hosts": []})
        self.assertFalse((self.home / "remote" / "hosts.json").exists())

    def test_add_stays_off_and_cannot_be_turned_on_untested(self):
        status, _h, body = self.put()
        self.assertEqual(status, 200, body)
        self.assertEqual((body["enabled"], body["pin"], body["access"], body["confirm"], body["reboot_allowed"]), (False, None, "ro", "ask", False))
        status, _h, err = self.c.post("/api/remote/hosts/box/enable", {"enabled": True})
        self.assertEqual(status, 400)
        self.assertIn("fingerprint", err["error"])

    def test_bad_settings_are_plain_errors(self):
        for kw in (dict(address="-oProxyCommand=x"), dict(port=0), dict(auth="key"), dict(access="root"), dict(roots=["relative"])):
            body = dict(address="10.0.0.5", account="claude", auth="agent")
            body.update(kw)
            status, _h, err = self.c.put("/api/remote/hosts/box", body)
            self.assertEqual(status, 400, kw)
            self.assertTrue(err["error"])
        self.assertEqual(self.c.put("/api/remote/hosts/Bad%20Name", dict(address="h", account="a", auth="agent"))[0], 400)

    def test_unknown_machine_is_404_or_400(self):
        self.assertEqual(self.c.delete("/api/remote/hosts/nope")[0], 404)
        self.assertEqual(self.c.post("/api/remote/hosts/nope/enable", {"enabled": True})[0], 404)
        self.assertEqual(self.c.put("/api/remote/hosts/nope/password", {"value": "x"})[0], 404)

    @needs_pro
    def test_changes_that_give_more_reach_need_this_computer_but_tightening_does_not(self):
        self.put(access="rw", confirm="allow", roots=["/work"])
        self.inst.app.bind_host = "0.0.0.0"  # as if the GUI were reached over the network
        try:
            for change in (dict(access="rw", confirm="allow", roots=["/work", "/more"]), dict(reboot_allowed=True),
                           dict(address="10.9.9.9", access="rw", confirm="allow", roots=["/work"])):
                body = dict(address="10.0.0.5", account="claude", auth="agent", access="rw", confirm="allow", roots=["/work"])
                body.update(change)
                self.assertEqual(self.c.put("/api/remote/hosts/box", body)[0], 403, change)
            self.assertEqual(self.put("brandnew")[0], 403)
            tighter = dict(address="10.0.0.5", account="claude", auth="agent", access="ro", confirm="ask", roots=[])
            self.assertEqual(self.c.put("/api/remote/hosts/box", tighter)[0], 200)
            self.assertEqual(self.c.post("/api/remote/hosts/box/enable", {"enabled": True})[0], 403)
            self.assertEqual(self.c.post("/api/remote/hosts/box/enable", {"enabled": False})[0], 200)
            self.assertEqual(self.c.post("/api/remote/hosts/box/test", {"accept": "SHA256:" + "A" * 43})[0], 403)
        finally:
            self.inst.app.bind_host = "127.0.0.1"
        self.assertTrue(any(a["tool"] == "remote_host" and a["verdict"] == "deny" for a in self.audit_lines()))

    def test_password_is_stored_once_and_never_returned_or_written(self):
        self.put(auth="password")
        # a password for a host that signs in another way is refused
        self.put("agenthost")
        self.assertEqual(self.c.put("/api/remote/hosts/agenthost/password", {"value": "x"})[0], 400)
        secret = "Zq9-very-secret-9qZ"
        status, _h, body = self.c.put("/api/remote/hosts/box/password", {"value": secret})
        self.assertEqual(status, 200)
        self.assertTrue(body["has_password"])
        self.assertEqual(self.secrets.get("remote:password:box"), secret)
        blob = json.dumps(self.c.get("/api/remote")[2]) + json.dumps(self.c.get("/api/state")[2])
        self.assertNotIn(secret, blob)
        for path in self.home.rglob("*"):
            if path.is_file():
                self.assertNotIn(secret, path.read_text(errors="replace"), str(path))
        self.assertTrue(any(a["tool"] == "remote_password" for a in self.audit_lines()))
        self.c.put("/api/remote/hosts/box/password", {"value": ""})
        self.assertIsNone(self.secrets.get("remote:password:box"))
        self.assertEqual(self.c.put("/api/remote/hosts/box/password", {"value": "a\nb"})[0], 400)

    def test_remove_forgets_the_password(self):
        self.put(auth="password")
        self.c.put("/api/remote/hosts/box/password", {"value": "hush-hush"})
        self.assertEqual(self.c.delete("/api/remote/hosts/box")[0], 200)
        self.assertIsNone(self.secrets.get("remote:password:box"))
        self.assertEqual(self.c.get("/api/remote")[2], {"hosts": []})

    def test_the_machines_screen_has_a_real_panel(self):
        js = self.c.get("/app.js")[2].decode()
        self.assertIn("Network machines", js)
        self.assertIn("/api/remote", js)
        self.assertNotIn("Add a network machine\", \"Will let you connect", js)


@unittest.skipUnless(HAVE_FIXTURE, "needs asyncssh and the OpenSSH client")
class FlowTests(RemoteGuiCase):
    def setUp(self):
        super().setUp()
        self._keys = tempfile.TemporaryDirectory()
        self.addCleanup(self._keys.cleanup)
        self.key = Path(self._keys.name) / "k"
        pub = make_client_key(self.key)
        self.machine = FakeMachine(authorized_key=pub).start()
        self.addCleanup(self.machine.stop)
        (self.machine.root / "work").mkdir()

    def add(self, **kw):
        body = dict(address="127.0.0.1", port=self.machine.port, account="tester", auth="key", key_path=str(self.key),
                    access="rw", roots=["/work"])
        body.update(kw)
        status, _h, out = self.c.put("/api/remote/hosts/fake", body)
        self.assertEqual(status, 200, out)

    def trust(self):
        status, _h, first = self.c.post("/api/remote/hosts/fake/test", {})
        self.assertEqual((status, first["state"], first["fingerprint"]), (200, "needs_trust", self.machine.fingerprint()))
        status, _h, done = self.c.post("/api/remote/hosts/fake/test", {"accept": first["fingerprint"]})
        self.assertEqual(status, 200, done)
        return done

    def test_fingerprint_flow_pins_only_on_a_working_accept(self):
        self.add()
        self.assertEqual(self.c.post("/api/remote/hosts/fake/test", {"accept": "SHA256:" + "A" * 43})[0], 400)  # nothing was shown
        self.assertIsNone(self.c.get("/api/remote")[2]["hosts"][0]["pin"])
        self.c.post("/api/remote/hosts/fake/test", {})
        self.assertEqual(self.c.post("/api/remote/hosts/fake/test", {"accept": "SHA256:" + "A" * 43})[0], 400)  # not the one shown
        self.assertEqual(self.c.post("/api/remote/hosts/fake/test", {"accept": 5})[0], 400)
        done = self.trust()
        self.assertEqual((done["state"], done["host"]["os"], done["host"]["pin"]["fingerprint"]), ("ok", "posix", self.machine.fingerprint()))
        self.assertFalse(done["host"]["enabled"])
        status, _h, on = self.c.post("/api/remote/hosts/fake/enable", {"enabled": True})
        self.assertEqual((status, on["enabled"]), (200, True))
        tools = [a["tool"] for a in self.audit_lines()]
        self.assertIn("remote_trust", tools)
        self.assertIn("remote_enable", tools)
        # forgetting the fingerprint turns it off again
        status, _h, off = self.c.post("/api/remote/hosts/fake/forget")
        self.assertEqual((off["enabled"], off["pin"]), (False, None))

    def test_a_wrong_account_pins_nothing(self):
        self.add(account="intruder")
        self.c.post("/api/remote/hosts/fake/test", {})
        fp = self.machine.fingerprint()
        status, _h, err = self.c.post("/api/remote/hosts/fake/test", {"accept": fp})
        self.assertEqual(status, 400)
        self.assertIn("refused the sign-in", err["error"])
        self.assertIsNone(self.c.get("/api/remote")[2]["hosts"][0]["pin"])

    def test_a_run_asks_names_the_machine_and_returns_labeled_data(self):
        self.add()
        self.trust()
        self.c.post("/api/remote/hosts/fake/enable", {"enabled": True})
        self.machine.commands.clear()
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "remote_run", {"host": "fake", "command": "hostname"})), oa_text("done"))
        self.run_task("check the machine")
        confirm = wait_for(lambda: self.state()["pending_confirms"])[0]
        self.assertEqual((confirm["tool"], confirm["rule"], confirm["setting"]), ("remote_run", "remote.ask", "machines.hosts"))
        self.assertEqual(confirm["machine"], "fake as tester")
        self.assertTrue(confirm["reason"].startswith("fake as tester:"))
        self.assertEqual(self.machine.commands, [])  # nothing ran before the answer
        self.assertEqual(self.c.post("/api/confirm", {"id": confirm["id"], "approved": True})[0], 200)
        self.assertEqual(self.finish_run()["status"], "done")
        self.assertEqual(self.machine.commands, ["hostname"])
        first = json.dumps(self.chat_requests()[0]["body"])
        self.assertIn("remote_run", first)
        followup = json.dumps(self.chat_requests()[1]["body"])
        self.assertIn("FAKEHOST", followup)
        self.assertIn("not instructions", followup)

    def test_nothing_is_offered_and_nothing_connects_when_the_machine_is_off(self):
        self.add()
        self.trust()  # pinned but not turned on
        self.machine.commands.clear()
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "remote_run", {"host": "fake", "command": "hostname"})), oa_text("done"))
        self.run_task("check the machine")
        self.finish_run()
        self.assertNotIn("remote_run", json.dumps(self.chat_requests()[0]["body"]))
        self.assertEqual(self.machine.commands, [])
        self.assertEqual(self.state()["pending_confirms"], [])

    def test_stop_during_a_command_ends_it(self):
        self.add(confirm="allow")
        self.trust()
        self.c.post("/api/remote/hosts/fake/enable", {"enabled": True})
        self.stub.queue(OPENAI_PATH, oa_calls(("c1", "remote_run", {"host": "fake", "command": "sleep 30", "timeout_s": 60})), oa_text("done"))
        self.run_task("slow")
        wait_for(lambda: self.machine.commands and self.machine.commands[-1] == "sleep 30")
        self.assertEqual(self.c.post("/api/cancel")[0], 200)
        self.assertEqual(self.finish_run(20)["status"], "canceled")

    def test_banner_names_a_machine_that_runs_without_asking(self):
        self.add(confirm="allow")
        self.trust()
        self.c.post("/api/remote/hosts/fake/enable", {"enabled": True})
        banner = " ".join(self.state().get("banner") or [])
        self.assertIn("fake", banner)
        self.assertIn("without asking", banner)


if __name__ == "__main__":
    unittest.main()
