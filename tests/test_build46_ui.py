"""Build 46 front end: runs the node suite for the pure helpers and checks the page wiring (pictures, model picker,
vision panel, camera bar) at source level. No browser needed."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
HELP = ROOT / "trigami" / "ui" / "help"
APP = (STATIC / "app.js").read_text(encoding="utf-8")
EYES = (STATIC / "eyes.js").read_text(encoding="utf-8")
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")


class NodeSuite(unittest.TestCase):
    def test_build46_suite_passes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "build46.test.js")], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-1500:])


class Wiring(unittest.TestCase):
    def test_composer_has_the_new_controls(self):
        for needle in ('id="pic-tray"', 'id="btn-attach"', 'id="pic-file"', 'accept="image/png,image/jpeg,image/gif,image/webp"',
                       'id="model-pin"', 'id="pin-menu"', 'id="camera-bar"', 'id="camera-bar-stop"'):
            self.assertIn(needle, INDEX)
        self.assertIn('id="model-select"', INDEX)

    def test_ids_are_unique(self):
        import re
        ids = re.findall(r'\bid="([^"]+)"', INDEX)
        self.assertEqual(len(ids), len(set(ids)))

    def test_send_uses_the_new_endpoints_and_handles_needs_vision(self):
        for needle in ('"/api/attachments"', '"/api/models/state"', '"/api/models/pin"', '"/api/models/vision"', '"/api/models/check"',
                       "r.needs_vision", "picRunBody(task, pics, S.nextModel)", '"camera"', "applyCamera", "/api/camera"):
            self.assertIn(needle, APP)
        for needle in ('"/api/camera/start"', '"/api/camera/stop"', '"/api/camera/frame"', '"/api/camera/save"', "getUserMedia", "getTracks().forEach"):
            self.assertIn(needle, EYES)

    def test_the_camera_never_persists(self):
        self.assertNotIn("localStorage", EYES)
        self.assertNotIn("lsSet(\"camera", APP)
        self.assertNotIn("sessionStorage", EYES)
        # it only starts from a button press: the one call to camStart is the button's click handler
        self.assertNotIn("camStart();", EYES)
        self.assertIn("on: { click: camStart }", EYES)

    def test_gpu_needs_the_warning(self):
        self.assertIn("slows your main model by about 40 percent", APP)
        self.assertIn("gpu_ok: dev === \"gpu\"", APP)

    def test_no_html_sinks_in_the_new_code(self):
        for body in (APP, EYES):
            for bad in ("innerHTML", "insertAdjacentHTML", "outerHTML", "srcdoc"):
                self.assertNotIn(bad, body)
            self.assertNotIn('setAttribute("style"', body)

    def test_help_page_listed_and_plain(self):
        index = json.loads((HELP / "index.json").read_text(encoding="utf-8"))
        self.assertIn("pictures", [p["slug"] for p in index])
        body = (HELP / "pictures.md").read_text(encoding="utf-8")
        self.assertTrue(body.startswith("# "))
        self.assertNotIn("<", body)
        for s in ("Ctrl+V", "paperclip", "Pin to this chat", "40 percent", "Check now", "Save this picture"):
            self.assertIn(s, body)
        self.assertIn("Turn camera on", (HELP / "eyes.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()


class NoBlobImagesTests(unittest.TestCase):
    """The page's Content-Security-Policy allows images from 'self' and data: only, so a blob: URL for a picture (a
    thumbnail, or loading a file to shrink it) silently fails. Found in a real browser test on 2026-11-06."""

    def test_pictures_never_use_blob_urls(self):
        from pathlib import Path
        from trigami.ui.server import CSP
        self.assertNotIn("blob:", CSP)
        js = Path(__file__).resolve().parent.parent.joinpath("trigami", "ui", "static", "app.js").read_text(encoding="utf-8")
        start = js.index("function loadImage")
        end = js.index("function initPictures")
        self.assertNotIn("createObjectURL", js[start:end])
