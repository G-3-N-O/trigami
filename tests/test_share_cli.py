"""`trigami share` from a terminal, against the stub engine on loopback."""

from __future__ import annotations

import contextlib
import io
import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from trigami.cli import main
from trigami.share.cli import share_main

from .stub_server import StubServer


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ShareCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stub = StubServer().start()
        self.addCleanup(self.stub.stop)
        self.home = Path(self.tmp.name) / "home"
        reg = Path(self.tmp.name) / "models.toml"
        reg.write_text(f'[models.local]\nbase_url = "{self.stub.url}/v1"\nmodel = "m"\n', encoding="utf-8")
        self.reg = str(reg)
        patcher = mock.patch.dict(os.environ, {"TRIGAMI_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_share(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = share_main(["--models", self.reg, *args], sleep=lambda s: time.sleep(0.05),
                              stop_after=time.monotonic() + 0.3)
        return code, out.getvalue(), err.getvalue()

    def test_shows_code_note_and_firewall_line(self):
        port = free_port()
        code, out, err = self.run_share("--model", "local", "--bind", "127.0.0.1", "--port", str(port))
        self.assertEqual(code, 0, err)
        self.assertIn("Pairing code:", out)
        self.assertIn("It never runs the AI's tools.", out)
        self.assertIn("New-NetFirewallRule", out)
        self.assertIn("-Profile Private", out)
        self.assertIn(f"-LocalPort {port}", out)
        self.assertNotIn("0.0.0.0", out)

    def test_refuses_bind_all(self):
        code, _out, err = self.run_share("--model", "local", "--bind", "0.0.0.0")
        self.assertEqual(code, 2)
        self.assertIn("never does", err)

    def test_needs_a_model_and_an_address(self):
        code, _o, err = self.run_share()
        self.assertEqual(code, 2)
        self.assertIn("--model", err)
        code, _o, err = self.run_share("--model", "local")
        self.assertEqual(code, 2)
        self.assertIn("--bind", err)

    def test_main_dispatches_share(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main(["share", "--models", self.reg]), 2)
