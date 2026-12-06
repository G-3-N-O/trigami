"""Continue with ChatGPT: the sign-in flow, token storage and refresh, the Responses provider, the registry entry,
the fallback wiring and the GUI routes, all against a fake OpenAI on 127.0.0.1 (an OS-picked port). Never the real
OpenAI, a real model, or the lab ports."""

import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami.fallback import CappedProvider, DayCounter, FallbackConfig, FallbackProvider, wrap_provider
from trigami.providers import chatgpt as cg
from trigami.providers.base import ProviderError
from trigami.providers.chatgpt_auth import (
    CHUNK, DYNAMIC_CLIENT, PLAN_SCOPE, SCOPES, AuthError, ChatGptAuth, Endpoints, TransientAuthError, Vault,
    open_secret_store, verify_id_token,
)
from trigami.registry import RegistryError, _parse_entry

from .chatgpt_fake import FULL_SCOPE, FakeOpenAI, FakeStore
from .ui_harness import GuiCase, wait_for

TOOLS = [{"name": "read_file", "description": "Read a file.", "parameters": {"properties": {"path": {}}}}]


class Rig(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = FakeOpenAI().start()

    @classmethod
    def tearDownClass(cls):
        cls.fx.stop()

    def setUp(self):
        fx = self.fx
        fx.__init__.__func__  # (the server is shared; reset only its mutable state)
        fx.sub, fx.email, fx.scope, fx.expires_in = "user-1", "sam@example.test", FULL_SCOPE, 3600
        fx.aud_override = fx.nonce_override = fx.state_override = None
        fx.sign_key = fx.key
        fx.codes.clear(); fx.valid_rt.clear(); fx.access_ok.clear(); fx.requests.clear(); fx.authorizations.clear()
        fx.responses_queue.clear(); fx.callback_extra = {}
        fx.refresh_status, fx.refresh_error, fx.revoke_status = 200, "refresh_token_reused", 200
        fx.reply_text = "hello from the fake plan"
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.store = FakeStore()
        self.now = [time.time()]
        self.auth = self.make_auth()

    def make_auth(self):
        return ChatGptAuth(self.home, self.store, endpoints=self.fx.endpoints(), clock=lambda: self.now[0],
                           sleep=lambda s: None)

    def sign_in(self, auth=None, *, reauth="", force_consent=False, opener=None):
        auth = auth or self.auth
        att = auth.new_attempt(reauth=reauth, force_consent=force_consent)
        att.start(opener or self.fx.opener())
        att.wait(15)
        return att

    def all_text(self) -> str:
        """Everything on disk under the config home, plus every audit/stdout-style sink we can inspect."""
        out = []
        for p in self.home.rglob("*"):
            if p.is_file():
                out.append(p.read_bytes().decode("utf-8", "replace"))
        return "\n".join(out)


def entry(**kw):
    raw = {"protocol": "chatgpt", "model": "default", "tool_mode": "text", "timeout": 30}
    raw.update(kw)
    return _parse_entry("chatgpt-plan", raw)


class VaultTests(unittest.TestCase):
    def test_big_records_are_chunked_under_the_store_limit(self):
        store = FakeStore()
        v = Vault(store)
        doc = {"id_token": "x" * 3000, "refresh_token": "y" * 2000}
        v.put("acct-a", doc)
        self.assertEqual(v.get("acct-a"), doc)
        self.assertTrue(all(len(x) <= CHUNK + 50 for x in store.data.values()))

    def test_a_crash_while_writing_keeps_the_old_record(self):
        store = FakeStore()
        v = Vault(store)
        v.put("acct-a", {"refresh_token": "OLD" * 400})
        store.fail_on = "acct-a"  # the header write fails after the new pieces were written
        with self.assertRaises(OSError):
            v.put("acct-a", {"refresh_token": "NEW" * 400})
        store.fail_on = None
        self.assertEqual(v.get("acct-a"), {"refresh_token": "OLD" * 400})

    def test_old_pieces_are_removed_after_a_good_write(self):
        store = FakeStore()
        v = Vault(store)
        v.put("acct-a", {"t": "a" * 2500})
        n1 = len(store.data)
        v.put("acct-a", {"t": "b" * 2500})
        self.assertEqual(len(store.data), n1)
        v.delete("acct-a")
        self.assertEqual(store.data, {})

    def test_no_os_store_means_no_store_never_a_file(self):
        from trigami.share import secret_store as ss
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ss, "WindowsCredentials", side_effect=OSError), \
                mock.patch("sys.platform", "win32"):
            self.assertIsNone(ss.default_store(Path(d), service="x", allow_file=False))
            self.assertEqual(list(Path(d).iterdir()), [])
        with tempfile.TemporaryDirectory() as d:
            auth = ChatGptAuth(Path(d), None)
            auth.store = auth.vault = None
            self.assertIn("never writes it to a file", auth.unavailable())
            with self.assertRaises(AuthError):
                auth.new_attempt()

    def test_open_secret_store_never_returns_a_file_store(self):
        with tempfile.TemporaryDirectory() as d:
            s = open_secret_store(Path(d))
            self.assertTrue(s is None or s.kind != "file")


class SignInTests(Rig):
    def test_first_sign_in_follows_the_documented_flow(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()) as out:
            att = self.sign_in()
        self.assertEqual(att.status, "done", att.message)
        q = self.fx.authorizations[0]
        self.assertEqual(q["client_id"], DYNAMIC_CLIENT)
        self.assertEqual(q["agent_name_hint"], "Trigami")
        self.assertEqual(q["response_type"], "code")
        self.assertEqual(q["scope"], SCOPES)
        self.assertEqual(q["resource"], self.fx.api)
        self.assertEqual(q["code_challenge_method"], "S256")
        self.assertRegex(q["ext_agent_host_id"], r"^urn:uuid:[0-9a-f-]{36}$")
        self.assertRegex(q["redirect_uri"], r"^http://127\.0\.0\.1:\d+/auth/callback$")
        self.assertNotIn("id_token_hint", q)
        for k in ("state", "nonce"):
            self.assertGreaterEqual(len(q[k]), 32)
        tok = self.fx.of("/oauth/token")[0]["form"]
        self.assertEqual(tok["client_id"], "oaiapp_test1")
        self.assertEqual(tok["grant_type"], "authorization_code")
        self.assertNotIn("client_secret", tok)
        self.assertEqual(tok["redirect_uri"], q["redirect_uri"])
        accts = self.auth.accounts()
        self.assertEqual([(a["client_id"], a["email"], a["active"], a["plan_enabled"]) for a in accts],
                         [("oaiapp_test1", "sam@example.test", True, True)])
        self.assertNotIn("SECRET", json.dumps(accts))
        # the listener never printed the code, and nothing token-like is on disk
        self.assertNotIn("code-", err.getvalue() + out.getvalue())
        self.assertNotIn("SECRET", self.all_text())
        self.assertNotIn("id_token", self.all_text())
        # the tokens are in the store, in pieces the store accepts
        self.assertIn("SECRET", "".join(self.store.data.values()))

    def test_host_id_is_stable_across_sign_ins(self):
        self.sign_in()
        self.sign_in()
        ids = {a["ext_agent_host_id"] for a in self.fx.authorizations}
        self.assertEqual(len(ids), 1)

    def test_a_wrong_state_is_ignored_and_the_attempt_times_out_cleanly(self):
        self.fx.state_override = "not-the-state"
        att = self.auth.new_attempt()
        att.start(self.fx.opener(), timeout=1.5)
        att.wait(10)
        self.assertEqual(att.status, "error")
        self.assertEqual(self.fx.of("/oauth/token"), [])
        self.assertEqual(self.auth.accounts(), [])

    def test_access_denied_stops_without_exchanging_a_code(self):
        self.fx.callback_extra = {"error": "access_denied"}
        att = self.sign_in()
        self.assertEqual(att.status, "error")
        self.assertIn("declined", att.message)
        self.assertEqual(self.fx.of("/oauth/token"), [])

    def test_id_token_checks(self):
        cases = {
            "wrong audience": lambda fx: setattr(fx, "aud_override", "oaiapp_other"),
            "wrong nonce": lambda fx: setattr(fx, "nonce_override", "forged"),
            "wrong issuer": lambda fx: setattr(fx, "issuer", "https://evil.test"),
        }
        for label, mutate in cases.items():
            with self.subTest(label):
                self.setUp()
                mutate(self.fx)
                att = self.sign_in()
                self.assertEqual(att.status, "error")
                self.assertEqual(self.auth.accounts(), [])
        self.setUp()
        from cryptography.hazmat.primitives.asymmetric import rsa
        self.fx.sign_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        att = self.sign_in()
        self.assertEqual(att.status, "error", "a forged signature must be refused")
        self.assertEqual(self.auth.accounts(), [])

    def test_expired_id_token_is_refused(self):
        att = self.auth.new_attempt()
        att.start(self.fx.opener())
        att.wait(15)
        self.assertEqual(att.status, "done")
        rec = self.auth.record("oaiapp_test1")
        with self.assertRaises(AuthError):
            verify_id_token(rec["id_token"], self.auth.jwks(), issuer=self.fx.issuer, audience="oaiapp_test1",
                            nonce=json.loads(__import__("base64").urlsafe_b64decode(
                                rec["id_token"].split(".")[1] + "=="))["nonce"], now=time.time() + 100000)

    def test_missing_plan_scope_is_reported_and_blocks_inference(self):
        self.fx.scope = "openid profile email offline_access resource.invoke"
        att = self.sign_in()
        self.assertEqual(att.status, "plan_off")
        self.assertFalse(self.auth.accounts()[0]["plan_enabled"])
        with self.assertRaises(AuthError) as cm:
            self.auth.access_token()
        self.assertEqual(cm.exception.code, "plan_off")
        p = cg.ChatGptProvider(entry(), auth=self.auth, trust_env=False)
        with self.assertRaises(ProviderError) as pe:
            p.chat([{"role": "user", "content": "hi"}], None)
        self.assertIn("plan use is not enabled", str(pe.exception))
        self.assertEqual(self.fx.of("/v1/responses"), [])

    def test_enable_plan_use_repeats_oauth_with_consent_and_the_saved_client(self):
        self.fx.scope = "openid profile email offline_access resource.invoke"
        self.sign_in()
        self.fx.scope = FULL_SCOPE
        att = self.sign_in(reauth="oaiapp_test1", force_consent=True)
        self.assertEqual(att.status, "done", att.message)
        q = self.fx.authorizations[-1]
        self.assertEqual(q["prompt"], "consent")
        self.assertEqual(q["client_id"], "oaiapp_test1")
        self.assertNotIn("agent_name_hint", q)
        self.assertIn("id_token_hint", q)
        self.assertEqual(q["login_hint"], "sam@example.test")
        self.assertTrue(self.auth.accounts()[0]["plan_enabled"])

    def test_reauth_with_a_different_identity_leaves_the_account_alone(self):
        self.sign_in()
        before = self.store.data.copy()
        self.fx.sub = "someone-else"
        att = self.sign_in(reauth="oaiapp_test1")
        self.assertEqual(att.status, "error")
        self.assertIn("different ChatGPT account", att.message)
        self.assertEqual(self.store.data, before)

    def test_callback_listener_hygiene(self):
        import http.client
        import time
        att = self.auth.new_attempt()
        with mock.patch.object(att, "authorize_url", return_value="x"):
            att.start(lambda url: True, timeout=4)
        host, port = "127.0.0.1", att.port

        def ask(method, path, headers=None, body=None):
            """Under full parallel load the first connect to the listener can be reset before it answers: retry a few times."""
            last = None
            for _ in range(6):
                c = http.client.HTTPConnection(host, port, timeout=10)
                try:
                    c.request(method, path, body=body, headers=headers or {})
                    r = c.getresponse()
                    return r.status, r.read().decode()
                except (ConnectionError, OSError, http.client.HTTPException) as e:
                    last = e
                    time.sleep(0.3)
                finally:
                    c.close()
            raise last

        for path, host_hdr, status in (("/other", f"127.0.0.1:{port}", 404), ("/auth/callback?state=bad&code=C0DE", f"127.0.0.1:{port}", 400),
                                       (f"/auth/callback?state={att.state}", f"localhost:{port}", 404)):
            got, body = ask("GET", path, {"Host": host_hdr})
            self.assertEqual(got, status, path)
            self.assertNotIn("C0DE", body)
        self.assertEqual(ask("POST", "/auth/callback", body="x")[0], 405)
        att.cancel()
        att.wait(5)
        self.assertEqual(att.status, "canceled")

    def test_browser_that_cannot_open_is_an_error(self):
        att = self.auth.new_attempt()
        with self.assertRaises(AuthError):
            att.start(lambda url: False)
        self.assertEqual(att.status, "error")

    def test_two_registrations_for_one_email_stay_separate(self):
        self.sign_in()
        self.fx.issue_client = "oaiapp_test2"
        self.sign_in()
        self.assertEqual({a["client_id"] for a in self.auth.accounts()}, {"oaiapp_test1", "oaiapp_test2"})
        self.assertEqual(self.auth.active_id(), "oaiapp_test2")
        self.auth.set_active("oaiapp_test1")
        self.assertEqual(self.auth.active_id(), "oaiapp_test1")


class RefreshTests(Rig):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def test_a_fresh_token_is_used_without_a_refresh(self):
        tok, cid = self.auth.access_token()
        self.assertEqual(cid, "oaiapp_test1")
        self.assertEqual(len(self.fx.of("/oauth/token")), 1)

    def test_refresh_near_expiry_sends_the_documented_form_and_rotates(self):
        old = self.auth.record("oaiapp_test1")
        self.now[0] += 3400
        tok, _ = self.auth.access_token()
        f = self.fx.of("/oauth/token")[-1]["form"]
        self.assertEqual((f["grant_type"], f["client_id"], f["resource"]), ("refresh_token", "oaiapp_test1", self.fx.api))
        self.assertNotIn("scope", f)
        new = self.auth.record("oaiapp_test1")
        self.assertNotEqual(new["refresh_token"], old["refresh_token"])
        self.assertEqual(new["access_token"], tok)
        self.assertEqual(new["email"], old["email"])
        self.assertNotIn("SECRET", self.all_text())

    def test_concurrent_programs_refresh_once(self):
        self.now[0] += 3400
        autha, authb = self.make_auth(), self.make_auth()
        out = []
        ts = [threading.Thread(target=lambda a=a: out.append(a.access_token()[0])) for a in (autha, authb, self.auth)]
        [t.start() for t in ts]
        [t.join(20) for t in ts]
        self.assertEqual(len(set(out)), 1, out)
        self.assertEqual(len([r for r in self.fx.of("/oauth/token") if r["form"]["grant_type"] == "refresh_token"]), 1)

    def test_a_terminal_refresh_error_clears_tokens_but_keeps_the_mapping(self):
        self.now[0] += 3400
        self.fx.refresh_status = 400
        with self.assertRaises(AuthError) as cm:
            self.auth.access_token()
        self.assertTrue(cm.exception.sign_in_needed)
        rec = self.auth.record("oaiapp_test1")
        self.assertEqual((rec["refresh_token"], rec["access_token"], rec["id_token"]), ("", "", ""))
        self.assertEqual((rec["client_id"], rec["subject"]), ("oaiapp_test1", "user-1"))
        self.assertFalse(self.auth.accounts()[0]["signed_in"])
        self.fx.refresh_status = 200
        att = self.sign_in(reauth="oaiapp_test1")
        self.assertEqual(att.status, "done")
        self.assertNotIn("id_token_hint", self.fx.authorizations[-1])  # cleared with the tokens

    def test_a_server_error_keeps_the_tokens(self):
        self.now[0] += 3400
        before = self.auth.record("oaiapp_test1")
        self.fx.refresh_status = 503
        with self.assertRaises(TransientAuthError):
            self.auth.access_token()
        self.assertEqual(self.auth.record("oaiapp_test1")["refresh_token"], before["refresh_token"])

    def test_invalid_client_does_not_clear_or_resign_in(self):
        self.now[0] += 3400
        self.fx.refresh_status, self.fx.refresh_error = 401, "invalid_client"
        with self.assertRaises(AuthError) as cm:
            self.auth.access_token()
        self.assertFalse(cm.exception.sign_in_needed)
        self.assertTrue(self.auth.accounts()[0]["signed_in"])

    def test_sign_out_revokes_clears_and_keeps_the_client_and_host_id(self):
        rt = self.auth.record("oaiapp_test1")["refresh_token"]
        host = self.auth.host_id()
        self.assertTrue(self.auth.sign_out("oaiapp_test1"))
        f = self.fx.of("/oauth/revoke")[0]["form"]
        self.assertEqual((f["token"], f["token_type_hint"], f["client_id"]), (rt, "refresh_token", "oaiapp_test1"))
        rec = self.auth.record("oaiapp_test1")
        self.assertEqual((rec["refresh_token"], rec["access_token"], rec["id_token"]), ("", "", ""))
        self.assertEqual(self.auth.host_id(), host)
        self.assertEqual(self.auth.accounts()[0]["client_id"], "oaiapp_test1")

    def test_unconfirmed_revocation_still_clears_local_tokens(self):
        self.fx.revoke_status = 500
        self.assertFalse(self.auth.sign_out("oaiapp_test1"))
        self.assertEqual(len(self.fx.of("/oauth/revoke")), 3)  # bounded retries
        self.assertFalse(self.auth.accounts()[0]["signed_in"])


class ProviderTests(Rig):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.p = cg.ChatGptProvider(entry(), auth=self.auth, trust_env=False)
        self.addCleanup(self.p.close)
        self.msgs = [{"role": "system", "content": "RULES"}, {"role": "user", "content": "say hi"}]

    def post(self):
        return self.fx.of("/v1/responses")[-1]

    def test_reply_request_shape_and_usage(self):
        turn = self.p.chat(self.msgs, None, temperature=0.2, schema={"type": "object"})
        self.assertEqual(turn.text, "hello from the fake plan")
        self.assertEqual(turn.prompt_tokens, 42)
        body = self.post()["json"]
        self.assertIs(body["store"], False)
        self.assertIs(body["stream"], True)
        self.assertEqual(body["model"], "gpt-test")  # the first listed model; "hidden-one" is skipped
        for banned in ("temperature", "max_output_tokens", "previous_response_id", "tools", "metadata", "user"):
            self.assertNotIn(banned, body)
        self.assertNotIn("system", [i.get("role") for i in body["input"]])
        self.assertIn("RULES", body["input"][0]["content"][0]["text"])
        self.assertTrue(self.post()["headers"]["Authorization"].startswith("Bearer AT-"))
        self.assertEqual(self.fx.of("/v1/models")[0]["method"], "GET")

    def test_a_chosen_model_is_sent_and_checked(self):
        p = cg.ChatGptProvider(entry(model="gpt-second"), auth=self.auth, trust_env=False)
        p.chat(self.msgs, None)
        self.assertEqual(self.post()["json"]["model"], "gpt-second")
        self.assertEqual(self.fx.of("/v1/models"), [])
        with self.assertRaises(ProviderError):
            cg.ChatGptProvider(entry(model="bad model!"), auth=self.auth, trust_env=False).chat(self.msgs, None)

    def test_native_tool_replies_are_parsed(self):
        self.fx.reply_text = 'ok\n```json\n{"tool": "read_file", "args": {"path": "a.txt"}}\n```'
        turn = self.p.chat(self.msgs, TOOLS)
        self.assertEqual([(c.name, c.arguments) for c in turn.tool_calls], [("read_file", {"path": "a.txt"})])

    def test_failure_modes_have_plain_messages_and_leak_nothing(self):
        cases = [
            (("failed", "subscription_sharing_usage_limit_exceeded"), "usage limit is reached"),
            (("failed", "subscription_sharing_user_not_eligible"), "not available for this account"),
            (("failed", "something_new"), "something_new"),
            ("incomplete", "cut short"),
            ("cut", "before the reply was complete"),
            (("http", 429, json.dumps({"error": {"code": "subscription_sharing_usage_limit_exceeded"}})),
             "chatgpt.com/settings/usage"),
            (("http", 403, json.dumps({"detail": "SECRET-region"})), "HTTP 403"),
            (("http", 400, json.dumps({"error": {"code": "subscription_sharing_unsupported_capability"}})),
             "does not support"),
        ]
        for step, want in cases:
            with self.subTest(step=str(step)[:40]):
                self.fx.responses_queue[:] = [step]
                with self.assertRaises(ProviderError) as cm:
                    self.p.chat(self.msgs, None)
                msg = str(cm.exception)
                self.assertIn(want, msg)
                for secret in ("SECRET", "Bearer", "RT-", "AT-"):
                    self.assertNotIn(secret, msg)

    def test_a_401_refreshes_once_and_retries(self):
        self.fx.access_ok.clear()  # the stored access token is no longer accepted
        old = self.auth.record("oaiapp_test1")["access_token"]
        p = cg.ChatGptProvider(entry(model="gpt-test"), auth=self.auth, trust_env=False)  # no /models call first
        self.addCleanup(p.close)
        turn = p.chat(self.msgs, None)
        self.assertEqual(turn.text, "hello from the fake plan")
        posts = self.fx.of("/v1/responses")
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0]["headers"]["Authorization"], "Bearer " + old)
        self.assertNotEqual(posts[1]["headers"]["Authorization"], posts[0]["headers"]["Authorization"])

    def test_a_503_waits_and_retries_a_bounded_number_of_times(self):
        self.fx.responses_queue[:] = [("http", 503, "{}"), ("http", 503, "{}"), "ok"]
        with mock.patch("trigami.providers.chatgpt.time") as clock:  # only this module's clock; the fake server thread keeps the real one
            sl = clock.sleep
            turn = self.p.chat(self.msgs, None)
        self.assertEqual(turn.text, "hello from the fake plan")
        self.assertEqual(sl.call_count, 2)
        self.fx.responses_queue[:] = [("http", 503, "{}")] * 5
        with mock.patch("trigami.providers.chatgpt.time") as clock, self.assertRaises(ProviderError) as cm:
            self.p.chat(self.msgs, None)
        self.assertEqual(clock.sleep.call_count, 2)  # the bound: two waits, then the error
        self.assertIn("unavailable", str(cm.exception))

    def test_signed_out_gives_a_sign_in_message(self):
        self.auth.sign_out("oaiapp_test1")
        with self.assertRaises(ProviderError) as cm:
            self.p.chat(self.msgs, None)
        self.assertIn("not signed in", str(cm.exception))

    def test_the_address_is_fixed_in_code_not_taken_from_the_registry(self):
        with self.assertRaises(RegistryError):
            _parse_entry("x", {"protocol": "chatgpt", "base_url": "https://evil.example/v1"})
        with self.assertRaises(RegistryError):
            _parse_entry("x", {"protocol": "chatgpt", "api_key_env": "OPENAI_API_KEY"})
        e = _parse_entry("x", {"protocol": "chatgpt", "base_url": "https://api.openai.com/v1/"})
        self.assertEqual(e.base_url, "https://api.openai.com/v1")
        real = Endpoints()
        for u in (real.authorize, real.token, real.revoke, real.jwks, real.api):
            self.assertTrue(u.startswith("https://"))
        self.assertTrue(self.fx.base.startswith("http://127.0.0.1:"))  # tests never reach the real hosts

    def test_models_listing_filters_hidden_ones(self):
        tok, _ = self.auth.access_token()
        self.assertEqual([m["slug"] for m in cg.list_models(self.auth, tok)], ["gpt-test", "gpt-second"])


class FallbackWiringTests(Rig):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.fb = cg.ChatGptProvider(entry(), auth=self.auth, trust_env=False)
        self.addCleanup(self.fb.close)
        self.cfg = FallbackConfig(model="chatgpt-plan", mode="ask", daily_cap=2, on_down=True)

    class Down:
        sampling = {}

        def chat(self, *a, **k):
            raise ProviderError("down")

        def close(self):
            pass

    def make(self, confirm):
        from trigami.audit import AuditLog
        self.audit = AuditLog(self.home / "audit.jsonl")
        return FallbackProvider(self.Down(), "main", lambda: self.fb, "chatgpt-plan", self.cfg,
                                DayCounter(self.home), confirm, self.audit)

    def test_asks_first_counts_toward_the_cap_and_audits(self):
        cards = []
        w = self.make(lambda tool, args, msg: cards.append((tool, msg)) or True)
        turn = w.chat([{"role": "user", "content": "hi"}], None)
        self.assertEqual((turn.text, turn.model), ("hello from the fake plan", "chatgpt-plan"))
        self.assertEqual(cards[0][0], "model_fallback")
        self.assertEqual(DayCounter(self.home).used(), 1)
        entries = [json.loads(x) for x in (self.home / "audit.jsonl").read_text().splitlines()]
        self.assertEqual(entries[-1]["tool"], "model_fallback")
        self.assertEqual(entries[-1]["args"]["outcome"], "answered")
        self.assertNotIn("SECRET", json.dumps(entries))
        self.assertNotIn("hello from the fake plan", json.dumps(entries))

    def test_declined_sends_nothing(self):
        w = self.make(lambda *a: False)
        with self.assertRaises(ProviderError):
            w.chat([{"role": "user", "content": "hi"}], None)
        self.assertEqual(self.fx.of("/v1/responses"), [])

    def test_wrap_provider_adds_the_plan_warning_and_cap(self):
        reg = {"chatgpt-plan": entry(), "main": _parse_entry("main", {"base_url": "http://127.0.0.1:9/v1"})}
        from trigami.fallback import save_config
        save_config(self.home, self.cfg)
        w = wrap_provider(self.Down(), reg["main"], reg, self.home, lambda *a: True, trust_env=False)
        self.assertIsInstance(w, FallbackProvider)
        self.assertIn("ChatGPT plan", w.warn)
        chosen = wrap_provider(self.fb, reg["chatgpt-plan"], reg, self.home, None, trust_env=False)
        self.assertIsInstance(chosen, CappedProvider)  # chosen by hand: every call counts


class GuiTests(GuiCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fx = FakeOpenAI().start()

    @classmethod
    def tearDownClass(cls):
        cls.fx.stop()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        fx = self.fx
        fx.codes.clear(); fx.valid_rt.clear(); fx.access_ok.clear(); fx.requests.clear(); fx.authorizations.clear()
        fx.responses_queue.clear()
        fx.scope = FULL_SCOPE
        self.store = FakeStore()
        self.auth = ChatGptAuth(self.home, self.store, endpoints=fx.endpoints(), sleep=lambda s: None)
        p = mock.patch.object(cg, "_auth_factory", lambda: self.auth)
        p.start()
        self.addCleanup(p.stop)
        self.inst.app.chatgpt_opener = fx.opener()

    def presets(self):
        s, _h, d = self.c.request("GET", "/api/fallback")
        self.assertEqual(s, 200)
        return d, next(p for p in d["presets"] if p["id"] == "chatgpt-signin")

    def sign_in(self):
        s, _h, d = self.c.request("POST", "/api/fallback/chatgpt/start", {})
        self.assertEqual(s, 200, d)
        wait_for(lambda: self.c.request("GET", "/api/fallback/chatgpt/status")[2]["attempt"]["status"] != "waiting")

    def test_sign_in_add_choose_and_sign_out_without_leaking_a_token(self):
        d, p = self.presets()
        self.assertEqual((p["kind"], p["chatgpt"]["available"], p["chatgpt"]["accounts"]), ("signin", True, []))
        s, _h, d = self.c.request("POST", "/api/fallback/presets/chatgpt-signin", {})
        self.assertEqual(s, 400)  # not signed in yet
        self.sign_in()
        d, p = self.presets()
        self.assertTrue(p["chatgpt"]["plan_enabled"])
        self.assertTrue(p["chatgpt"]["welcome"])
        s, _h, d = self.c.request("POST", "/api/fallback/presets/chatgpt-signin", {})
        self.assertEqual(s, 200, d)
        self.assertIn("chatgpt-plan", d["models"])
        s, _h, d = self.c.request("PUT", "/api/fallback", {"model": "chatgpt-plan"})
        self.assertEqual(s, 200, d)
        s, _h, m = self.c.request("GET", "/api/fallback/chatgpt/models")
        self.assertEqual([x["slug"] for x in m["models"]], ["gpt-test", "gpt-second"])
        s, _h, d = self.c.request("POST", "/api/fallback/chatgpt/model", {"slug": "gpt-second"})
        self.assertEqual(s, 200, d)
        import tomllib
        raw = tomllib.loads(self.models.read_text())["models"]["chatgpt-plan"]
        self.assertEqual((raw["protocol"], raw["model"]), ("chatgpt", "gpt-second"))
        self.assertNotIn("base_url", raw)
        s, _h, d = self.c.request("POST", "/api/fallback/chatgpt/welcomed", {})
        self.assertFalse(self.presets()[1]["chatgpt"]["welcome"])
        # nothing a response or a file shows is a token
        for path in ("/api/fallback", "/api/fallback/chatgpt/status", "/api/state", "/api/models"):
            raw = json.dumps(self.c.request("GET", path)[2])
            for bad in ("SECRET", "access_token", "refresh_token", "id_token", "code-", "authorize?"):
                self.assertNotIn(bad, raw, path)
        for f in self.home.rglob("*"):
            if f.is_file():
                self.assertNotIn(b"SECRET", f.read_bytes(), str(f))
        self.assertNotIn("SECRET", self.models.read_text())
        s, _h, d = self.c.request("POST", "/api/fallback/chatgpt/signout", {"client_id": "oaiapp_test1"})
        self.assertEqual(s, 200)
        self.assertTrue(d["revoked"])
        self.assertFalse(d["accounts"][0]["signed_in"])
        # the audit log has fixed words only
        audit = "".join(f.read_text(errors="replace") for f in self.home.rglob("*.jsonl"))
        self.assertIn("chatgpt_signin", audit)
        self.assertNotIn("SECRET", audit)
        self.assertNotIn("sam@example.test", audit)

    def test_cannot_choose_it_as_fallback_before_plan_use_is_on(self):
        self.fx.scope = "openid profile email offline_access resource.invoke"
        self.sign_in()
        _d, p = self.presets()
        self.assertFalse(p["chatgpt"]["plan_enabled"])
        self.assertEqual(self.c.request("POST", "/api/fallback/presets/chatgpt-signin", {})[0], 400)

    def test_the_generic_model_route_cannot_create_a_chatgpt_entry(self):
        s, _h, d = self.c.request("PUT", "/api/models/sneaky", {"protocol": "chatgpt", "model": "x"})
        self.assertEqual(s, 400)
        self.assertNotIn("sneaky", self.models.read_text())

    def test_unavailable_without_a_secure_store(self):
        self.auth.store = self.auth.vault = None
        _d, p = self.presets()
        self.assertFalse(p["chatgpt"]["available"])
        self.assertIn("secure place", p["chatgpt"]["reason"])
        self.assertEqual(self.c.request("POST", "/api/fallback/chatgpt/start", {})[0], 400)

    def test_remote_gui_cannot_start_a_sign_in(self):
        self.inst.app.bind_host = "0.0.0.0"
        self.assertEqual(self.c.request("POST", "/api/fallback/chatgpt/start", {})[0], 403)
        self.assertEqual(self.fx.authorizations, [])


if __name__ == "__main__":
    unittest.main()
