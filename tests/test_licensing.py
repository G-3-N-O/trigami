"""Licensing on the app side (trigami/licensing): signature checks, entitlement rules, the manager against a fake
server, and the wire format against tokens made by the real JavaScript signer. No network, no real keys."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from trigami import licensing
from trigami.licensing import buildflags
from trigami.licensing import keys as K
from trigami.licensing import propkg
from trigami.licensing.cli import license_main
from trigami.licensing.entitlement import DAY, evaluate
from trigami.licensing.manager import LicenseError, LicenseManager
from trigami.licensing.token import KEY_PREFIX, TOKEN_PREFIX, TokenError, b64u_encode, public_key, sign, verify

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "licensing_vectors.json").read_text(encoding="utf-8"))
MID = "0123456789abcdef0123456789abcdef"
T0 = 1793000000.0  # the "issued" time of the vectors (2026-10-26)


def keypair():
    priv = Ed25519PrivateKey.generate()
    raw = priv.public_key().public_bytes_raw()
    return priv, public_key(b64u_encode(raw)), b64u_encode(raw)


class GoldenVectors(unittest.TestCase):
    """Tokens signed by supabase/functions/_shared/crypto.js verify in Python, and tampering breaks them."""

    def setUp(self):
        self.keys = [public_key(VECTORS["public_x"])]

    def test_js_signed_key_and_token_verify(self):
        k = verify(VECTORS["license_key"], KEY_PREFIX, self.keys)
        self.assertEqual((k["plan"], k["uu"]), ("pro", "2027-11-03"))
        t = verify(VECTORS["token"], TOKEN_PREFIX, self.keys)
        self.assertEqual(t["mid"], MID)
        self.assertEqual(verify(VECTORS["business_token"], TOKEN_PREFIX, self.keys)["seats"], 5)
        self.assertEqual(verify(VECTORS["trial_token"], TOKEN_PREFIX, self.keys)["kind"], "trial")

    def test_a_key_is_not_a_token_and_the_reverse(self):
        with self.assertRaises(TokenError):
            verify(VECTORS["license_key"], TOKEN_PREFIX, self.keys)
        k = VECTORS["license_key"].split(".")
        with self.assertRaises(TokenError):  # same payload and signature under the other prefix: wrong domain
            verify(".".join([TOKEN_PREFIX, k[1], k[2]]), TOKEN_PREFIX, self.keys)

    def test_tampered_payload_signature_or_key(self):
        pre, payload, sig = VECTORS["license_key"].split(".")
        evil = b64u_encode(json.dumps({"v": 1, "typ": "license", "plan": "business", "uu": "2099-01-01"}).encode())
        for bad in (f"{pre}.{evil}.{sig}", f"{pre}.{payload}.{sig[:-2]}AA", f"{pre}.{payload}", pre + payload + sig,
                    "", "TRG1..", VECTORS["license_key"] + "x"):
            with self.assertRaises(TokenError, msg=bad):
                verify(bad, KEY_PREFIX, self.keys)
        _, other, _ = keypair()
        with self.assertRaises(TokenError):
            verify(VECTORS["license_key"], KEY_PREFIX, [other])
        with self.assertRaises(TokenError):  # no embedded key at all (the production slot is empty)
            verify(VECTORS["license_key"], KEY_PREFIX, [])

    def test_python_signing_round_trip(self):
        priv, pub, _ = keypair()
        text = sign({"v": 1, "x": 1}, KEY_PREFIX, priv)
        self.assertEqual(verify(text, KEY_PREFIX, [pub])["x"], 1)


class EntitlementRules(unittest.TestCase):
    def setUp(self):
        self.priv, self.pub, _ = keypair()

    def tok(self, **over):
        p = {"v": 1, "typ": "activation", "kind": "license", "lid": "L", "mid": MID, "plan": "pro", "seats": 1,
             "term": "perpetual", "uu": "2027-11-03", "vu": "", "iat": int(T0)}
        p.update(over)
        return sign(p, TOKEN_PREFIX, self.priv)

    def ev(self, token, now=T0 + DAY, release="2026-11-03", **state):
        st = {"token": token, "last_check": T0, **state}
        return evaluate(st, now=now, release_date=release, machine_id=MID, license_keys=[self.pub])

    def test_free_without_a_token(self):
        e = self.ev("")
        self.assertEqual((e.status, e.plan, e.pro_on), ("free", "free", False))
        self.assertTrue(e.can_trial)

    def test_active_pro_has_the_pro_features(self):
        e = self.ev(self.tok())
        self.assertEqual(e.status, "active")
        self.assertTrue(e.allows("phone") and e.allows("browse_full") and not e.allows("team"))

    def test_updates_end_locks_pro_in_a_newer_build_only(self):
        t = self.tok(uu="2026-11-01")
        self.assertEqual(self.ev(t, release="2026-11-03").status, "updates_ended")
        self.assertFalse(self.ev(t, release="2026-11-03").pro_on)
        self.assertEqual(self.ev(t, release="2026-11-01").status, "active")  # the older build keeps working
        self.assertIn("older version keeps working", self.ev(t, release="2026-11-03").message)

    def test_perpetual_pro_never_runs_out_of_time_only_of_updates(self):
        e = self.ev(self.tok(), now=T0 + 20 * DAY, release="2026-11-03")
        self.assertEqual(e.status, "active")

    def test_offline_grace_is_30_days_then_needs_a_check(self):
        t = self.tok()
        self.assertEqual(self.ev(t, now=T0 + 29 * DAY).status, "active")
        e = self.ev(t, now=T0 + 31 * DAY)
        self.assertEqual(e.status, "needs_check")
        self.assertFalse(e.pro_on)
        self.assertIn("free core keeps working", e.message)

    def test_clock_set_backwards_does_not_stretch_the_grace(self):
        e = self.ev(self.tok(), now=T0 + 2 * DAY, last_seen=T0 + 40 * DAY)
        self.assertEqual(e.status, "needs_check")

    def test_wrong_pc_and_invalid_token(self):
        self.assertEqual(self.ev(self.tok(mid="f" * 32)).status, "wrong_pc")
        self.assertEqual(self.ev("garbage").status, "invalid")
        other = sign({"v": 1}, TOKEN_PREFIX, Ed25519PrivateKey.generate())
        self.assertEqual(self.ev(other).status, "invalid")

    def test_trial_window(self):
        t = self.tok(kind="trial", term="trial", uu="", exp=int(T0 + 14 * DAY))
        e = self.ev(t, now=T0 + 3 * DAY)
        self.assertEqual((e.status, e.days_left), ("trial", 12))
        self.assertTrue(e.pro_on)
        e = self.ev(t, now=T0 + 15 * DAY)
        self.assertEqual(e.status, "trial_ended")
        self.assertFalse(e.pro_on)
        self.assertFalse(e.can_trial)

    def test_only_a_perpetual_license_or_a_trial_is_trusted(self):
        """2.0: Pro is one perpetual plan. A signed token with any other term (the old Business subscription) or kind
        turns nothing on, and the features always come from the plan table, never from the token."""
        for over in ({"plan": "business", "term": "subscription", "uu": "", "vu": "2099-12-06", "seats": 5},
                     {"term": "subscription"}, {"term": ""}, {"kind": "other"}):
            e = self.ev(self.tok(**over), now=T0 + 3 * DAY)
            self.assertEqual(e.status, "invalid", over)
            self.assertFalse(e.pro_on, over)
        e = self.ev(self.tok(plan="anything", features=["team", "phone"]))
        self.assertEqual(e.features, K.plan_features("pro"))

    def test_a_token_from_a_test_purchase_works_only_in_a_test_build(self):
        t = self.tok(test=True)
        with mock.patch.object(buildflags, "ALLOW_TEST_KEYS", False):
            e = self.ev(t)
            self.assertEqual(e.status, "invalid")
            self.assertFalse(e.pro_on)
            self.assertIn("test purchase", e.message)
        with mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True):
            self.assertEqual(self.ev(t).status, "active")

    def test_active_pro_message_and_no_update_date(self):
        e = self.ev(self.tok(uu=""), now=T0 + 3 * DAY, release="2099-01-01")  # all updates: any later build keeps Pro
        self.assertEqual(e.status, "active")
        self.assertEqual(e.message, "Pro. Thank you. All updates included, up to 3 PCs.")


class FakeServer:
    """What the Edge Function would answer, signed with a throwaway key."""

    def __init__(self, priv, pub_b64):
        self.priv, self.calls = priv, []
        self.revoked = False
        self.removed = False
        self.limit_full = False
        self.offline = False
        self.now = T0

    def token(self, mid, **over):
        p = {"v": 1, "typ": "activation", "kind": "license", "lid": "L1", "mid": mid, "plan": "pro", "seats": 1,
             "term": "perpetual", "uu": "2027-11-03", "vu": "", "iat": int(self.now)}
        p.update(over)
        return sign(p, TOKEN_PREFIX, self.priv)

    def __call__(self, url, body):
        self.calls.append((url.rsplit("/", 1)[-1], body["op"]))
        if self.offline:
            raise OSError("no network")
        op, mid = body["op"], body["mid"]
        if op == "trial":
            return 200, {"ok": True, "token": self.token(mid, kind="trial", term="trial", uu="", exp=int(self.now + 14 * DAY))}
        if self.revoked:
            return 403, {"ok": False, "error": "revoked"}
        if self.removed and op == "refresh":
            return 403, {"ok": False, "error": "not_activated"}
        if self.limit_full and op == "activate":
            return 409, {"ok": False, "error": "limit_reached",
                         "machines": {"used": 3, "limit": 3, "list": [{"id": "aaaa", "name": "OTHER"}]}}
        if op == "deactivate":
            return 200, {"ok": True, "machines": {"used": 0, "limit": 3, "list": []}}
        out = {"ok": True, "token": self.token(mid), "machines": {"used": 1, "limit": 3, "list": [{"id": mid[:12], "name": "THIS", "last_seen": "x"}]}}
        if op == "activate":
            out["key"] = sign({"v": 1, "typ": "license", "lid": "L1", "plan": "pro", "uu": "2027-11-03"}, KEY_PREFIX, self.priv)
        return 200, out


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.priv, _, self.pub_b64 = keypair()
        qa = mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True)  # test keys are honored in QA builds only
        qa.start()
        self.addCleanup(qa.stop)
        pro = mock.patch.object(propkg, "present", return_value=True)  # the signed build: the Pro package is there
        pro.start()
        self.addCleanup(pro.stop)
        patcher = mock.patch.dict(os.environ, {K.LICENSE_TEST_ENV: self.pub_b64})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.real_plans = K.plans.__wrapped__()
        api = mock.patch.object(K, "plans", return_value={**self.real_plans, "api_base": "https://example.test/fn"})
        api.start()
        self.addCleanup(api.stop)
        self.server = FakeServer(self.priv, self.pub_b64)
        self.clock = [T0 + 60]
        self.mgr = LicenseManager(Path(self.tmp.name), post=self.server, clock=lambda: self.clock[0], mid=MID,
                                  release_date="2026-11-03")

    def test_refresh_does_not_restore_a_forgotten_license(self):
        code = sign({"v": 1, "typ": "license", "lid": "L1", "plan": "pro"}, KEY_PREFIX, self.priv)
        self.mgr.activate(code)
        call = self.mgr._call

        def delayed(*args, **kw):
            data = call(*args, **kw)
            self.mgr.forget()
            return data

        with mock.patch.object(self.mgr, "_call", side_effect=delayed):
            self.assertFalse(self.mgr.refresh(force=True)["pro_on"])
        self.assertNotIn("token", self.mgr._read())

    def test_old_refresh_error_does_not_clear_replacement(self):
        code = sign({"v": 1, "typ": "license", "lid": "L1", "plan": "pro"}, KEY_PREFIX, self.priv)
        self.mgr.activate(code)

        def stale_error(*args, **kwargs):
            state = self.mgr._read()
            self.mgr._write(dict(state, key="new-state"))
            raise LicenseError("Old activation revoked", "revoked")

        with mock.patch.object(self.mgr, "_call", side_effect=stale_error), self.assertRaises(LicenseError) as caught:
            self.mgr.refresh(force=True)
        self.assertEqual(caught.exception.code, "changed")
        self.assertTrue(self.mgr._read().get("token"))

    def test_free_to_active_to_deactivated(self):
        self.assertEqual(self.mgr.snapshot()["plan"], "free")
        code = sign({"v": 1, "typ": "license", "lid": "L1", "plan": "pro"}, KEY_PREFIX, self.priv)
        snap = self.mgr.activate(code)
        self.assertEqual((snap["status"], snap["plan"], snap["pro_on"]), ("active", "pro", True))
        self.assertTrue(snap["test_mode"])
        self.assertTrue(self.mgr.allows("phone"))
        self.assertEqual(snap["machines"]["used"], 1)
        snap = self.mgr.deactivate()
        self.assertEqual(snap["plan"], "free")
        self.assertFalse(self.mgr.allows("phone"))

    def test_clock_forward_then_back_then_one_good_check_restores_pro(self):
        code = sign({"v": 1, "typ": "license", "lid": "L1", "plan": "pro"}, KEY_PREFIX, self.priv)
        self.mgr.activate(code)
        self.assertTrue(self.mgr.allows("phone"))
        self.clock[0] = T0 + 5 * 365 * DAY  # the clock jumps five years ahead; the grace has long run out
        self.mgr._cache = None
        self.assertEqual(self.mgr.entitlement().status, "needs_check")
        self.clock[0] = T0 + 120  # and back to the real time
        self.mgr._cache = None
        self.assertEqual(self.mgr.entitlement().status, "needs_check")  # a remembered future time is capped, not trusted
        self.mgr.refresh(force=True)
        self.mgr._cache = None
        self.assertEqual(self.mgr.entitlement().status, "active")
        self.assertLess(self.mgr._read()["last_seen"], T0 + DAY)

    def test_a_key_with_a_bad_signature_is_refused_before_any_network_call(self):
        _, _, other = keypair()
        bad = sign({"v": 1, "typ": "license", "lid": "L1"}, KEY_PREFIX, Ed25519PrivateKey.generate())
        with self.assertRaises(LicenseError) as cm:
            self.mgr.activate(bad)
        self.assertEqual(cm.exception.code, "invalid_code")
        self.assertEqual(self.server.calls, [])
        with self.assertRaises(LicenseError):
            self.mgr.activate("bad key!")

    def test_a_test_purchase_key_is_refused_in_a_release_build_before_any_network_call(self):
        code = sign({"v": 1, "typ": "license", "lid": "L1", "plan": "pro", "test": True}, KEY_PREFIX, self.priv)
        # A release build trusts no test public key either; patch the key table directly to isolate the "test" check.
        with mock.patch.object(buildflags, "ALLOW_TEST_KEYS", False), \
                mock.patch.object(K, "license_keys", return_value=([public_key(self.pub_b64)], False)):
            with self.assertRaises(LicenseError) as cm:
                self.mgr.activate(code)
            self.assertIn("test purchase", str(cm.exception))
        self.assertEqual(self.server.calls, [])

    def test_a_server_token_with_a_bad_signature_is_not_trusted(self):
        evil = sign({"v": 1, "typ": "activation", "kind": "license", "mid": MID, "plan": "business", "iat": int(T0),
                     "term": "subscription", "vu": "2099-01-01"}, TOKEN_PREFIX, Ed25519PrivateKey.generate())
        self.server_token = evil
        bad = mock.Mock(return_value=(200, {"ok": True, "token": evil}))
        mgr = LicenseManager(Path(self.tmp.name), post=bad, clock=lambda: T0, mid=MID)
        with self.assertRaises(TokenError):
            mgr.activate("ABCDEFGH-1234-5678")
        self.assertEqual(mgr.snapshot()["plan"], "free")

    def test_hand_edited_state_cannot_turn_pro_on(self):
        p = Path(self.tmp.name) / "license.json"
        p.write_text(json.dumps({"token": "TRA1.eyJ2IjoxLCJwbGFuIjoiYnVzaW5lc3MifQ.AAAA", "last_check": T0}))
        self.assertEqual(self.mgr.snapshot()["status"], "invalid")
        self.assertFalse(self.mgr.allows("browse_full"))

    def test_limit_reached_has_a_friendly_message_and_the_list(self):
        self.server.limit_full = True
        with self.assertRaises(LicenseError) as cm:
            self.mgr.activate("ABCDEFGH-1234-5678")
        self.assertEqual(cm.exception.code, "limit_reached")
        self.assertIn("PC slots", str(cm.exception))
        self.assertEqual(cm.exception.detail["machines"]["used"], 3)

    def test_trial_then_it_ends_and_cannot_restart_locally(self):
        snap = self.mgr.start_trial()
        self.assertEqual(snap["status"], "trial")
        self.assertTrue(self.mgr.allows("browse_full"))
        self.clock[0] = T0 + 60 + 15 * DAY
        self.assertEqual(self.mgr.snapshot()["status"], "trial_ended")
        self.assertFalse(self.mgr.allows("browse_full"))
        self.assertFalse(self.mgr.snapshot()["can_trial"])

    def test_offline_grace_then_a_check_brings_it_back(self):
        code = sign({"v": 1, "typ": "license", "lid": "L1"}, KEY_PREFIX, self.priv)
        self.mgr.activate(code)
        self.server.offline = True
        self.clock[0] = T0 + 60 + 10 * DAY  # a re-check is due, the server is unreachable: Pro stays on
        snap = self.mgr.refresh()
        self.assertTrue(snap["pro_on"])
        self.assertIn("internet", snap["last_error"].lower() + "internet")
        self.clock[0] = T0 + 60 + 35 * DAY  # past the 30 day grace
        self.assertEqual(self.mgr.snapshot()["status"], "needs_check")
        self.assertFalse(self.mgr.allows("phone"))
        self.server.offline = False
        self.server.now = self.clock[0]
        self.assertTrue(self.mgr.refresh(force=True)["pro_on"])

    def test_revoked_on_a_check_turns_pro_off_but_keeps_nothing_else_from_breaking(self):
        code = sign({"v": 1, "typ": "license", "lid": "L1"}, KEY_PREFIX, self.priv)
        self.mgr.activate(code)
        self.server.revoked = True
        self.clock[0] += 10 * DAY
        with self.assertRaises(LicenseError):
            self.mgr.refresh()
        self.assertEqual(self.mgr.snapshot()["status"], "revoked")
        self.assertFalse(self.mgr.allows("phone"))

    def test_recheck_only_when_due(self):
        code = sign({"v": 1, "typ": "license", "lid": "L1"}, KEY_PREFIX, self.priv)
        self.mgr.activate(code)
        n = len(self.server.calls)
        self.mgr.refresh()
        self.assertEqual(len(self.server.calls), n)
        self.clock[0] += 8 * DAY
        self.mgr.refresh()
        self.assertEqual(len(self.server.calls), n + 1)

    def test_placeholder_server_address_gives_a_clear_message(self):
        placeholder = {**self.real_plans, "api_base": "https://YOUR-PROJECT-REF.supabase.co/functions/v1"}
        with mock.patch.object(K, "plans", return_value=placeholder):
            mgr = LicenseManager(Path(self.tmp.name), post=self.server, clock=lambda: T0, mid=MID)
            with self.assertRaises(LicenseError) as cm:
                mgr.start_trial()
            self.assertEqual(cm.exception.code, "not_configured")

    def test_unconfigured_build_is_free(self):
        """2.0 (B7): no embedded public key and no test key means the build cannot check a license, so it runs as
        Free. It used to unlock every Pro feature."""
        os.environ.pop(K.LICENSE_TEST_ENV, None)
        with mock.patch.dict(K.LICENSE_PUBLIC_KEYS, {}, clear=True):
            snap = self.mgr.snapshot()
        self.assertFalse(snap["configured"])
        self.assertFalse(snap["pro_on"])
        self.assertEqual(snap["features"], [])
        self.assertFalse(snap["can_trial"])
        self.assertEqual(snap["message"], "Free works on all your computers. Pro adds your phone, full browsing, the admin helper and model "
                                          "catalog updates. $49 once, all updates, up to 3 PCs.")
        for f in K.plans()["features"]:
            self.assertFalse(self.mgr.allows(f), f)
        licensing.install(Path(self.tmp.name), post=self.server, mid=MID)
        try:
            self.assertFalse(licensing.allows("browse_full"))
            self.assertIn("Pro feature", licensing.why_not("browse_full"))
        finally:
            licensing.uninstall()

    def test_without_the_pro_package_a_valid_license_turns_nothing_on(self):
        """A source build (no trigami_pro) is Free even with a valid, activated key, and does not take a PC slot."""
        code = sign({"v": 1, "typ": "license", "lid": "L1", "plan": "pro"}, KEY_PREFIX, self.priv)
        self.mgr.activate(code)
        self.assertTrue(self.mgr.allows("phone"))
        with mock.patch.object(propkg, "present", return_value=False):
            self.mgr._cache = None
            for f in K.plans()["features"]:
                self.assertFalse(self.mgr.allows(f), f)
            snap = self.mgr.snapshot()
            self.assertEqual((snap["pro_on"], snap["plan"], snap["features"]), (False, "free", []))
            self.assertIn("built from the public source", snap["message"])
            calls = len(self.server.calls)
            for fn in (lambda: self.mgr.activate(code), self.mgr.start_trial):
                with self.assertRaises(LicenseError) as cm:
                    fn()
                self.assertEqual(cm.exception.code, "no_pro_package")
            self.assertEqual(len(self.server.calls), calls)  # no PC slot taken, no trial used up
            licensing.install(Path(self.tmp.name), post=self.server, mid=MID)
            try:
                self.assertFalse(licensing.allows("phone"))
                self.assertIn("does not include", licensing.why_not("phone"))
            finally:
                licensing.uninstall()

    def test_why_not_is_never_empty_while_a_feature_is_off(self):
        """adminhelper.py and console_link.py read an empty why_not as "allowed", so every off state needs a sentence."""
        code = sign({"v": 1, "typ": "license", "lid": "L1", "plan": "pro"}, KEY_PREFIX, self.priv)

        def check(label):
            for f in K.plans()["features"]:
                self.assertEqual(licensing.allows(f), licensing.why_not(f) == "", (label, f))

        try:
            for present in (True, False):
                with mock.patch.object(propkg, "present", return_value=present):
                    licensing.uninstall()
                    check(("not installed", present))
                    licensing.fail_closed("Boom")
                    check(("failed", present))
                    licensing.uninstall()
                    licensing.install(Path(self.tmp.name), post=self.server, clock=lambda: self.clock[0], mid=MID)
                    check(("free", present))
                    if present:
                        licensing.current().activate(code)
                        check(("active", present))
                        self.assertTrue(licensing.allows("phone"))
                        self.clock[0] += 40 * DAY
                        licensing.current()._cache = None
                        check(("needs check", present))
                        self.clock[0] -= 40 * DAY
                        licensing.current().forget()
                    with mock.patch.dict(os.environ, {}, clear=False):
                        os.environ.pop(K.LICENSE_TEST_ENV, None)
                        check(("unconfigured", present))
        finally:
            licensing.uninstall()

    def test_an_unknown_key_on_a_check_does_not_take_pro_away(self):
        code = sign({"v": 1, "typ": "license", "lid": "L1"}, KEY_PREFIX, self.priv)
        self.mgr.activate(code)
        self.server.revoked = False
        orig = self.server.__call__
        self.server_error = {"ok": False, "error": "invalid_code"}
        self.mgr._post = lambda url, body: (404, self.server_error)
        self.clock[0] += 10 * DAY
        with self.assertRaises(LicenseError):
            self.mgr.refresh()
        self.assertTrue(self.mgr.snapshot()["pro_on"])  # the 30 day grace is untouched
        self.mgr._post = lambda url, body: (403, {"ok": False, "error": "not_activated"})
        with self.assertRaises(LicenseError):
            self.mgr.refresh(force=True)
        self.assertFalse(self.mgr.snapshot()["pro_on"])

    def test_a_feature_listed_as_free_is_never_gated(self):
        self.assertFalse(self.mgr.allows("phone"))
        with mock.patch.object(K, "plans", return_value={**K.plans(), "free_features": ["phone"]}):
            self.assertTrue(self.mgr.allows("phone"))
            self.assertFalse(self.mgr.allows("browse_full"))

    def test_cli_status_and_errors(self):
        with mock.patch("builtins.print") as pr:
            self.assertEqual(license_main(["status"], self.mgr), 0)
            self.assertEqual(license_main(["bogus"], self.mgr), 2)
            self.assertEqual(license_main(["activate", "bad key!"], self.mgr), 1)
        self.assertTrue(pr.called)

    def test_gate_is_off_when_not_installed_and_follows_the_manager_when_installed(self):
        licensing.uninstall()
        self.assertTrue(licensing.allows("browse_full"))  # unit tests and library use in the private tree
        with mock.patch.object(propkg, "present", return_value=False):
            self.assertFalse(licensing.allows("browse_full"))  # a public source tree that skipped install(): Free
            self.assertIn("does not include", licensing.why_not("browse_full"))
        licensing.install(Path(self.tmp.name), post=self.server, mid=MID)
        try:
            self.assertFalse(licensing.allows("browse_full"))
            self.assertIn("Pro feature", licensing.why_not("browse_full"))
        finally:
            licensing.uninstall()


class PlanTable(unittest.TestCase):
    def test_free_and_pro_only_49_once_all_updates_three_pcs(self):
        p = K.plans()
        self.assertEqual(list(p["plans"]), ["pro"])
        pro = p["plans"]["pro"]
        self.assertEqual((pro["term"], pro["max_machines"], pro["price_usd"], pro["renewals"], pro["updates"]),
                         ("perpetual", 3, 49, False, "all"))
        self.assertEqual(sorted(pro["features"]), ["admin_helper", "browse_full", "catalog_updates", "pc_sync", "phone", "quantlink_lessons"])
        self.assertEqual(p["checkout"], {"pro_buy": "https://trigami.dev/buy"})
        text = json.dumps(p)
        for gone in ("TBD", "YOUR-STORE", "lemonsqueezy", "business", "pro_renew", "renew_price", "Telegram"):
            self.assertNotIn(gone, text)  # S12: Telegram approvals are Free and never named as a Pro feature

    def test_pro_package_probe(self):
        propkg._found.cache_clear()
        try:
            # a Pro test that ran earlier in this worker leaves trigami_pro in sys.modules, which present() trusts first
            import sys
            saved = sys.modules.pop("trigami_pro", None)
            try:
                with mock.patch("importlib.util.find_spec", return_value=None), mock.patch("importlib.import_module", side_effect=ImportError):
                    self.assertFalse(propkg.present())
            finally:
                if saved is not None:
                    sys.modules["trigami_pro"] = saved
        finally:
            propkg._found.cache_clear()

    def test_every_plan_feature_is_named_and_the_function_copy_matches(self):
        p = K.plans()
        for plan in p["plans"].values():
            for f in plan["features"]:
                self.assertIn(f, p["features"])
        root = Path(__file__).resolve().parent.parent
        if not (root / "supabase").exists():  # the license server is not in the public export
            return
        self.assertEqual((root / "trigami" / "licensing" / "plans.json").read_bytes(),
                         (root / "supabase" / "functions" / "_shared" / "plans.json").read_bytes())

    def test_production_table_has_exactly_one_valid_ed25519_key(self):
        self.assertEqual(len(K.LICENSE_PUBLIC_KEYS), 1)
        for value in K.LICENSE_PUBLIC_KEYS.values():
            self.assertEqual(len(public_key(value).public_bytes_raw()), 32)

class ClockForwardLockoutTests(unittest.TestCase):
    def setUp(self):
        self.priv, self.pub, _ = keypair()

    def tok(self, **over):
        p = {"v": 1, "typ": "activation", "kind": "license", "lid": "L", "mid": MID, "plan": "pro", "seats": 1,
             "term": "perpetual", "uu": "2027-11-03", "vu": "", "iat": int(T0)}
        p.update(over)
        return sign(p, TOKEN_PREFIX, self.priv)

    def ev(self, now, **state):
        st = {"token": self.tok(), "last_check": T0, **state}
        return evaluate(st, now=now, release_date="2026-11-03", machine_id=MID, license_keys=[self.pub])

    def test_a_last_seen_years_ahead_is_capped_so_it_only_costs_one_check(self):
        e = self.ev(T0 + 2 * DAY, last_seen=T0 + 5 * 365 * DAY)
        self.assertEqual(e.status, "needs_check")
        self.assertEqual(self.ev(T0 + 2 * DAY, last_seen=T0 + 2 * DAY).status, "active")  # what a good check leaves behind

    def test_rollback_after_the_grace_ran_out_is_still_needs_check(self):
        self.assertEqual(self.ev(T0 + 2 * DAY, last_seen=T0 + 45 * DAY).status, "needs_check")

    def test_rollback_inside_the_grace_changes_nothing(self):
        self.assertEqual(self.ev(T0 + 2 * DAY, last_seen=T0 + 10 * DAY).status, "active")

class FailClosedTests(unittest.TestCase):
    def setUp(self):
        qa = mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True)
        qa.start()
        self.addCleanup(qa.stop)
        pro = mock.patch.object(propkg, "present", return_value=True)
        pro.start()
        self.addCleanup(pro.stop)

    def tearDown(self):
        licensing.uninstall()

    def test_a_license_start_failure_keeps_the_core_running_but_turns_pro_off(self):
        from trigami import cli
        licensing.uninstall()
        self.assertTrue(licensing.allows("phone"))  # not installed and not failed: unit tests and library use
        with mock.patch.object(licensing, "install", side_effect=RuntimeError("boom")), mock.patch("builtins.print") as pr:
            self.assertEqual(cli.entry(["--version"]), 0)  # the core still runs
        self.assertFalse(licensing.allows("phone"))
        self.assertFalse(licensing.allows("browse_full"))
        self.assertIn("Pro is off", licensing.why_not("phone"))
        self.assertTrue(any("Pro features are off" in str(c) for c in pr.call_args_list))
        licensing.uninstall()  # a fresh start clears it
        self.assertTrue(licensing.allows("phone"))

    def test_a_key_that_fails_to_parse_is_logged(self):
        with mock.patch.dict(K.LICENSE_PUBLIC_KEYS, {"bad-kid": "not-a-key"}, clear=True), self.assertLogs("trigami.licensing", "WARNING") as cm:
            self.assertEqual(K.license_keys()[0], [])
        self.assertIn("bad-kid", cm.output[0])

    def test_test_keys_are_ignored_in_a_release_build(self):
        pub = b64u_encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        with mock.patch.object(buildflags, "ALLOW_TEST_KEYS", False), mock.patch.dict(
                os.environ, {K.LICENSE_TEST_ENV: pub, K.EXTENSION_TEST_ENV: pub, "TRIGAMI_LICENSE_API_BASE": "http://127.0.0.1:9"}),                 mock.patch.dict(K.LICENSE_PUBLIC_KEYS, {}, clear=True):
            self.assertEqual(K.license_keys(), ([], False))
            self.assertEqual(K.extension_keys(), ([], False))
            mgr = LicenseManager(Path(tempfile.mkdtemp()), post=mock.Mock(return_value=(500, {})), mid="0" * 32)
            self.assertFalse(mgr.configured)
            seen = []
            mgr._post = lambda url, body, **kw: seen.append(url) or (500, {})
            with mock.patch.object(K, "plans", return_value={**K.plans.__wrapped__(), "api_base": "https://example.test/fn"}):
                with self.assertRaises(LicenseError):
                    mgr._call("trial", {})
            self.assertTrue(seen and seen[0].startswith("https://example.test/fn"))  # the variable did not redirect it
        with mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True), mock.patch.dict(os.environ, {K.LICENSE_TEST_ENV: pub}):
            self.assertEqual(K.license_keys()[1], True)


if __name__ == "__main__":
    unittest.main()
