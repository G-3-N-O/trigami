"""Source-level guards for the GUI: the token stays out of env vars and logs, and the page code
never uses innerHTML (except the help renderer)."""

import re
import unittest
from pathlib import Path

import trigami
from trigami.ui import launch

PKG = Path(trigami.__file__).resolve().parent
UI = PKG / "ui"
STATIC = UI / "static"


def code_lines(path: Path):
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.lstrip().startswith("#"):
            yield n, line


class TokenHygieneTests(unittest.TestCase):
    def test_ui_package_never_writes_the_environment_or_logs(self):
        bad = [r"os\.environ\s*\[[^\]]+\]\s*=", r"environ\.(update|setdefault|pop)\(", r"putenv\(", r"\bimport logging\b",
               r"\blogging\.", r"\blogger\b", r"sys\.stdout\.write", r"traceback\.print"]
        for path in UI.glob("*.py"):
            for n, line in code_lines(path):
                for pat in bad:
                    self.assertIsNone(re.search(pat, line), f"{path.name}:{n}: {line.strip()}")

    def test_print_is_only_used_by_the_launcher(self):
        for path in UI.glob("*.py"):
            if path.name == "launch.py":
                continue
            for n, line in code_lines(path):
                self.assertNotIn("print(", line, f"{path.name}:{n}")

    def test_the_token_is_printed_in_one_place_only(self):
        src = (UI / "launch.py").read_text(encoding="utf-8")
        printing = [ln for ln in src.splitlines() if "print(" in ln and ("inst.url" in ln or "token" in ln)]
        self.assertEqual(len(printing), 1, printing)
        self.assertIn("print_url", src)

    def test_token_only_appears_in_headers_cookie_meta_and_the_lock(self):
        for path in UI.glob("*.py"):
            if path.name in ("server.py", "lock.py", "launch.py", "state.py", "ui_harness.py"):
                continue
            for n, line in code_lines(path):
                self.assertNotRegex(line, r"\.token\b|srv\.token|app\.token", f"{path.name}:{n}: {line.strip()}")

    def test_no_pywebview_js_api_bridge(self):
        for path in UI.glob("*.py"):
            self.assertNotIn("js_api", "\n".join(l for _n, l in code_lines(path)).replace("no js_api", ""), path.name)


class StaticHygieneTests(unittest.TestCase):
    def test_inner_html_only_in_the_help_renderer(self):
        if not STATIC.is_dir():
            self.skipTest("no static folder yet")
        for path in STATIC.rglob("*"):
            if path.is_file() and path.suffix in (".js", ".html", ".css", ".svg") and path.name != "help.js":
                text = path.read_text(encoding="utf-8")
                for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
                    self.assertNotIn(bad, text, f"{path.name} uses {bad}")

    def test_no_inline_scripts_or_styles(self):
        index = STATIC / "index.html"
        if not index.is_file():
            self.skipTest("no index.html yet")
        text = index.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)[^>]*>", text, re.I))
        self.assertIsNone(re.search(r"<style\b", text, re.I))
        self.assertIsNone(re.search(r"\son\w+\s*=", text))


if __name__ == "__main__":
    unittest.main()
