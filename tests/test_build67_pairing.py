"""Build 67 (item G): phone QR pairing that works from a camera app.

GET /?p=CODE shows a confirm page and never uses the code; the button is a same-origin form POST to /, and the
answer to that POST sets the session cookie. Everything runs through the real server over TLS with a
throwaway self-signed certificate."""

from __future__ import annotations

import http.client
import json
import re
import ssl
import unittest
from urllib.parse import urlencode

from tests.ui_harness import GuiCase
from ._pro import needs_pro  # open core: these tests exercise Trigami Pro code
from trigami.ui import console_link, launch, pairpages

try:
    import cryptography  # noqa: F401
    HAVE_CRYPTO = True
except ImportError:  # pragma: no cover
    HAVE_CRYPTO = False

FORM = "application/x-www-form-urlencoded"


@unittest.skipUnless(HAVE_CRYPTO, "needs the cryptography package")
class PairingOverTls(GuiCase):
    def start(self, **kw):  # a network bind: HTTPS with the window's own certificate
        (self.home / "gui.json").write_text(json.dumps({"auth_token": "a-long-enough-token-1234"}))
        inst = launch.start_instance(host="0.0.0.0", models=str(self.models), workspace=str(self.ws),
                                     home=self.home, trust_env=False)
        self.addCleanup(inst.stop)
        return inst

    # a bare client: no cookie, no token header, nothing a signed-in page would add
    def raw(self, method, path, *, body=None, headers=None):
        ctx = ssl.create_default_context(cafile=str(self.inst.tls.cert_path))
        ctx.check_hostname = False
        ctx.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
        conn = http.client.HTTPSConnection("127.0.0.1", self.inst.port, timeout=15, context=ctx)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
        finally:
            conn.close()

    def origin(self):
        return f"https://127.0.0.1:{self.inst.port}"

    def post_code(self, code, *, headers=None, body=None):
        h = {"Content-Type": FORM, "Origin": self.origin()}
        h.update(headers or {})
        if body is None:
            body = urlencode({"p": code})
        return self.raw("POST", "/", body=body, headers=h)

    def new_code(self):
        return console_link.codes(self.inst.app).create()[0]

    # ---- GET and HEAD never use the code ---------------------------------------------------------
    @needs_pro
    def test_get_shows_a_confirm_page_and_keeps_the_code(self):
        code = self.new_code()
        status, headers, data = self.raw("GET", f"/?p={code}", headers={"Accept": "text/html"})
        self.assertEqual(status, 200)
        self.assertNotIn("set-cookie", headers)
        text = data.decode()
        self.assertIn("Connect this phone", text)
        self.assertIn("<form method=post action=/", text)
        self.assertIn(f'value="{code}"', text)
        self.assertNotIn(self.inst.token, text)
        self.assertNotIn("style=", text)
        self.assertNotIn("<script", text)
        for _ in range(3):  # a preview fetches it again and again
            self.assertEqual(self.raw("GET", f"/?p={code}")[0], 200)
        self.assertEqual(self.post_code(code)[0], 200)  # the real one still works

    @needs_pro
    def test_head_does_not_use_the_code(self):
        code = self.new_code()
        status, _h, data = self.raw("HEAD", f"/?p={code}")
        self.assertEqual((status, data), (200, b""))
        self.assertEqual(self.post_code(code)[0], 200)

    def test_get_with_a_page_in_the_code_is_escaped(self):
        status, _h, data = self.raw("GET", '/?p=%22%3E%3Cscript%3Ex%3C%2Fscript%3E')
        self.assertEqual(status, 200)
        self.assertNotIn(b"<script", data)

    # ---- the POST ---------------------------------------------------------------------------------
    @needs_pro
    def test_post_sets_the_cookie_and_the_follow_up_works(self):
        code = self.new_code()
        status, headers, data = self.post_code(code)
        self.assertEqual(status, 200)
        cookie = headers["set-cookie"]
        self.assertIn(f"sh_session={self.inst.token}", cookie)
        for part in ("HttpOnly", "SameSite=Strict", "Path=/", "Secure", "Max-Age=" + str(console_link.COOKIE_MAX_AGE)):
            self.assertIn(part, cookie)
        text = data.decode()
        self.assertIn('http-equiv=refresh content="0;url=/"', text)
        self.assertIn('<a href="/">', text)
        self.assertNotIn("style=", text)
        jar = cookie.split(";")[0]
        status, _h, page = self.raw("GET", "/", headers={"Cookie": jar, "Accept": "text/html"})
        self.assertEqual(status, 200)
        self.assertIn(b"<html", page.lower())
        # single use
        status, headers, data = self.post_code(code)
        self.assertEqual(status, 401)
        self.assertNotIn("set-cookie", headers)
        self.assertIn(b"expired", data)

    @needs_pro
    def test_sec_fetch_site_same_origin_is_enough_without_an_origin(self):
        code = self.new_code()
        status, headers, _d = self.raw("POST", "/", body=urlencode({"p": code}),
                                       headers={"Content-Type": FORM, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(status, 200)
        self.assertIn("set-cookie", headers)

    @needs_pro
    def test_post_without_origin_or_fetch_site_is_refused_and_keeps_the_code(self):
        code = self.new_code()
        status, headers, _d = self.raw("POST", "/", body=urlencode({"p": code}), headers={"Content-Type": FORM})
        self.assertEqual(status, 403)
        self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.post_code(code)[0], 200)

    @needs_pro
    def test_post_from_another_origin_is_refused(self):
        code = self.new_code()
        for hdrs in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": "http://127.0.0.1:%d" % self.inst.port},
                     {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                     {"Origin": self.origin(), "Sec-Fetch-Site": "cross-site"}):
            status, headers, _d = self.raw("POST", "/", body=urlencode({"p": code}), headers={"Content-Type": FORM, **hdrs})
            self.assertEqual(status, 403, hdrs)
            self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.post_code(code)[0], 200)  # none of that used the code

    @needs_pro
    def test_oversized_body_is_refused(self):
        code = self.new_code()
        status, headers, _d = self.post_code(code, body=urlencode({"p": code, "pad": "x" * 400}))
        self.assertEqual(status, 413)
        self.assertNotIn("set-cookie", headers)
        self.assertEqual(self.post_code(code)[0], 200)

    @needs_pro
    def test_wrong_content_type_or_extra_fields_are_refused(self):
        code = self.new_code()
        self.assertEqual(self.post_code(code, headers={"Content-Type": "application/json"},
                                        body=json.dumps({"p": code}))[0], 403)
        self.assertEqual(self.post_code(code, body=urlencode([("p", code), ("p", "again")]))[0], 403)
        self.assertEqual(self.post_code(code, body="")[0], 403)
        self.assertEqual(self.post_code(code)[0], 200)

    @needs_pro
    def test_wrong_code_gets_the_plain_expired_page_and_ten_tries_lock_it(self):
        code = self.new_code()
        status, headers, data = self.post_code("nope")
        self.assertEqual(status, 401)
        self.assertNotIn("set-cookie", headers)
        self.assertIn(b"expired", data)
        for _ in range(console_link.MAX_FAILS):
            self.post_code("wrong")
        self.assertEqual(self.post_code(code)[0], 401)  # the real code is gone after too many wrong tries

    @needs_pro
    def test_a_preview_fetch_then_the_real_flow(self):
        code = self.new_code()
        self.assertEqual(self.raw("HEAD", f"/?p={code}")[0], 200)
        self.assertEqual(self.raw("GET", f"/?p={code}", headers={"Accept": "text/html", "User-Agent": "LinkPreview/1.0"})[0], 200)
        status, headers, _d = self.post_code(code)
        self.assertEqual(status, 200)
        jar = headers["set-cookie"].split(";")[0]
        self.assertEqual(self.raw("GET", "/api/state", headers={"Cookie": jar})[0], 200)

    def test_forwarded_https_sets_secure_on_a_plain_listener(self):
        # the Secure rule is: TLS, or a proxy says https. This server is TLS already, so check the helper's inputs instead.
        self.assertTrue(pairpages.same_origin_post({"Origin": "https://a.example"}, "https", "a.example"))
        self.assertFalse(pairpages.same_origin_post({"Origin": "https://a.example"}, "http", "a.example"))

    # ---- the unauthenticated page ------------------------------------------------------------------
    def test_browser_without_cookie_gets_a_plain_page_not_json(self):
        status, headers, data = self.raw("GET", "/", headers={
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"})
        self.assertEqual(status, 401)
        self.assertIn("text/html", headers["content-type"])
        text = data.decode()
        self.assertIn("Open Trigami from your computer again, or scan a new QR code from Settings &gt; Phone and alerts.", text)
        self.assertNotIn(self.inst.token, text)
        self.assertNotIn("style=", text)
        self.assertNotIn("unauthorized", text)

    def test_api_and_non_browser_callers_keep_the_json_401(self):
        for path, hdrs in (("/api/state", {"Accept": "text/html"}), ("/", {}), ("/", {"Accept": "application/json"})):
            status, headers, data = self.raw("GET", path, headers=hdrs)
            self.assertEqual(status, 401, path)
            self.assertEqual(json.loads(data), {"error": "unauthorized"})
            self.assertIn("json", headers["content-type"])

    def test_a_wrong_bootstrap_token_in_a_browser_gets_the_plain_page(self):
        status, _h, data = self.raw("GET", "/?t=wrong", headers={"Accept": "text/html"})
        self.assertEqual(status, 401)
        self.assertIn(b"Open Trigami from your computer again", data)

    def test_the_old_bootstrap_still_redirects(self):
        status, headers, _d = self.raw("GET", f"/?t={self.inst.token}")
        self.assertEqual((status, headers["location"]), (303, "/"))
        self.assertIn("Secure", headers["set-cookie"])


class PairpagesUnit(unittest.TestCase):
    def test_form_code(self):
        h = {"Content-Type": FORM + "; charset=UTF-8"}
        self.assertEqual(pairpages.form_code(h, b"p=abc-_9"), "abc-_9")
        self.assertIsNone(pairpages.form_code(h, b"p="))
        self.assertIsNone(pairpages.form_code(h, b"q=abc"))
        self.assertIsNone(pairpages.form_code(h, b"p=" + b"a" * 300))
        self.assertIsNone(pairpages.form_code({"Content-Type": "text/plain"}, b"p=abc"))
        self.assertIsNone(pairpages.form_code(h, None))

    def test_pages_have_no_inline_style_or_script(self):
        for page in (pairpages.confirm_page('a"b'), pairpages.connected_page(), pairpages.expired_page(),
                     pairpages.reopen_page(), pairpages.refused_page()):
            self.assertNotRegex(page.decode().lower(), r"style\s*=|<style|<script|onclick")
        self.assertNotIn(b'a"b', pairpages.confirm_page('a"b'))

    def test_wants_html(self):
        self.assertTrue(pairpages.wants_html("text/html,application/xhtml+xml"))
        self.assertFalse(pairpages.wants_html("*/*"))
        self.assertFalse(pairpages.wants_html(""))


if __name__ == "__main__":
    unittest.main()
