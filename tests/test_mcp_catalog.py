"""The curated server catalog (build 41): the packaged file is valid and pinned, answers become safe server settings."""

from ._secret_env_entry import secret_env_entry
import copy
import os
import tempfile
import unittest
from pathlib import Path

from trigami.mcp import catalog
from trigami.mcp.catalog import MissingSecret, build_server, load_catalog, public_entry, search, validate_catalog
from trigami.mcp.store import McpStore, NAME_RE

FAKE = "FAKE-SECRET-VALUE-123"


class PackagedCatalog(unittest.TestCase):
    def setUp(self):
        self.data = load_catalog()
        self.entries = self.data["servers"]

    def test_valid(self):
        self.assertEqual(validate_catalog(self.data), [])
        self.assertEqual(self.data["version"], 1)
        self.assertGreaterEqual(len(self.entries), 8)

    def test_ids_are_server_names_and_unique(self):
        ids = [e["id"] for e in self.entries]
        self.assertEqual(len(ids), len(set(ids)))
        for i in ids:
            self.assertRegex(i, NAME_RE.pattern)

    def test_every_stdio_entry_is_pinned_and_never_docker(self):
        for e in self.entries:
            self.assertNotIn("docker", e["command"].lower(), e["id"])
            self.assertNotIn("docker", " ".join(e["args"]).lower(), e["id"])
            if e["transport"] == "stdio":
                self.assertIn(e["command"], ("npx", "uvx"))
                joined = " ".join(e["args"])
                self.assertNotIn("@latest", joined)
                self.assertTrue(any(a.endswith(e["version"]) and e["package"] in a for a in e["args"]), e["id"])

    def test_http_entries_use_https(self):
        remote = [e for e in self.entries if e["transport"] == "http"]
        self.assertTrue(remote)
        for e in remote:
            self.assertTrue(e["url"].startswith("https://"))

    def test_github_sends_token_as_header_secret(self):
        gh = next(e for e in self.entries if e["id"] == "github")
        self.assertEqual(gh["transport"], "http")
        self.assertEqual(gh["inputs"][0]["kind"], "secret-header")
        self.assertEqual(gh["inputs"][0]["prefix"], "Bearer ")

    def test_postgres_connection_is_an_environment_secret_not_an_argument(self):
        pg = secret_env_entry()
        self.assertEqual([i["kind"] for i in pg["inputs"]], ["secret-env"])
        self.assertEqual(pg["inputs"][0]["name"], "DATABASE_URI")
        self.assertFalse(any("://" in a for a in pg["args"]))

    def test_safety_notes_are_concrete(self):
        for e in self.entries:
            self.assertGreater(len(e["safety"]), 40, e["id"])
        fetch = next(e for e in self.entries if e["id"] == "fetch")
        self.assertIn("fetch_url", fetch["safety"])
        play = next(e for e in self.entries if e["id"] == "playwright")
        self.assertIn("browser", play["safety"].lower())
        self.assertIn("profile", play["safety"].lower())

    def test_search(self):
        self.assertEqual(len(search(self.entries, "")), len(self.entries))
        self.assertEqual(len(search(self.entries, "   ")), len(self.entries))
        self.assertEqual([e["id"] for e in search([*self.entries, secret_env_entry()], "POSTGRES")], ["dbtest"])
        self.assertIn("github", [e["id"] for e in search(self.entries, "pull request")])
        self.assertIn("git", [e["id"] for e in search(self.entries, "commit")])
        self.assertIn("filesystem", [e["id"] for e in search(self.entries, "folder")])
        self.assertEqual(search(self.entries, "zzzz-nothing"), [])

    def test_public_entry_has_no_defaults_or_values(self):
        for e in self.entries:
            p = public_entry(e)
            for i in p["inputs"]:
                self.assertNotIn("default", i)
            self.assertIn("needs", p)
            self.assertIn("safety", p)
        withdefault = copy.deepcopy(self.entries[0])
        withdefault["inputs"] = [{**i, "default": "x"} for i in withdefault["inputs"]] or []
        for i in public_entry(withdefault)["inputs"]:
            self.assertNotIn("default", i)


class BuildServer(unittest.TestCase):
    def setUp(self):
        self.entries = {e["id"]: e for e in load_catalog()["servers"]}
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = str(Path(self._tmp.name) / "share")
        os.mkdir(self.folder)
        self.file = str(Path(self._tmp.name) / "data.db")
        Path(self.file).write_bytes(b"")

    def answers_for(self, e):
        out = {}
        for i in e["inputs"]:
            out[i["key"]] = {"folder": self.folder, "file": self.file}.get(i["kind"], FAKE)
        return out

    def test_every_entry_builds_with_fake_answers_and_stores(self):
        with tempfile.TemporaryDirectory() as home:
            store = McpStore(Path(home))
            for e in self.entries.values():
                b = build_server(e, self.answers_for(e))
                self.assertEqual(b.name, e["id"])
                self.assertEqual(b.fields["cwd"], "")
                self.assertFalse(any("{" in a for a in b.fields["args"]))
                server = store.put(b.name, b.fields)  # the real settings validator accepts it
                self.assertEqual(server.transport, e["transport"])
                self.assertNotIn(FAKE, repr(b))
                self.assertNotIn(FAKE, str(b.fields))

    def test_folder_is_filled_in(self):
        b = build_server(self.entries["filesystem"], {"folder": self.folder})
        self.assertIn(os.path.normpath(self.folder), b.fields["args"])

    def test_secrets_go_only_to_secret_dicts(self):
        b = build_server(self.entries["github"], {"token": FAKE})
        self.assertEqual(b.secrets_header, {"Authorization": "Bearer " + FAKE})
        self.assertEqual(b.fields["header_names"], ["Authorization"])
        self.assertEqual(b.fields["url"], "https://api.githubcopilot.com/mcp/")
        self.assertNotIn(FAKE, str(b.fields))
        p = build_server(secret_env_entry(), {"connection": FAKE})
        self.assertEqual(p.secrets_env, {"DATABASE_URI": FAKE})
        self.assertEqual(p.fields["env_names"], ["DATABASE_URI"])
        self.assertNotIn(FAKE, str(p.fields))

    def test_missing_secret(self):
        with self.assertRaises(MissingSecret) as cm:
            build_server(self.entries["github"], {})
        self.assertIsInstance(cm.exception, ValueError)
        self.assertIn("personal access token", str(cm.exception))
        b = build_server(self.entries["github"], {}, allow_missing_secrets=True)
        self.assertEqual(b.secrets_header, {})
        self.assertEqual(b.fields["header_names"], ["Authorization"])

    def test_missing_folder_is_a_plain_error(self):
        with self.assertRaises(ValueError) as cm:
            build_server(self.entries["filesystem"], {})
        self.assertNotIsInstance(cm.exception, MissingSecret)

    def test_dangerous_folders_are_refused(self):
        e = self.entries["filesystem"]
        bad = [os.path.abspath(os.sep), "C:\\", "C:/", os.path.expanduser("~"), "C:\\Windows", "C:\\Program Files",
               "relative\\folder", str(Path(self._tmp.name) / "missing")]
        for p in bad:
            with self.assertRaises(ValueError, msg=p):
                build_server(e, {"folder": p})

    def test_newline_and_nul_are_refused(self):
        for bad in ("abc\ndef", "abc\x00def", "abc\rdef"):
            with self.assertRaises(ValueError) as cm:
                build_server(self.entries["github"], {"token": bad})
            self.assertNotIn("abc", str(cm.exception))
        with self.assertRaises(ValueError):
            build_server(self.entries["filesystem"], {"folder": self.folder + "\n"})

    def test_placeholder_secret_is_refused(self):
        with self.assertRaises(ValueError):
            build_server(self.entries["github"], {"token": "YOUR_TOKEN_HERE"})

    def test_error_text_never_has_the_secret(self):
        try:
            build_server(self.entries["github"], {"token": FAKE + "\n"})
        except ValueError as e:
            self.assertNotIn(FAKE, str(e))


class ValidateBroken(unittest.TestCase):
    def setUp(self):
        self.good = load_catalog()

    def broken(self, mutate, index=0):
        data = copy.deepcopy(self.good)
        mutate(data["servers"][index], data)
        return validate_catalog(data)

    def entry(self, ident):
        return next(i for i, e in enumerate(self.good["servers"]) if e["id"] == ident)

    def test_unpinned(self):
        for tail in ("@latest", "", "@*"):
            idx = self.entry("memory")
            problems = self.broken(lambda e, d: e["args"].__setitem__(1, "@modelcontextprotocol/server-memory" + tail), idx)
            self.assertTrue(problems, tail)

    def test_unpinned_uvx(self):
        idx = self.entry("time")
        self.assertTrue(self.broken(lambda e, d: e["args"].__setitem__(0, "mcp-server-time"), idx))

    def test_pin_must_match_version_field(self):
        idx = self.entry("time")
        self.assertTrue(self.broken(lambda e, d: e.__setitem__("version", "1.0.0"), idx))

    def test_bad_name_and_duplicate_id(self):
        self.assertTrue(self.broken(lambda e, d: e.__setitem__("id", "Bad Name")))
        self.assertTrue(self.broken(lambda e, d: d["servers"][1].__setitem__("id", e["id"])))

    def test_http_url(self):
        idx = self.entry("github")
        self.assertTrue(self.broken(lambda e, d: e.__setitem__("url", "http://example.com/mcp"), idx))

    def test_command_must_be_npx_or_uvx(self):
        self.assertTrue(self.broken(lambda e, d: e.__setitem__("command", "docker")))

    def test_missing_field_and_wrong_type(self):
        self.assertTrue(self.broken(lambda e, d: e.pop("safety")))
        self.assertTrue(self.broken(lambda e, d: e.__setitem__("args", "nope")))
        self.assertTrue(validate_catalog([]))
        self.assertTrue(validate_catalog({"version": 2, "updated": "2026-11-03", "servers": []}))

    def test_placeholder_without_input(self):
        idx = self.entry("filesystem")
        self.assertTrue(self.broken(lambda e, d: e.__setitem__("inputs", []), idx))

    def test_blocked_names(self):
        self.good["servers"].append(secret_env_entry())
        idx = self.entry("dbtest")
        self.assertTrue(self.broken(lambda e, d: e["inputs"][0].__setitem__("name", "PATH"), idx))
        idx = self.entry("github")
        self.assertTrue(self.broken(lambda e, d: e["inputs"][0].__setitem__("name", "Host"), idx))
        self.assertTrue(self.broken(lambda e, d: e["inputs"][0].__setitem__("name", "Bad Header"), idx))

    def test_secret_default_description_and_html(self):
        idx = self.entry("github")
        self.assertTrue(self.broken(lambda e, d: e["inputs"][0].__setitem__("default", "ghp_" + "a" * 30), idx))
        self.assertTrue(self.broken(lambda e, d: e.__setitem__("description", "x" * 150)))
        self.assertTrue(self.broken(lambda e, d: e.__setitem__("title", "<b>Bold</b>")))

    def test_secret_in_args(self):
        idx = self.entry("memory")
        self.assertTrue(self.broken(lambda e, d: e["args"].append("--api-key=" + "k" * 30), idx))

    def test_duplicate_input_keys(self):
        idx = self.entry("filesystem")
        self.assertTrue(self.broken(lambda e, d: e["inputs"].append(dict(e["inputs"][0])), idx))


if __name__ == "__main__":
    unittest.main()
