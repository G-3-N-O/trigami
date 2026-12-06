import contextlib
import io
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from trigami import __version__, brand, cli
from trigami.config import Settings, config_home, with_braveheart
from trigami.guard import HardDeny


class BrandTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(brand.PRODUCT_NAME, "Trigami")
        self.assertEqual(brand.RIG_TERM, "rig")
        self.assertTrue(brand.DATA_DIR_NAME.startswith("."))
        self.assertEqual(brand.version_line("1.2.3"), f"Trigami 1.2.3 (build {brand.BUILD})")
        self.assertEqual(brand.about_lines("1.2.3")[0], "Trigami 1.2.3")
        self.assertEqual(brand.about_lines("1.2.3", "45")[0], "Trigami 1.2.3 (build 45)")

    def test_data_dir_lookup_uses_the_constants(self):
        with mock.patch.dict(os.environ, {brand.HOME_ENV_VAR: ""}):
            os.environ.pop(brand.HOME_ENV_VAR)
            self.assertEqual(config_home(), Path.home() / brand.DATA_DIR_NAME)
        with mock.patch.dict(os.environ, {brand.HOME_ENV_VAR: "somewhere"}):
            self.assertEqual(config_home(), Path("somewhere"))

    def test_protected_needles_follow_the_constants(self):
        self.assertEqual(HardDeny.EXTRA_NEEDLES, brand.PROTECTED_NEEDLES)
        self.assertIn(brand.DATA_DIR_NAME.lower(), HardDeny.EXTRA_NEEDLES)

    def test_cli_version_about_and_banner(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["--version"]), 0)
        self.assertEqual(buf.getvalue().strip(), brand.version_line(__version__))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["--about"]), 0)
        self.assertIn(brand.PRODUCT_TAGLINE, buf.getvalue())
        out = io.StringIO()
        cli.print_banner(with_braveheart(Settings()), out)
        self.assertIn(brand.banner_title(__version__), out.getvalue())

    def test_the_name_is_not_scattered_through_user_facing_strings(self):
        """A rename should be small: the CLI and config read the name from brand."""
        pkg = Path(cli.__file__).parent
        for name in ("cli.py", "config.py"):
            text = (pkg / name).read_text(encoding="utf-8")
            code = [ln for ln in text.splitlines() if not ln.lstrip().startswith(("#", '"""'))]
            self.assertFalse(any(re.search(r'prog="trigami"|Path.home\(\) / "\.trigami"', ln) for ln in code), name)


if __name__ == "__main__":
    unittest.main()
