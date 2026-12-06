"""Build 44 notifications (trigami/notify, ui/notify_api): RFC 8291 encryption, VAPID, endpoint validation, the device
store, secrets handling, ntfy, SMTP, pruning, and the remote-device exemption. Fakes only: an in-memory secret store, a fake
push transport and a fake SMTP object. Nothing here touches a push service, ntfy.sh, a mail server or Telegram."""

import base64
import json
import logging
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from trigami.notify import channels, vault, webpush
from trigami.notify.devices import DeviceStore, device_id
from trigami.notify.notifier import clean_project, kind_for, make_title
from trigami.notify.webpush import NotifyError, b64u, b64u_decode

from .ui_harness import Client, GuiCase


def dec(text):
    return b64u_decode(text)


def make_device(endpoint="https://fcm.googleapis.com/fcm/send/abc123"):
    """A fake browser subscription: (device record for the store, the browser-side private key)."""
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = webpush._public_bytes(priv.public_key())
    auth = os.urandom(16)
    return {"endpoint": endpoint, "p256dh": b64u(pub), "auth": b64u(auth)}, priv, auth


def decrypt(body, ua_private, auth_secret):
    """What a browser does with an aes128gcm push body."""
    salt, rs, idlen = body[:16], struct.unpack(">I", body[16:20])[0], body[20]
    as_public = body[21:21 + idlen]
    record = body[21 + idlen:]
    ua_public = webpush._public_bytes(ua_private.public_key())
    ecdh = ua_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth_secret, info=b"WebPush: info\x00" + ua_public + as_public).derive(ecdh)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    plain = AESGCM(cek).decrypt(nonce, record, None)
    assert rs == 4096 and plain.endswith(b"\x02")
    return plain[:-1]


class FakeTransport:
    def __init__(self, status=201):
        self.status, self.calls = status, []

    def __call__(self, url, headers, body, timeout=15.0):
        self.calls.append((url, dict(headers), body))
        if isinstance(self.status, Exception):
            raise self.status
        return self.status


class FakeSmtp:
    def __init__(self):
        self.log, self.sent = [], []

    def ehlo(self):
        self.log.append("ehlo")

    def starttls(self, context=None):
        self.log.append("starttls")

    def login(self, user, password):
        self.log.append(("login", user, password))

    def send_message(self, msg):
        self.log.append("send")
        self.sent.append(msg)

    def quit(self):
        self.log.append("quit")


class VectorTests(unittest.TestCase):
    """RFC 8291 section 5 / Appendix A worked example."""

    def test_rfc8291_appendix_a(self):
        as_private = ec.derive_private_key(int.from_bytes(dec("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
        ua_public = dec("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4")
        self.assertEqual(b64u(webpush._public_bytes(as_private.public_key())),
                         "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8")
        body = webpush.encrypt(b"When I grow up, I want to be a watermelon", ua_public, dec("BTBZMqHH6r4Tts7J_aSIgg"),
                               as_private=as_private, salt=dec("DGv6ra1nlYgDCS1FRnbzlw"))
        expected = ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
                    "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
        self.assertEqual(b64u(body), expected)

    def test_too_long_plaintext_refused(self):
        dev, _priv, _auth = make_device()
        with self.assertRaises(NotifyError):
            webpush.encrypt(b"x" * 201, dec(dev["p256dh"]), dec(dev["auth"]))

    def test_round_trip_and_fresh_key_each_time(self):
        dev, priv, auth = make_device()
        a = webpush.encrypt(b"hello", dec(dev["p256dh"]), auth)
        b = webpush.encrypt(b"hello", dec(dev["p256dh"]), auth)
        self.assertEqual(decrypt(a, priv, auth), b"hello")
        self.assertNotEqual(a, b)


class VapidTests(unittest.TestCase):
    def test_jwt_format_and_signature(self):
        key = ec.generate_private_key(ec.SECP256R1())
        jwt = webpush.build_jwt(key, "https://fcm.googleapis.com", "mailto:me@example.com", now=1_000_000)
        h, c, s = jwt.split(".")
        self.assertEqual(json.loads(dec(h)), {"typ": "JWT", "alg": "ES256"})
        claims = json.loads(dec(c))
        self.assertEqual(claims, {"aud": "https://fcm.googleapis.com", "exp": 1_000_000 + 12 * 3600, "sub": "mailto:me@example.com"})
        sig = dec(s)
        self.assertEqual(len(sig), 64)  # raw r||s, not DER
        r, sv = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
        key.public_key().verify(encode_dss_signature(r, sv), f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_send_headers(self):
        key = ec.generate_private_key(ec.SECP256R1())
        dev, priv, auth = make_device()
        t = FakeTransport()
        self.assertEqual(webpush.send(dev, b'{"t":"x","u":"/"}', key, "https://trigami.dev", t), 201)
        url, headers, body = t.calls[0]
        self.assertEqual(url, dev["endpoint"])
        self.assertEqual(headers["Content-Encoding"], "aes128gcm")
        self.assertIn("TTL", headers)
        self.assertTrue(headers["Authorization"].startswith("vapid t="))
        self.assertTrue(headers["Authorization"].endswith(", k=" + webpush.vapid_public_b64(key)))
        self.assertEqual(decrypt(body, priv, auth), b'{"t":"x","u":"/"}')

    def test_bad_sub_falls_back(self):
        self.assertEqual(webpush.valid_sub("javascript:alert(1)"), webpush.DEFAULT_SUB)
        self.assertEqual(webpush.valid_sub("mailto:a@b.co"), "mailto:a@b.co")

    def test_private_key_round_trip(self):
        key = ec.generate_private_key(ec.SECP256R1())
        again = webpush.vapid_private_from_b64(webpush.vapid_private_to_b64(key))
        self.assertEqual(webpush.vapid_public_b64(again), webpush.vapid_public_b64(key))


class EndpointTests(unittest.TestCase):
    def test_good_hosts(self):
        for ep in ("https://fcm.googleapis.com/fcm/send/abc", "https://updates.push.services.mozilla.com/wpush/v2/abc",
                   "https://wns2-par02p.notify.windows.com/w/?token=abc", "https://web.push.apple.com/abc",
                   "https://android.googleapis.com/gcm/send/abc", "https://FCM.googleapis.com/x"):
            self.assertEqual(webpush.validate_endpoint(ep), ep)

    def test_bad_endpoints(self):
        for ep in ("http://fcm.googleapis.com/x", "https://evil.example.com/x", "https://fcm.googleapis.com.evil.com/x",
                   "https://evilfcm.googleapis.com/x", "https://user:pw@fcm.googleapis.com/x", "https://fcm.googleapis.com@evil.com/x",
                   "https://fcm.googleapis.com:8443/x", "https://127.0.0.1/x", "https://10.0.0.5/x", "https://192.168.1.2/x",
                   "https://[::1]/x", "https://169.254.169.254/x", "https://localhost/x", "https://notify.windows.com/x",
                   "https://fcm.googleapis.com/x#frag", "ftp://fcm.googleapis.com/x", "", None, 5, "https://",
                   "https://fcm.googleapis.com/x y", "https://fcm.googleapis.com/" + "a" * 3000, "https://fcm.googleapis.com./x"):
            with self.assertRaises(NotifyError, msg=repr(ep)[:60]):
                webpush.validate_endpoint(ep)

    def test_bad_keys(self):
        dev, _p, _a = make_device()
        webpush.validate_keys(dev["p256dh"], dev["auth"])
        for pub, auth in (("AAAA", dev["auth"]), (dev["p256dh"], "AAAA"), (b64u(b"\x04" + b"\x01" * 64), dev["auth"]),
                          ("", ""), (None, None), ("!!!", dev["auth"])):
            with self.assertRaises(NotifyError):
                webpush.validate_keys(pub, auth)


class DeviceStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.store = DeviceStore(self.home)

    def test_round_trip_and_public_view(self):
        dev, _p, _a = make_device()
        out = self.store.add(dev["endpoint"], dev["p256dh"], dev["auth"], "  My\x07 phone\n")
        self.assertEqual(out["label"], "My phone")
        self.assertEqual(out["service"], "fcm.googleapis.com")
        again = DeviceStore(self.home).all()
        self.assertEqual(again[0]["endpoint"], dev["endpoint"])
        listing = json.dumps(self.store.listing())
        self.assertNotIn(dev["p256dh"], listing)
        self.assertNotIn(dev["auth"], listing)
        self.assertNotIn("abc123", listing)  # the endpoint path is a bearer address

    def test_same_endpoint_replaces_not_duplicates(self):
        dev, _p, _a = make_device()
        self.store.add(dev["endpoint"], dev["p256dh"], dev["auth"], "one")
        self.store.add(dev["endpoint"], dev["p256dh"], dev["auth"], "two")
        self.assertEqual([d["label"] for d in self.store.all()], ["two"])

    def test_remove_and_limit_and_rejects(self):
        dev, _p, _a = make_device()
        self.store.add(dev["endpoint"], dev["p256dh"], dev["auth"], "x")
        self.assertTrue(self.store.remove(device_id(dev["endpoint"])))
        self.assertFalse(self.store.remove(device_id(dev["endpoint"])))
        with self.assertRaises(NotifyError):
            self.store.add("https://evil.example.com/x", dev["p256dh"], dev["auth"], "x")
        with self.assertRaises(NotifyError):
            self.store.add(dev["endpoint"], "AAAA", dev["auth"], "x")
        for i in range(20):
            d, _p, _a = make_device(f"https://fcm.googleapis.com/fcm/send/n{i}")
            self.store.add(d["endpoint"], d["p256dh"], d["auth"], str(i))
        d, _p, _a = make_device("https://fcm.googleapis.com/fcm/send/one-too-many")
        with self.assertRaises(NotifyError):
            self.store.add(d["endpoint"], d["p256dh"], d["auth"], "x")

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_file_is_owner_only(self):
        dev, _p, _a = make_device()
        self.store.add(dev["endpoint"], dev["p256dh"], dev["auth"], "x")
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)

    def test_damaged_file_reads_as_empty(self):
        self.store.path.write_text("{nope", encoding="utf-8")
        self.assertEqual(self.store.all(), [])


class NotifierCase(GuiCase):
    def setUp(self):
        super().setUp()
        self.app = self.inst.app
        self.mem = vault.MemoryStore()
        vault.use_store(self.mem)
        self.addCleanup(vault.use_store, None, probed=False)
        self.transport = FakeTransport()
        self.smtp = FakeSmtp()
        self.n = self.app.notifier
        self.n.transport = self.transport
        self.n.smtp_factory = lambda host, port, use_ssl, timeout: self._smtp(host, port, use_ssl)
        self.smtp_args = []
        self.n.synchronous = True
        self.dev, self.priv, self.auth = make_device()
        self.n.devices.add(self.dev["endpoint"], self.dev["p256dh"], self.dev["auth"], "test phone")

    def _smtp(self, host, port, use_ssl):
        self.smtp_args.append((host, port, use_ssl))
        return self.smtp

    def gui_json(self):
        p = Path(self.app.home) / "gui.json"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def everything_on_disk(self):
        out = []
        for p in Path(self.app.home).rglob("*"):
            if p.is_file():
                try:
                    out.append(p.read_text(encoding="utf-8", errors="ignore"))
                except OSError:
                    pass
        return "\n".join(out)


class NotifierTests(NotifierCase):
    def test_run_end_sends_only_title_and_link(self):
        summary = {"run": "r1", "status": "done", "steps": 3,
                   "final": "SECRET-ANSWER sk-abc123 def secret(): pass", "card": {"state": "needs_you", "next_steps": ["run python bot.py"]}}
        self.assertEqual(self.n.run_ended(summary, "c1a2b3", "My Project"), "run_needs_you")
        url, headers, body = self.transport.calls[0]
        plain = decrypt(body, self.priv, self.auth)
        self.assertEqual(json.loads(plain), {"t": "My Project: Done, needs you", "u": "/#chat=c1a2b3"})
        self.assertLessEqual(len(plain), 200)
        self.assertNotIn(b"SECRET", plain)
        self.assertNotIn(b"bot.py", plain)

    def test_kinds(self):
        self.assertEqual(kind_for({"status": "done"}), "run_finished")
        self.assertEqual(kind_for({"status": "done", "card": {"state": "needs_you"}}), "run_needs_you")
        self.assertEqual(kind_for({"status": "budget"}), "run_stopped")
        self.assertEqual(kind_for({"status": "tests_failed"}), "run_failed")
        self.assertEqual(kind_for({"status": "provider_error", "card": {"state": "failed"}}), "run_failed")
        self.assertIsNone(kind_for({"status": "canceled"}))
        self.assertIsNone(self.n.run_ended({"status": "canceled"}, "c1", "P"))
        self.assertEqual(self.transport.calls, [])

    def test_title_is_cleaned_and_truncated(self):
        self.assertEqual(clean_project("a\x1b[31m‮b\nc"), "a [31m b c")
        self.assertLessEqual(len(clean_project("x" * 500)), 40)
        self.assertEqual(clean_project(""), "Trigami")
        self.assertEqual(make_title("P", "approval"), "P: needs your OK")
        long = webpush.payload_bytes("é" * 300, "/#chat=abc")
        self.assertLessEqual(len(long), 200)
        self.assertEqual(json.loads(long)["u"], "/#chat=abc")

    def test_bad_chat_id_gives_plain_link(self):
        self.n.run_ended({"status": "done"}, "../../x?y=1", "P")
        plain = decrypt(self.transport.calls[0][2], self.priv, self.auth)
        self.assertEqual(json.loads(plain)["u"], "/")

    def test_bus_notice_event(self):
        sub = self.app.bus.subscribe_with_snapshot(None, lambda: {})
        client = sub[0]
        self.n.run_ended({"run": "r9", "status": "done"}, "chat1", "Proj")
        frames = []
        while not client.queue.empty():
            frames.append(client.queue.get_nowait().decode())
        text = "".join(frames)
        self.assertIn("event: notice", text)
        data = json.loads(text.split("event: notice")[1].split("data: ", 1)[1].split("\n")[0])
        self.assertEqual(data, {"kind": "run_finished", "title": "Proj: Finished", "chat": "chat1", "run": "r9"})

    def test_410_and_404_prune_but_500_does_not(self):
        for status, left in ((410, 0), (404, 0), (500, 1), (201, 1)):
            self.n.devices.add(self.dev["endpoint"], self.dev["p256dh"], self.dev["auth"], "d")
            self.transport.status = status
            self.n.run_ended({"status": "done"}, "c", "P")
            self.assertEqual(len(self.n.devices.all()), left, status)
            for d in self.n.devices.all():
                self.n.devices.remove(device_id(d["endpoint"]))

    def test_transport_error_does_not_raise_or_prune(self):
        self.transport.status = NotifyError("Could not reach the push service (OSError).")
        self.n.run_ended({"status": "done"}, "c", "P")
        self.assertEqual(len(self.n.devices.all()), 1)

    def test_webpush_disabled_sends_nothing(self):
        self.n.update_settings({"webpush": {"enabled": False}})
        self.n.run_ended({"status": "done"}, "c", "P")
        self.assertEqual(self.transport.calls, [])

    def test_no_secret_store_means_no_push_not_a_crash(self):
        vault.use_store(None)
        self.n._vapid = None
        self.n.run_ended({"status": "done"}, "c", "P")
        self.assertEqual(self.transport.calls, [])
        with self.assertRaises(NotifyError):
            self.n.vapid_public()

    def test_vapid_private_key_only_in_secret_store(self):
        pub = self.n.vapid_public()
        priv = self.mem.data[vault.VAPID_ACCOUNT]
        self.assertEqual(webpush.vapid_public_b64(webpush.vapid_private_from_b64(priv)), pub)
        self.n.update_settings({"ntfy": {"enabled": True}, "email": {"host": "smtp.example.com", "password": "hunter2-pw"}})
        with self.assertLogs("trigami.notify", level="DEBUG") as logs:
            logging.getLogger("trigami.notify").warning("marker")
            self.transport.status = 410
            self.n.devices.add(self.dev["endpoint"], self.dev["p256dh"], self.dev["auth"], "x")
            self.n.run_ended({"status": "done"}, "c", "P")
        self.assertNotIn(priv, self.everything_on_disk())
        self.assertNotIn("hunter2-pw", self.everything_on_disk())
        for sensitive in (priv, "hunter2-pw", self.dev["auth"], self.dev["p256dh"]):
            self.assertNotIn(sensitive, "\n".join(logs.output))
            self.assertNotIn(sensitive, json.dumps(self.n.view()))
        self.assertNotIn(priv, b"".join(c[2] for c in self.transport.calls).decode("latin-1"))
        # the same key comes back after a restart
        self.n._vapid = None
        self.assertEqual(self.n.vapid_public(), pub)

    def test_approval_listener(self):
        self.n.attach_broker()
        self.n.attach_broker()  # idempotent
        self.assertEqual(self.app.broker._listeners.count(self.n._on_broker), 1)
        self.n._on_broker("pending", {"id": "card1", "tool": "run_shell", "args_text": "rm -rf secret-thing"})
        self.n._on_broker("pending", {"id": "card1"})  # the same card is not announced twice
        self.assertEqual(len(self.transport.calls), 1)
        plain = decrypt(self.transport.calls[0][2], self.priv, self.auth)
        self.assertNotIn(b"rm -rf", plain)
        self.assertIn(b"needs your OK", plain)
        self.app.braveheart = True  # build 76: the broker never publishes "pending" for a card it auto-answers, so a pending one is announced
        self.n._on_broker("pending", {"id": "card2"})
        self.assertEqual(len(self.transport.calls), 2)
        self.n._on_broker("resolved", {"id": "card3"})
        self.assertEqual(len(self.transport.calls), 2)

    def test_telegram_adapter_sends_nothing_new(self):
        phone = mock.Mock()
        phone.active.return_value = True
        self.app._phone = phone
        self.n.run_ended({"status": "done"}, "c", "P")
        self.n.approval("P", "c")
        phone.notify_text.assert_not_called()
        phone.send_test.assert_not_called()
        self.assertEqual(self.n.channels["telegram"].send("run_finished", "t", "/"), {"sent": 0})


class NtfyTests(NotifierCase):
    def test_off_by_default_and_nothing_sent(self):
        s = self.n.settings()["ntfy"]
        self.assertFalse(s["enabled"])
        self.assertEqual(s["topic"], "")
        self.n.run_ended({"status": "done"}, "c", "P")
        self.assertEqual([c for c in self.transport.calls if "ntfy" in c[0]], [])

    def test_topic_entropy_and_qr(self):
        v = self.n.update_settings({"ntfy": {"enabled": True}})["ntfy"]
        topic = v["topic"]
        self.assertTrue(topic.startswith("trigami-"))
        raw = dec(topic[len("trigami-"):])
        self.assertGreaterEqual(len(raw) * 8, 128)
        self.assertGreater(len(set(raw)), 8)
        self.assertEqual(v["url"], "https://ntfy.sh/" + topic)
        self.assertTrue(v["qr"].startswith("data:image/svg+xml;base64,"))
        self.assertIn("public", v["note"])
        self.assertEqual(self.n.update_settings({"ntfy": {}})["ntfy"]["topic"], topic)  # kept
        self.assertNotEqual(self.n.update_settings({"ntfy": {"regenerate": True}})["ntfy"]["topic"], topic)
        topics = {channels.new_topic() for _ in range(50)}
        self.assertEqual(len(topics), 50)

    def test_send_posts_title_only(self):
        topic = self.n.update_settings({"ntfy": {"enabled": True}})["ntfy"]["topic"]
        self.n.devices.remove(device_id(self.dev["endpoint"]))
        self.n.run_ended({"status": "done", "final": "private words"}, "chatx", "Proj")
        url, headers, body = self.transport.calls[0]
        self.assertEqual(url, "https://ntfy.sh/" + topic)
        self.assertEqual(body.decode(), "Proj: Finished")
        self.assertNotIn("chatx", body.decode())
        self.assertEqual(self.n.test("ntfy"), {"message": "Sent to ntfy."})

    def test_test_before_enabling_explains(self):
        with self.assertRaises(NotifyError):
            self.n.test("ntfy")


class EmailTests(NotifierCase):
    def setUp(self):
        super().setUp()
        self.n.devices.remove(device_id(self.dev["endpoint"]))
        self.n.update_settings({"email": {"enabled": True, "host": "smtp.example.com", "port": 587, "starttls": True,
                                          "user": "me@example.com", "from": "me@example.com", "to": "you@example.com",
                                          "password": "pw-XYZ-123"}})

    def test_password_only_in_secret_store(self):
        self.assertEqual(self.mem.data[vault.SMTP_ACCOUNT], "pw-XYZ-123")
        self.assertNotIn("pw-XYZ-123", self.everything_on_disk())
        view = self.n.view()["email"]
        self.assertTrue(view["password_set"])
        self.assertNotIn("pw-XYZ-123", json.dumps(view))
        self.assertNotIn("password", {k for k in self.n.settings()["email"]})

    def test_sends_with_starttls_and_login(self):
        self.n.run_ended({"status": "done", "final": "do not leak"}, "c", "Proj")
        self.assertEqual(self.smtp_args, [("smtp.example.com", 587, False)])
        self.assertEqual(self.smtp.log[:3], ["ehlo", "starttls", "ehlo"])
        self.assertIn(("login", "me@example.com", "pw-XYZ-123"), self.smtp.log)
        msg = self.smtp.sent[0]
        self.assertEqual(msg["Subject"], "Proj: Finished")
        self.assertEqual((msg["From"], msg["To"]), ("me@example.com", "you@example.com"))
        self.assertNotIn("do not leak", msg.as_string())
        self.assertEqual(self.smtp.log[-1], "quit")

    def test_login_refused_without_tls(self):
        with self.assertRaises(NotifyError):
            self.n.update_settings({"email": {"starttls": False}})
        self.assertEqual(self.smtp_args, [])

    def test_header_injection_and_bad_values_refused(self):
        for patch in ({"to": "a@b.co\r\nBcc: x@y.zz"}, {"host": "bad host"}, {"port": 0}, {"port": "25"}, {"from": "not an address"}):
            with self.assertRaises(NotifyError, msg=str(patch)):
                self.n.update_settings({"email": patch})

    def test_server_error_message_hides_details(self):
        import smtplib

        class Boom(FakeSmtp):
            def login(self, user, password):
                raise smtplib.SMTPAuthenticationError(535, b"bad login pw-XYZ-123")
        self.smtp = Boom()
        with self.assertRaises(NotifyError) as cm:
            self.n.test("email")
        self.assertNotIn("pw-XYZ-123", str(cm.exception))

    def test_empty_password_clears_it(self):
        self.n.update_settings({"email": {"password": ""}})
        self.assertNotIn(vault.SMTP_ACCOUNT, self.mem.data)


# ---- the HTTP surface ------------------------------------------------------------------------------------------
class ApiTests(NotifierCase):
    def test_vapid_and_device_routes(self):
        status, _h, body = self.c.get("/api/notify/vapid")
        self.assertEqual(status, 200)
        self.assertEqual(len(dec(body["key"])), 65)
        self.assertNotIn(self.mem.data[vault.VAPID_ACCOUNT], json.dumps(body))
        d2, _p, _a = make_device("https://updates.push.services.mozilla.com/wpush/v2/zzz")
        status, _h, body = self.c.post("/api/notify/devices", {"endpoint": d2["endpoint"], "keys": {"p256dh": d2["p256dh"], "auth": d2["auth"]}, "label": "Laptop"})
        self.assertEqual(status, 200, body)
        did = body["device"]["id"]
        self.assertEqual(len(body["devices"]), 2)
        self.assertNotIn(d2["auth"], json.dumps(body))
        self.assertEqual(self.c.post("/api/notify/devices", {"endpoint": "https://evil.example.com/x", "keys": {"p256dh": d2["p256dh"], "auth": d2["auth"]}})[0], 400)
        self.assertEqual(self.c.post("/api/notify/devices", {"endpoint": "https://127.0.0.1/x", "p256dh": d2["p256dh"], "auth": d2["auth"]})[0], 400)
        self.assertEqual(self.c.get("/api/notify/devices")[2]["devices"][1]["label"], "Laptop")
        status, _h, body = self.c.delete(f"/api/notify/devices/{did}")
        self.assertEqual((status, len(body["devices"])), (200, 1))
        self.assertEqual(self.c.delete(f"/api/notify/devices/{did}")[0], 404)

    def test_post_needs_the_csrf_header(self):
        r = Client(self.inst, header=False).request("POST", "/api/notify/devices", {"endpoint": "x"})
        self.assertEqual(r[0], 403)

    def test_settings_and_test_routes(self):
        status, _h, body = self.c.post("/api/notify/settings", {"ntfy": {"enabled": True}})
        self.assertEqual(status, 200)
        self.assertTrue(body["ntfy"]["topic"])
        self.assertEqual(self.c.get("/api/notify/settings")[2]["ntfy"]["topic"], body["ntfy"]["topic"])
        self.assertEqual(self.c.post("/api/notify/settings", {"email": {"port": 99999}})[0], 400)
        status, _h, body = self.c.post("/api/notify/test/webpush", {})
        self.assertEqual((status, body["message"]), (200, "Sent to 1 device."))
        self.assertEqual(self.c.post("/api/notify/test/nope", {})[0], 404)
        self.assertEqual(self.c.get("/notify")[0], 200)
        page = self.c.get("/notify")[2].decode()
        self.assertIn("Notify me on this phone/browser", page)
        self.assertIn("Add to Home Screen", page)
        self.assertIn(f'content="{self.inst.token}"', page)
        self.assertEqual(self.c.get("/notify.js")[0], 200)

    def test_routes_registered(self):
        from trigami.ui import api
        self.assertTrue(any("notify/vapid" in p for p in api.ROUTE_PATHS_FOR_TESTS))


class RemoteGateTests(NotifierCase):
    """2.0.0 build 103: a remote device on Free uses the subscribe page, /api/notify/* and the normal GUI (opening Trigami from
    another computer is Free); only the phone console's own routes are refused without Pro."""

    FWD = {"X-Forwarded-For": "100.64.9.9"}

    def setUp(self):
        super().setUp()
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from trigami import licensing
        from trigami.licensing import buildflags, keys as K
        from trigami.licensing.token import b64u_encode
        pub = b64u_encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        for p in (mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True), mock.patch.dict(os.environ, {K.LICENSE_TEST_ENV: pub})):
            p.start()
            self.addCleanup(p.stop)
        licensing.install(self.app.home, post=mock.Mock(), mid="0" * 32)
        self.addCleanup(licensing.uninstall)

    def test_exempt_paths_work_without_pro(self):
        for path in ("/notify", "/notify.js", "/notify.css", "/sw.js", "/manifest.webmanifest", "/logo-mark-192.png",
                     "/logo-mark-512.png", "/api/notify/vapid", "/api/notify/devices"):
            status = self.c.get(path, headers=self.FWD)[0]
            self.assertEqual(status, 200, path)

    def test_remote_can_subscribe_and_unsubscribe(self):
        d2, _p, _a = make_device("https://web.push.apple.com/abc")
        status, _h, body = self.c.request("POST", "/api/notify/devices", {"endpoint": d2["endpoint"], "keys": {"p256dh": d2["p256dh"], "auth": d2["auth"]}, "label": "iPhone"}, headers=self.FWD)
        self.assertEqual(status, 200, body)
        status, _h, body = self.c.request("DELETE", f"/api/notify/devices/{body['device']['id']}", headers=self.FWD)
        self.assertEqual(status, 200)
        no_header = Client(self.inst, header=False).request("POST", "/api/notify/devices", {"endpoint": "x"}, headers=self.FWD)
        self.assertEqual(no_header[0], 403)

    def test_the_gui_is_free_and_only_the_phone_console_is_refused(self):
        for path in ("/", "/api/state", "/app.js", "/app.css", "/help.js"):
            self.assertEqual(self.c.get(path, headers=self.FWD)[0], 200, path)
        for path in ("/notify/", "/notify.html", "/notifyx", "/sw.js/x", "/api/notifyx", "/trigami.ico.bak", "/fonts/x.woff2",
                     "/manifest.webmanifest.js", "/logo-mark-192.png/x"):
            self.assertEqual(self.c.get(path, headers=self.FWD)[0], 404, path)  # still an exact allowlist of files
        self.assertEqual(self.c.get("/api/phone/console", headers=self.FWD)[0], 200)  # the view says "Pro"; pairing is refused
        status, _h, body = self.c.request("POST", "/api/phone/console/pair", {}, headers=self.FWD)
        self.assertEqual(status, 403)
        self.assertIn("Pro", body["error"])

    def test_remote_cannot_change_settings_or_send_tests(self):
        self.assertEqual(self.c.request("POST", "/api/notify/settings", {"ntfy": {"enabled": True}}, headers=self.FWD)[0], 403)
        self.assertEqual(self.c.request("POST", "/api/notify/test/email", {}, headers=self.FWD)[0], 403)
        self.assertEqual(self.c.get("/api/notify/settings", headers=self.FWD)[0], 403)  # the ntfy topic is a read key
        self.assertFalse(self.n.settings()["ntfy"]["enabled"])

    def test_no_cookie_still_401(self):
        self.assertEqual(Client(self.inst, cookie=False, header=False).get("/notify", headers=self.FWD)[0], 401)
        self.assertEqual(Client(self.inst, cookie=False, header=False).get("/api/notify/vapid", headers=self.FWD)[0], 401)

    def test_helper_is_exact(self):
        from trigami.ui.server import is_phone_console_path
        self.assertTrue(is_phone_console_path("/api/phone/console"))
        self.assertTrue(is_phone_console_path("/api/phone/console/pair"))
        self.assertFalse(is_phone_console_path("/api/phone/consolex"))
        self.assertFalse(is_phone_console_path("/api/phone"))  # Telegram approval pings stay free
        self.assertFalse(is_phone_console_path("/api/state"))
        self.assertFalse(is_phone_console_path("/notify"))


if __name__ == "__main__":
    unittest.main()
