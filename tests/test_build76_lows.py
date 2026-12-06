"""Build 76, item 141 (L8, L10, L12): the final-path check on an opened download, chunked downloads, more VPN adapter names."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import runfiles


class L8(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TRIGAMI_TEST_TMP") or None)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "proj"
        (self.root / "sub").mkdir(parents=True)
        (self.root / "sub" / "a.txt").write_bytes(b"inside")
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "a.txt").write_bytes(b"outside")

    def test_a_normal_file_is_read(self):
        self.assertEqual(runfiles.read(self.root / "sub" / "a.txt", root=self.root), b"inside")

    def test_the_final_path_of_a_handle_is_reported(self):
        p = self.root / "sub" / "a.txt"
        with open(p, "rb") as f:
            got = runfiles.final_path(f)
        if got is None:
            self.skipTest("this system cannot report the final path")
        self.assertTrue(runfiles._same(got, str(p)))

    def test_a_final_path_outside_the_root_is_refused(self):
        p = self.outside / "a.txt"
        with self.assertRaises(runfiles.RunFileError) as cm:
            runfiles.read(p, root=self.root)
        self.assertEqual(cm.exception.status, 404)

    def test_a_final_name_that_may_hold_secrets_is_refused(self):
        p = self.root / "sub" / "id_rsa"
        p.write_bytes(b"x")
        with self.assertRaises(runfiles.RunFileError):
            runfiles.read(p, root=self.root)

    def test_the_guard_is_asked_about_the_final_path(self):
        guard = SimpleNamespace(check=lambda path: "protected")
        with self.assertRaises(runfiles.RunFileError):
            runfiles.read(self.root / "sub" / "a.txt", root=self.root, guard=guard)

    @unittest.skipUnless(os.name == "nt", "a junction swap needs Windows")
    def test_a_folder_swapped_for_a_junction_after_the_check_is_refused(self):
        real_open = open
        swapped = []

        def swap_then_open(*a, **k):
            if not swapped:
                swapped.append(1)
                os.rename(self.root / "sub", self.root / "sub_old")
                r = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.root / "sub"), str(self.outside)], capture_output=True)
                if r.returncode != 0:
                    raise unittest.SkipTest("a junction could not be created")
            return real_open(*a, **k)

        try:
            with mock.patch("trigami.runfiles.open", swap_then_open, create=True):
                with self.assertRaises(runfiles.RunFileError) as cm:
                    runfiles.read(self.root / "sub" / "a.txt", root=self.root)
            self.assertEqual(cm.exception.status, 404)
        finally:
            subprocess.run(["cmd", "/c", "rmdir", str(self.root / "sub")], capture_output=True)  # removes the junction only (no /s)


class L10(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TRIGAMI_TEST_TMP") or None)
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name).resolve() / "proj"
        self.ws.mkdir()

    def test_read_asks_the_file_for_chunks_not_the_whole_thing(self):
        p = self.ws / "big.bin"
        p.write_bytes(b"x" * (runfiles.CHUNK * 3 + 5))
        sizes = []
        real_open = open

        class Spy:
            def __init__(self, f): self.f = f
            def __enter__(self): return self
            def __exit__(self, *a): return self.f.__exit__(*a)
            def fileno(self): return self.f.fileno()
            def read(self, n):
                sizes.append(n)
                return self.f.read(n)
        with mock.patch("trigami.runfiles.open", lambda *a, **k: Spy(real_open(*a, **k)), create=True):
            data = runfiles.read(p, root=self.ws)
        self.assertEqual(len(data), runfiles.CHUNK * 3 + 5)
        self.assertTrue(sizes and max(sizes) <= runfiles.CHUNK)

    def test_open_download_gives_head_then_the_rest_in_chunks(self):
        p = self.ws / "big.bin"
        payload = bytes(range(256)) * 1000
        p.write_bytes(payload)
        dl = runfiles.open_download(p, root=self.ws)
        self.assertEqual(dl.size, len(payload))
        pieces = list(dl.rest())
        self.assertTrue(all(len(x) <= runfiles.CHUNK for x in pieces))
        self.assertEqual(dl.head + b"".join(pieces), payload)
        self.assertTrue(dl.f.closed)

    def test_open_download_keeps_the_size_cap(self):
        p = self.ws / "big.bin"
        p.write_bytes(b"x" * 2000)
        with self.assertRaises(runfiles.RunFileError) as cm:
            runfiles.open_download(p, cap=1000)
        self.assertEqual(cm.exception.status, 413)

    def test_a_big_download_route_streams_with_the_full_length(self):
        from trigami.ui import api, projectfiles_api, runfiles_api
        home = self.ws.parent / "home"
        home.mkdir()
        app = SimpleNamespace(workspace=self.ws, home=home, registry_path=lambda: None)
        projectfiles_api._GUARDS.clear()
        payload = b"y" * (runfiles.STREAM_MIN + 123)
        (self.ws / "big.bin").write_bytes(payload)
        r = runfiles_api.get_download(app, api.Request("GET", "/api/files/download", {"path": "big.bin"}))
        self.assertEqual(r.length, len(payload))
        self.assertIsNotNone(r.stream)
        self.assertEqual(r.data + b"".join(r.stream), payload)
        self.assertIn("attachment", r.extra["Content-Disposition"])
        (self.ws / "small.bin").write_bytes(b"abc")
        r = runfiles_api.get_download(app, api.Request("GET", "/api/files/download", {"path": "small.bin"}))
        self.assertIsNone(r.stream)
        self.assertEqual(r.data, b"abc")

    def test_the_server_sends_a_stream_with_the_right_headers(self):
        import io
        from trigami.ui import api
        from trigami.ui.server import Handler
        sent = []
        h = Handler.__new__(Handler)
        h.wfile = io.BytesIO()
        h.send_response = lambda code: sent.append(("status", code))
        h.send_header = lambda k, v: sent.append((k, v))
        h.end_headers = lambda: sent.append("end")
        raw = api.Raw(200, b"ab", "application/octet-stream", {"X-Test": "1"}, iter([b"cd", b"ef"]), 6)
        h._send_stream(raw)
        self.assertIn(("Content-Length", "6"), sent)
        self.assertIn(("X-Test", "1"), sent)
        self.assertEqual(h.wfile.getvalue(), b"abcdef")
        self.assertIn(("Connection", "close"), sent)

    def test_a_stream_that_fails_at_once_still_closes_the_file(self):
        import io
        from trigami.ui import api, projectfiles_api, runfiles_api
        from trigami.ui.server import Handler
        home = self.ws.parent / "home2"
        home.mkdir()
        app = SimpleNamespace(workspace=self.ws, home=home, registry_path=lambda: None)
        projectfiles_api._GUARDS.clear()
        (self.ws / "big2.bin").write_bytes(b"z" * (runfiles.STREAM_MIN + 5))
        opened = []
        real = runfiles.open_download

        def spy(*a, **k):
            dl = real(*a, **k)
            opened.append(dl)
            return dl

        from unittest import mock
        with mock.patch.object(runfiles, "open_download", spy):
            r = runfiles_api.get_download(app, api.Request("GET", "/api/files/download", {"path": "big2.bin"}))
        self.assertIsNotNone(r.close)
        self.assertFalse(opened[0].f.closed)
        h = Handler.__new__(Handler)

        class Broken(io.BytesIO):
            def write(self, _data):
                raise BrokenPipeError()

        h.wfile = Broken()
        h.send_response = lambda code: None
        h.send_header = lambda k, v: None
        h.end_headers = lambda: None
        h._send_stream(r)  # the write fails before the generator ever starts
        self.assertTrue(opened[0].f.closed)

    def test_the_file_is_closed_when_the_code_after_the_open_fails(self):
        from unittest import mock
        from trigami.ui import api, projectfiles_api, runfiles_api
        home = self.ws.parent / "home3"
        home.mkdir()
        app = SimpleNamespace(workspace=self.ws, home=home, registry_path=lambda: None)
        projectfiles_api._GUARDS.clear()
        (self.ws / "big3.bin").write_bytes(b"q" * (runfiles.STREAM_MIN + 5))
        opened = []
        real = runfiles.open_download

        def spy(*a, **k):
            dl = real(*a, **k)
            opened.append(dl)
            return dl

        with mock.patch.object(runfiles, "open_download", spy), mock.patch.object(runfiles_api, "_audit", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                runfiles_api.get_download(app, api.Request("GET", "/api/files/download", {"path": "big3.bin"}))
        self.assertTrue(opened[0].f.closed)


class L12(unittest.TestCase):
    def test_vpn_adapter_names_are_recognized_case_insensitively(self):
        from trigami.ui.console_link import _is_vpn_adapter
        for desc in ("Cisco AnyConnect Secure Mobility Client Virtual Miniport Adapter for Windows x64", "PANGP Virtual Ethernet Adapter Secure",
                     "Fortinet Virtual Ethernet Adapter (NDIS 6.30)", "FortiClient SSLVPN Adapter", "Juniper Network Connect Virtual Adapter",
                     "Pulse Secure Virtual Adapter", "Ivanti Secure Access Client Virtual Adapter", "WireGuard Tunnel", "TAP-Windows Adapter V9",
                     "OpenVPN Data Channel Offload", "GLOBALPROTECT TUNNEL", "Tailscale Tunnel"):
            self.assertTrue(_is_vpn_adapter(desc), desc)
            self.assertTrue(_is_vpn_adapter(desc.upper()), desc)

    def test_ordinary_adapters_are_not_vpns(self):
        from trigami.ui.console_link import _is_vpn_adapter
        for desc in ("Intel(R) Ethernet Connection I219-V", "Hyper-V Virtual Ethernet Adapter", "Realtek PCIe GbE Family Controller",
                     "Intel(R) Wi-Fi 6E AX211 160MHz"):
            self.assertFalse(_is_vpn_adapter(desc, "vEthernet (Default Switch)"), desc)

    def test_the_home_network_check_refuses_a_vendor_vpn_adapter(self):
        import ipaddress
        from trigami.ui import console_link
        for desc in ("Cisco AnyConnect Secure Mobility Client Virtual Miniport Adapter", "Intel Ethernet"):
            iface = ipaddress.ip_interface("192.168.1.5/24")
            with mock.patch.object(console_link, "_network_facts", lambda: ([(desc, "Ethernet", iface)], [])):
                got = console_link.peer_on_home_network("192.168.1.9", "192.168.1.5", "192.168.1.5:8765", {}, bind_host="192.168.1.5",
                                                        allowed_hosts=["192.168.1.5:8765"])
            self.assertEqual(got, desc == "Intel Ethernet", desc)


if __name__ == "__main__":
    unittest.main()
