"""Private mode scrubber (trigami/privacy.py): each category, the word list, the limit. Pure text, no I/O."""

import unittest

from trigami.privacy import LIMIT, REDACTED, clean_words, scrub, summary


class ScrubTests(unittest.TestCase):
    def check(self, text, category, secret, **kw):
        out, hits = scrub(text, **kw)
        self.assertNotIn(secret, out, out)
        self.assertIn(REDACTED, out)
        self.assertGreaterEqual(hits.get(category, 0), 1, hits)
        return out

    def test_windows_path_even_with_a_space(self):
        out = self.check(r"it fails in C:\Users\Pat Smith\projects\x.py today", "path", "Smith")
        self.assertNotIn("projects", out)
        self.assertIn("today", out)
        self.check(r"share \\fileserver\team\plans.docx", "path", "fileserver")

    def test_posix_path(self):
        self.check("cannot read /home/pat/notes/a.txt now", "path", "/home/pat")
        self.check("see ~/work/secret.txt", "path", "secret.txt")

    def test_ordinary_slashes_survive(self):
        out, hits = scrub("choose and/or TCP/IP, a 3/4 split")
        self.assertEqual(out, "choose and/or TCP/IP, a 3/4 split")
        self.assertEqual(hits, {})

    def test_email(self):
        self.check("send it to pat.smith+x@example.co.uk please", "email", "pat.smith")

    def test_ip_addresses(self):
        self.check("server at 192.168.1.20 times out", "address", "192.168")
        self.check("host fe80::1ff:fe23:4567:890a is down", "address", "fe80")
        out, hits = scrub("meet at 12:30 or 9:45")
        self.assertEqual(hits, {})
        self.assertIn("12:30", out)

    def test_url_host(self):
        out = self.check("fetch https://billing.acme-corp.example/v1/pay?id=7 fails", "url", "acme-corp")
        self.assertNotIn("v1/pay", out)
        self.check("go to www.acme-corp.example now", "url", "acme-corp")

    def test_keys_and_tokens(self):
        for secret in ("sk-abcdef1234567890", "ghp_abcdefghijkl1234", "AKIAABCDEFGHIJKLMNOP",
                       "Bearer abc123def456ghi789", "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                       "QWxhZGRpbjpvcGVuIHNlc2FtZTEyMzQ1Njc4OTA="):
            out, hits = scrub(f"the value {secret} was rejected")
            self.assertNotIn(secret.split()[-1], out, secret)
            self.assertGreaterEqual(hits.get("key", 0), 1, secret)

    def test_long_plain_word_is_not_a_key(self):
        out, hits = scrub("a word like internationalizationconfigurations is fine")
        self.assertEqual(hits, {})
        self.assertIn("internationalizationconfigurations", out)

    def test_names_are_hidden_whole_word_and_any_case(self):
        out, hits = scrub("Project Falcon on DEVBOX-box in folder falcon_dir", names=["Falcon", "devbox"])
        self.assertNotIn("alcon", out)
        self.assertNotIn("DEVBOX", out)
        self.assertEqual(hits["name"], 3)
        out, hits = scrub("falconry is a sport", names=["falcon"])
        self.assertIn("falconry", out)  # whole word only

    def test_word_list_never_appears_in_the_output(self):
        words = ["Hendersons", "Project Nimbus", "acme"]
        text = ("The Hendersons owe us; PROJECT   NIMBUS slips; ACME_billing and acme-corp and Acme. "
                "hendersons' file, (Hendersons)")
        out, hits = scrub(text, words=words)
        low = out.lower()
        for w in ("hendersons", "nimbus", "acme"):
            self.assertNotIn(w, low, out)
        self.assertGreaterEqual(hits["private word"], 6)

    def test_word_list_entries_are_regex_safe(self):
        out, _ = scrub("call C++ (beta) a.b now", words=["C++", "a.b", "(beta)", "  ", ""])
        self.assertNotIn("C++", out)
        self.assertNotIn("a.b", out)
        self.assertIn("now", out)

    def test_limit_is_applied_after_scrubbing(self):
        secret = r"C:\Users\Pat\a\b\c\d\e\f\g\h\i\j\k.txt"
        text = secret + " " + "x" * (LIMIT - 20)  # the path alone is short once redacted
        out, _ = scrub(text)
        self.assertEqual(len(out), LIMIT - 20 + len(REDACTED) + 1)  # the whole question fits: nothing cut early
        out, _ = scrub("y" * 2000)
        self.assertEqual(len(out), LIMIT)
        # a word-list hit sitting after position 600 in the raw text but before it once shortened is still gone
        out, _ = scrub("a " * 290 + "Hendersons " + "b" * 400, words=["Hendersons"])
        self.assertNotIn("Hendersons", out)
        self.assertLessEqual(len(out), LIMIT)

    def test_a_cut_never_leaves_half_a_secret(self):
        # the cut happens after scrubbing, so no part of a redacted value can be left at the edge
        text = "z " * 295 + "sk-abcdef1234567890"
        out, _ = scrub(text)
        self.assertNotIn("sk-", out)

    def test_control_characters_and_whitespace(self):
        out, _ = scrub("one\x00 two\n\n  three\t")
        self.assertEqual(out, "one two three")

    def test_summary_line(self):
        self.assertEqual(summary({"path": 1, "private word": 2}), "Scrubbed: 1 path, 2 private words")
        self.assertEqual(summary({}), "Scrubbed: nothing found")
        self.assertEqual(summary({"address": 2, "key": 1}), "Scrubbed: 1 key, 2 addresses")

    def test_clean_words(self):
        self.assertEqual(clean_words(["  Acme  Corp ", "Acme  Corp", "", 5, None, "x" * 200]), ("Acme Corp", "x" * 80))
        self.assertEqual(clean_words("not a list"), ())


if __name__ == "__main__":
    unittest.main()
