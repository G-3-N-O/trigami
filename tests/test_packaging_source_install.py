"""2.0.0 (B5): a source install finds every package by itself and never picks up the private Pro package.
The full proof (build, clean venv, `trigami --version`, the GUI server) is tools/check_wheel.py, run in CI."""
from __future__ import annotations

import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class SourceInstallTests(unittest.TestCase):
    def setUp(self):
        self.data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.st = self.data["tool"]["setuptools"]

    def test_discovery_is_automatic_and_narrow(self):
        find = self.st["packages"]["find"]
        self.assertEqual(find["include"], ["trigami", "trigami.*"])   # never "trigami*": that would match trigami_pro
        self.assertFalse(find["namespaces"])
        self.assertIsInstance(self.st["packages"], dict)   # a hand-written list is what left trigami.clip out

    def test_every_package_folder_is_discoverable(self):
        # With namespaces = false, setuptools finds a folder only when it and every parent up to trigami/ has __init__.py.
        # A package below a folder without one would silently drop out of a source install.
        pkg = ROOT / "trigami"
        found = set()
        for init in pkg.rglob("__init__.py"):
            d = init.parent
            chain = [d, *[p for p in d.parents if p.is_relative_to(pkg)]]
            self.assertTrue(all((p / "__init__.py").is_file() for p in chain), f"{d} sits below a folder with no __init__.py")
            found.add(".".join(d.relative_to(ROOT).parts))
        self.assertIn("trigami.clip", found)
        self.assertIn("trigami.desktop", found)
        self.assertFalse(any(n.startswith("trigami_pro") for n in found))

    def test_pytest_collects_only_tests(self):
        self.assertEqual(self.data["tool"]["pytest"]["ini_options"]["testpaths"], ["tests"])

    def test_the_wheel_check_and_ci_exist(self):
        check = (ROOT / "tools" / "check_wheel.py").read_text(encoding="utf-8")
        self.assertIn("trigami_pro", check)
        self.assertIn('"--version"', check)
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("windows-", ci)
        self.assertIn("python -m pytest tests -n auto", ci)
        self.assertIn("python tools/check_wheel.py", ci)


EXPORT = ROOT / "docs" / "release" / "make_public_export.py"


@unittest.skipUnless(EXPORT.exists(), "the export script is not part of the public tree")
class ExportContractTests(unittest.TestCase):
    """2.0.0 (B9): the public export keeps site/ (GitHub Pages for G-3-N-O/trigami) and scans it, drops private/, and points
    links to the excluded ARCHITECTURE.md at DESIGN.md."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("make_public_export_c", EXPORT)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_site_is_kept_and_scanned(self):
        for rel in ("site/index.html", "site/CNAME", "site/assets/app.css"):
            self.assertFalse(self.mod.excluded(rel, False), rel)
            self.assertTrue(self.mod.is_text(rel), rel)

    def test_private_and_secrets_are_dropped(self):
        for rel in ("private/trigami_pro/__init__.py", "supabase/functions/x/index.ts", ".env", "docs/plans/x.md",
                    "docs/builds/x.md", "docs/research/x.md", "docs/designs/x.md", "docs/measurements/x.md", "ARCHITECTURE.md"):
            self.assertTrue(self.mod.excluded(rel, False), rel)
        self.assertTrue((ROOT / "DESIGN.md").is_file())

    def test_architecture_links_point_at_design(self):
        text = "See [ARCHITECTURE.md](ARCHITECTURE.md#13-gate) and [design](../ARCHITECTURE.md); `ARCHITECTURE.md` 1.21."
        out = self.mod.point_at_design(text)
        self.assertEqual(out, "See [DESIGN.md](DESIGN.md) and [design](../DESIGN.md); `DESIGN.md` 1.21.")

    def test_wider_scan_catches_repo_paths_lab_paths_and_topics(self):
        pats = self.mod.LEFTOVER_PATTERNS
        import re
        # The sample strings are built from pieces so this file does not trip the scan it tests.
        drive = "C:" + chr(92) + "Clau" + "de Projects" + chr(92) + "x"
        self.assertRegex(drive, pats["repo or tool path"])
        self.assertRegex(drive.replace(chr(92), chr(92) * 2), pats["repo or tool path"])
        self.assertRegex("E:/" + "scratch/thing", pats["lab path"])
        self.assertNotRegex("C:" + chr(92) + "models" + chr(92) + "your-model.gguf", pats["lab path"])
        self.assertRegex("https://ntfy" + ".sh/abcdef123456", pats["ntfy topic"])
        self.assertIsNone(re.search(pats["ntfy topic"], "https://ntfy.sh/<topic>"))
        self.assertIn('default="Trigami 2.0.0"', EXPORT.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
