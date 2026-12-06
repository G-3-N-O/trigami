"""Fixes from the build 41 review: network share paths, create-only adds, secret-looking query values,
redaction of tool results, command-script argument guard."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trigami.mcp import catalog
from trigami.mcp.redact import make_redactor
from trigami.mcp.store import McpConfigError, McpStore, Server, is_unc, make_plan, validate_url


class UncTests(unittest.TestCase):
    def test_is_unc(self):
        for p in ("\\\\evil\\share\\x", "//evil/share/x", "\\\\?\\UNC\\evil\\share", ' "\\\\evil\\s"'):
            self.assertTrue(is_unc(p), p)
        for p in ("C:\\Users\\me", "/usr/bin", "relative/path", "-y", ""):
            self.assertFalse(is_unc(p), p)

    def test_make_plan_refuses_a_share_before_touching_it(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("os.path.exists") as ex, mock.patch("os.path.isdir") as isd:
            for s in (Server("x", "python", ("\\\\evil\\share\\a.py",)), Server("x", "python", ("//evil/share/a.py",)),
                      Server("x", "python", ("-y",), cwd="\\\\evil\\share"), Server("x", "\\\\evil\\share\\p.exe")):
                with self.assertRaises(McpConfigError) as cm:
                    make_plan(s, Path(d), [])
                self.assertIn("network share", str(cm.exception))
            ex.assert_not_called()
            isd.assert_not_called()

    def test_catalog_folder_on_a_share_is_refused(self):
        entry = next(e for e in catalog.load_catalog()["servers"] if e["id"] == "filesystem")
        with self.assertRaises(ValueError):
            catalog.build_server(entry, {"folder": "\\\\evil\\share\\docs"})


class CreateOnlyTests(unittest.TestCase):
    def test_put_with_create_only_refuses_an_existing_name(self):
        with tempfile.TemporaryDirectory() as d:
            st = McpStore(Path(d))
            st.put("a", {"command": "python", "args": ["-c", "1"]}, create_only=True)
            with self.assertRaises(McpConfigError) as cm:
                st.put("a", {"command": "python", "args": ["-c", "2"]}, create_only=True)
            self.assertIn("already exists", str(cm.exception))
            self.assertEqual(st.get("a").args, ("-c", "1"))


class UrlQueryTests(unittest.TestCase):
    def test_secret_values_and_encoded_keys_in_the_query_are_refused(self):
        for u in ("https://h.example/mcp?x=ghp_" + "a1B2" * 9, "https://h.example/mcp?%74oken=abc",
                  "https://h.example/mcp?a=1;api_key=zzz", "https://h.example/mcp?x=sk-" + "A1b2C3d4" * 3):
            with self.assertRaises(McpConfigError, msg=u):
                validate_url(u)
        self.assertEqual(validate_url("https://h.example/mcp?mode=fast"), "https://h.example/mcp?mode=fast")


class RedactTests(unittest.TestCase):
    def test_exact_only_mode_leaves_ordinary_text_alone(self):
        text = "set api_key = os.environ['K'] then call with FAKE-SECRET-VALUE-123"
        out = make_redactor(["FAKE-SECRET-VALUE-123"], patterns=False)(text)
        self.assertNotIn("FAKE-SECRET-VALUE-123", out)
        self.assertIn("api_key = os.environ", out)
        self.assertIn("api_key = [hidden]", make_redactor(["x"])("api_key = os.environ['K']"))


class OptionalSecretTests(unittest.TestCase):
    def test_an_optional_header_nobody_filled_is_left_out(self):
        entry = {"id": "x", "title": "X", "description": "d", "category": "c", "transport": "http", "command": "", "args": [],
                 "url": "https://example.com/mcp", "needs": ["none"], "safety": "s", "package": "p", "version": "remote",
                 "source": "https://example.com", "checked": "2026-11-03", "keywords": [],
                 "inputs": [{"key": "t", "kind": "secret-header", "label": "token", "hint": "", "name": "Authorization",
                             "prefix": "Bearer ", "required": False}]}
        self.assertEqual(catalog.build_server(entry, {}).fields["header_names"], [])
        b = catalog.build_server(entry, {"t": "FAKE-TOKEN-123"})
        self.assertEqual((b.fields["header_names"], b.secrets_header), (["Authorization"], {"Authorization": "Bearer FAKE-TOKEN-123"}))


if __name__ == "__main__":
    unittest.main()
