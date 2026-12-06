"""Build 82: one-time codes kept for scrubbing (vault._keep_code). Found by the build 82 extension worker: the same code filled
several times inside one 30 s window piled up duplicates, and the trim unregistered the code that was about to be typed."""

import unittest

from trigami import redact, vault


class KeepCodeTests(unittest.TestCase):
    def setUp(self):
        self._saved = list(vault._recent_codes)
        vault._recent_codes.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        for c in list(vault._recent_codes):
            redact.unregister(c)
        vault._recent_codes[:] = self._saved

    def test_the_same_code_filled_many_times_stays_registered(self):
        codes = ["918273", "564738", "102938"]  # previous, current, next window
        for _ in range(8):
            for c in codes:
                self.assertTrue(redact.register(c, pinned=True))
                vault._keep_code(c)
            self.assertTrue(redact.is_registered("564738"))
        self.assertEqual(vault._recent_codes, codes)

    def test_old_codes_fall_out_and_are_unregistered(self):
        made = [f"{700000 + i:06d}" for i in range(vault.CODE_KEEP + 3)]
        for c in made:
            redact.register(c, pinned=True)
            vault._keep_code(c)
        self.assertEqual(vault._recent_codes, made[-vault.CODE_KEEP:])
        for c in made[:3]:
            self.assertFalse(redact.is_registered(c))
        for c in made[-vault.CODE_KEEP:]:
            self.assertTrue(redact.is_registered(c))


if __name__ == "__main__":
    unittest.main()
