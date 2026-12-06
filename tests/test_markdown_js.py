"""Runs the node tests for the GUI's Markdown renderer (tests/js/markdown.test.js).

The renderer builds DOM nodes from untrusted model text, so its tests feed it hostile input and
check the result (known elements only, http and https links only, linear time). Skipped when node
is not on PATH, like the other front-end checks."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS_TEST = ROOT / "tests" / "js" / "markdown.test.js"


class MarkdownRendererTests(unittest.TestCase):
    def test_node_suite_passes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(JS_TEST)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-4000:])
        self.assertRegex(r.stdout, r"fail 0")

    def test_renderer_file_has_no_html_sinks(self):
        src = (ROOT / "trigami" / "ui" / "static" / "markdown.js").read_text(encoding="utf-8")
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "DOMParser", "createContextualFragment", "srcdoc"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
