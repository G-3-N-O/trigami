"""Build 37: the worker page has a switch for "allow the web browser", off by default and needing a confirmed save."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from trigami.mcpserver import settings as ws
from trigami.ui import worker_api
from trigami.ui.store import ApiError

STATIC = Path(worker_api.__file__).parent / "static"


class WorkerBrowseSwitchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = SimpleNamespace(home=Path(tmp.name), bind_host="127.0.0.1", projects=SimpleNamespace(all=lambda: []))

    def test_default_is_off(self):
        status, body = worker_api.get_worker(self.app, None)
        self.assertEqual(status, 200)
        self.assertIs(body["settings"]["allow_browse"], False)

    def test_turning_it_on_needs_confirmation_and_is_saved(self):
        with self.assertRaises(ApiError):
            worker_api.put_worker(self.app, None, {"allow_browse": True})
        self.assertFalse(ws.load(self.app.home).allow_browse)
        status, body = worker_api.put_worker(self.app, None, {"allow_browse": True, "confirmed": True})
        self.assertEqual(status, 200)
        self.assertTrue(ws.load(self.app.home).allow_browse)
        worker_api.put_worker(self.app, None, {"allow_browse": False})  # turning it off needs no confirmation
        self.assertFalse(ws.load(self.app.home).allow_browse)

    def test_a_non_boolean_is_refused(self):
        with self.assertRaises(ApiError):
            worker_api.put_worker(self.app, None, {"allow_browse": "yes", "confirmed": True})

    def test_the_page_has_the_switch(self):
        js = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("allow_browse: true, confirmed: true", js)
        self.assertIn("Let other AI tools use the web browser?", js)
        self.assertIn("Allow the web browser", js)


if __name__ == "__main__":
    unittest.main()
