"""Build 104 security fixes (review H1/H2/M1...): the Braveheart-protected config names for QuantLink and PC sync."""

from __future__ import annotations

from trigami.guard import HardDeny

from .test_build84_protect_lines import Base, write


class ProtectedNames(Base):
    def test_names_are_listed(self):
        for n in ("quantlink.json", "installer-choices.json", "installer-choices.applied.json"):
            self.assertIn(n, HardDeny.CONFIG_NAMES)
        self.assertIn("pcsync", HardDeny.CONFIG_TREE_NAMES)

    def test_a_run_cannot_write_them_under_braveheart(self):
        home = self.env.home
        for path in (home / "quantlink.json", home / "installer-choices.json", home / "pcsync" / "state.json"):
            v = self.check(*write(path))
            self.assertFalse(v.allowed, path)
            self.assertEqual(v.rule, "braveheart.config_file", path)
