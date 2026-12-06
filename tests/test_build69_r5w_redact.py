"""Build 69, R5-W: URL passwords with an empty user name (redis://:PW@db) are scrubbed."""

from __future__ import annotations

import unittest

from trigami import redact

R = "[redacted]"


class EmptyUserUrl(unittest.TestCase):
    def test_four_forms(self):
        for text in ("redis-cli -u redis://:hunter2pw@db", "REDIS_URL=redis://:hunter2pw@db",
                     "mongodb+srv://:hunter2pw@host", "DATABASE_URL=postgres://:hunter2pw@db"):
            out = redact.scrub(text)
            self.assertNotIn("hunter2pw", out, text)
            self.assertIn(R, out)

    def test_not_redacted_twice(self):
        once = redact.scrub("https://:pw@example.com/x")
        self.assertEqual(once.count(R), 1)
        self.assertNotIn("pw@", once)
        self.assertEqual(redact.scrub(once), once)

    def test_normal_url_unchanged(self):
        self.assertEqual(redact.scrub("see https://example.com:8080/path"), "see https://example.com:8080/path")


if __name__ == "__main__":
    unittest.main()
