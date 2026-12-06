"""Build 69, S2: the scrubber is linear on hostile input, and more command-line password forms are scrubbed."""

from __future__ import annotations

import time
import unittest

from trigami import audit, redact

R = "[redacted]"

ADVERSARIAL = {
    "PASS*10000": "PASS" * 10000,
    "password=a*100000": "password=" + "a" * 100000,
    "-p*50000": "-p" * 50000,
    "token *20000": "token " * 20000,
    "a=*50000": "a=" * 50000,
    "mixed 200KB": ("mysql -x curl -u wget net use sshpass zip sqlcmd smbclient https://a:b token PASS=1 -p -P -U " * 2200)[:200000],
    "mysql *33000": "mysql " * 33000,
    "curl *40000": "curl " * 40000,
    "scheme": "a-" * 50000 + "://",
    "PWD": "PWD" * 60000,
}


def _cpu_best(fn, tries=3):
    """CPU seconds of the best of a few tries. Wall-clock time swells when other test processes share the cores; catastrophic regex
    backtracking burns CPU for seconds or minutes, so the guard stays meaningful."""
    best = float("inf")
    for _ in range(tries):
        t = time.process_time()
        fn()
        best = min(best, time.process_time() - t)
        if best < 0.5:
            break
    return best


class Timing(unittest.TestCase):
    def test_adversarial_inputs_are_fast(self):
        for name, text in ADVERSARIAL.items():
            # Build 92: 2 s, not 0.5 s. Under -n 6 a loaded core made the best of 3 tries cross 0.5 s about 1 run in 3; a super-linear
            # regex blowup takes many seconds to minutes, so 2 s still catches it.
            took = _cpu_best(lambda: redact.scrub(text))
            self.assertLess(took, 2.0, f"{name} took {took:.2f}s")

    def test_audit_redact_is_fast(self):
        for name, text in ADVERSARIAL.items():
            took = _cpu_best(lambda: audit.redact(text))
            self.assertLess(took, 0.5, f"audit.redact {name} took {took:.2f}s")

    def test_summarize_args_cuts_before_scrubbing(self):
        out = {}
        took = _cpu_best(lambda: out.update(audit.summarize_args("run_shell", {"command": "PASS" * 100000})))
        self.assertLess(took, 0.5)
        self.assertIn("more]", out["command"])


class Regression(unittest.TestCase):
    def test_existing_forms_still_redacted(self):
        cases = {
            "API_KEY=abc123xyz": "API_KEY=" + R,
            "my-token: hunter2": "my-token: " + R,
            "curl -u bob:pass https://x.test": "curl -u bob:" + R + " https://x.test",
            "MYSQL_PWD=secret mysql": "MYSQL_PWD=" + R + " mysql",
            "mysql -pS3cret db": "mysql -p" + R + " db",
            "sshpass -p hunter ssh h": "sshpass -p " + R + " ssh h",
            "redis-cli -a hunter ping": "redis-cli -a " + R + " ping",
            "tool --password hunter2 run": "tool --password " + R + " run",
            "net use \\\\h\\s PASS1 /user:bob": "net use \\\\h\\s " + R + " /user:bob",
            "https://bob:pw@host/x": "https://" + R + "@host/x",
        }
        for src, want in cases.items():
            self.assertEqual(redact.scrub(src), want, src)

    def test_secret_env_after_other_assignment(self):
        self.assertEqual(redact.scrub("x=foo;PASS=bar"), "x=foo;PASS=" + R)

    def test_plain_text_unchanged(self):
        for s in ("hello world", "ls -la /tmp", "git commit -m fix"):
            self.assertEqual(redact.scrub(s), s)


class NewForms(unittest.TestCase):
    def check(self, src, secret):
        out = redact.scrub(src)
        self.assertNotIn(secret, out, src)
        self.assertIn(R, out, src)
        return out

    def test_curl_user(self):
        self.check("curl -ubob:pass1234 https://x.test", "pass1234")
        self.check("curl -u bob:pass1234 https://x.test", "pass1234")
        self.check("curl --user bob:pass1234 https://x.test", "pass1234")
        self.assertIn("bob:", redact.scrub("curl -ubob:pass1234 https://x.test"))

    def test_mysql_quoted(self):
        self.check('mysql "-pS3cretX" db', "S3cretX")
        self.check("mysql '-pS3cretX' db", "S3cretX")
        self.check('mysql -p"S3cret X" db', "S3cret")
        self.check("mysqldump -uroot -pS3cretX db", "S3cretX")

    def test_net_use(self):
        self.check("net use \\\\host\\share PASSWD1 /user:bob", "PASSWD1")
        self.check("net use \\\\host\\share /user:bob PASSWD1", "PASSWD1")
        out = redact.scrub("net use \\\\host\\share /user:bob PASSWD1 /persistent:yes")
        self.assertIn("/persistent:yes", out)

    def test_sqlcmd_zip_7z(self):
        self.check("sqlcmd -S srv -U sa -P secret99 -Q x", "secret99")
        self.check("zip -P secret99 a.zip f", "secret99")
        self.check("zip -r -P secret99 a.zip f", "secret99")
        self.check("7z a x.7z f -psecret99", "secret99")
        self.check("7z x x.7z -psecret99 -oout", "secret99")

    def test_openssl(self):
        self.check("openssl enc -aes256 -pass pass:secret99 -in a", "secret99")
        self.check("openssl rsa -passin pass:secret99 -in k", "secret99")
        self.check("openssl pkcs12 -passout pass:secret99 -export", "secret99")
        self.assertIn("-passin file:/tmp/p", redact.scrub("openssl rsa -passin file:/tmp/p"))

    def test_smbclient(self):
        out = self.check("smbclient //h/share -U bob%secret99", "secret99")
        self.assertIn("bob%", out)

    def test_ports_and_mkdir_untouched(self):
        for s in ("docker run -p 8080:80 nginx", "ls -p", "mkdir -p a/b", "docker -p 8080:80", "mysql -P 3306 -h x"):
            self.assertEqual(redact.scrub(s), s)


if __name__ == "__main__":
    unittest.main()
