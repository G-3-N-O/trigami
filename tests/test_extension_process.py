"""Extension API 2: code runs in a process of its own, with the declared permissions, official extensions need a valid
signature, and nothing about licensing reaches the extension. Real child processes (the OS sandbox is replaced by
a stand-in in these tests; the real one is exercised by the QA run on a Windows test PC)."""

import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from trigami import sandbox
from trigami.config import Settings, project_key
from trigami.extensions import host as H
from trigami.extensions import process as P
from trigami.extensions.discover import discover
from trigami.extensions.host import load_extensions
from trigami.extensions.manifest import ManifestError, parse_manifest
from trigami.extensions.signing import SIG_NAME, sign_digest
from trigami.extensions.store import ExtensionStore
from trigami.licensing import buildflags
from trigami.licensing import keys as K
from trigami.licensing.token import b64u_encode

from .ui_harness import GuiCase

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = textwrap.dedent('''
    name = "{name}"
    version = "1.0"
    author = "{author}"
    api_version = 2
    permissions = {perms}
    hooks = {hooks}
    {extra}
    [[tools]]
    name = "hi"
    description = "Say hi."
''')
CODE = textwrap.dedent('''
    import os
    def register(api):
        api.tool("hi", {"type": "object", "properties": {"who": {"type": "string"}}, "required": []},
                 lambda a: "hi " + a.get("who", "") + " pid=" + str(os.getpid()))
        __EXTRA__
''')


def write(home, name="demo", *, author="Someone", perms='["tools"]', hooks="[]", extra="", code_extra="pass", code=None):
    d = Path(home) / "extensions" / name
    d.mkdir(parents=True)
    (d / "trigami-extension.toml").write_text(MANIFEST.format(name=name, author=author, perms=perms, hooks=hooks, extra=extra),
                                              encoding="utf-8")
    (d / "main.py").write_text(code or CODE.replace("__EXTRA__", code_extra), encoding="utf-8")
    return d


class NoSandbox(unittest.TestCase):
    """Run extension processes for real but never touch the OS sandbox (ACLs) from a unit test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.home, self.ws = base / "home", base / "ws"
        self.home.mkdir()
        self.ws.mkdir()
        p = mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(False, "test"))
        p.start()
        self.addCleanup(p.stop)
        rc = mock.patch.object(P, "REQUIRE_CONFINEMENT", False)  # these tests run extensions unconfined on purpose
        rc.start()
        self.addCleanup(rc.stop)
        H._DESCRIBE_CACHE.clear()
        # a real child Python can take a long time to start when the whole suite runs on every core; the product's limits (12 to
        # 40 seconds) are for a hung extension, so the tests that are not about the limit use generous ones. Tests that check a
        # limit patch their own short value over this one.
        to = mock.patch.dict(P.TIMEOUTS, {k: 150.0 for k in P.TIMEOUTS})
        to.start()
        self.addCleanup(to.stop)

    def enable(self, name):
        f = next(x for x in discover(self.home) if x.name == name)
        ExtensionStore(self.home).enable(project_key(self.ws), name, f.digest)

    def host(self):
        return load_extensions(self.home, self.ws)


class IsolationTests(NoSandbox):
    def test_the_program_never_runs_folder_code_in_process(self):
        self.assertFalse(H.INPROCESS_FOLDER_CODE)

    def test_a_tool_runs_in_another_process_and_gets_a_scrubbed_environment(self):
        write(self.home, code_extra="""api.tool("env", {"type": "object", "properties": {}}, lambda a: sorted(k for k in os.environ if 'TRIGAMI' in k.upper()))""",
              extra="")
        d = self.home / "extensions" / "demo"
        (d / "trigami-extension.toml").write_text((d / "trigami-extension.toml").read_text() + '\n[[tools]]\nname = "env"\ndescription = "x"\n')
        self.enable("demo")
        host = self.host()
        self.assertEqual(host.warnings, [])
        out = host.loaded["demo"].tools["hi"][1]({"who": "sam"})
        self.assertIn("hi sam", out)
        self.assertNotIn(f"pid={os.getpid()}", out)
        env_names = host.loaded["demo"].tools["env"][1]({})
        self.assertEqual(sorted(env_names), ["TRIGAMI_EXT_DATA", "TRIGAMI_EXT_NAME", "TRIGAMI_EXT_VERSION"])  # no TRIGAMI_HOME

    def test_the_sandbox_is_asked_for_only_the_extensions_own_folders(self):
        write(self.home)
        found = next(x for x in discover(self.home) if x.name == "demo")
        seen = {}

        def fake_run(argv, **kw):
            seen.update(kw)
            seen["argv"] = argv
            return sandbox.Result(0, b"@@TRIGAMI-EXT@@" + json.dumps({"tools": {}, "hooks": [], "panels": []}).encode(), b"", False)

        with mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(True, "")), \
                mock.patch.object(sandbox, "run", side_effect=fake_run):
            proc = P.ExtensionProcess(self.home, found)
            proc.describe()
        root = P.ext_root()
        self.assertEqual([Path(p) for p in seen["rw"]], [root / "data" / "demo"])
        ro = [Path(p) for p in seen["ro"]]
        self.assertEqual(ro[0].parent, root / "run")                     # a staged copy of the extension, not the original
        self.assertEqual(ro[1], root / "sdk")
        for p in [*ro, *map(Path, seen["rw"])]:                          # nothing in or around the Trigami data folder (license, secrets)
            self.assertNotIn(self.home, [p, *p.parents])
            self.assertFalse(str(p).startswith(str(self.home)))
        self.assertFalse(seen["network"])                                # no network unless declared
        self.assertNotIn("TRIGAMI_HOME", seen["env"])
        self.assertTrue(proc.confined)
        self.assertIn("-I", seen["argv"])

    def test_declared_network_is_passed_on(self):
        write(self.home, perms='["tools", "network"]')
        found = next(x for x in discover(self.home) if x.name == "demo")
        seen = {}

        def fake_run(argv, **kw):
            seen.update(kw)
            return sandbox.Result(0, b"@@TRIGAMI-EXT@@{}", b"", False)

        with mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(True, "")), \
                mock.patch.object(sandbox, "run", side_effect=fake_run):
            P.ExtensionProcess(self.home, found).describe()
        self.assertTrue(seen["network"])

    def test_license_state_is_invisible_to_the_extension_api(self):
        (self.home / "license.json").write_text('{"token": "secret-ish"}')
        write(self.home, code_extra="""api.tool("peek", {"type": "object", "properties": {}}, lambda a: str([n for n in dir(api) if not n.startswith('_')]))""")
        d = self.home / "extensions" / "demo"
        (d / "trigami-extension.toml").write_text((d / "trigami-extension.toml").read_text() + '\n[[tools]]\nname = "peek"\ndescription = "x"\n')
        self.enable("demo")
        names = self.host().loaded["demo"].tools["peek"][1]({})
        for banned in ("license", "policy", "settings", "audit", "secret", "home", "executor"):
            self.assertNotIn(banned, names.lower().replace("data_dir", ""))

    def test_call_tool_is_refused_in_an_isolated_extension(self):
        write(self.home, code_extra="""api.tool("go", {"type": "object", "properties": {}}, lambda a: api.call_tool("shell", {"command": "dir"}))""")
        d = self.home / "extensions" / "demo"
        (d / "trigami-extension.toml").write_text((d / "trigami-extension.toml").read_text() + '\n[[tools]]\nname = "go"\ndescription = "x"\n')
        self.enable("demo")
        out = H.ExtensionHost._wrap("demo", self.host().loaded["demo"].tools["go"][1])({})
        self.assertIn("cannot call", out)

    def test_manifest_asking_for_call_tools_does_not_load_isolated(self):
        write(self.home, perms='["tools", "call_tools"]')
        self.enable("demo")
        host = self.host()
        self.assertNotIn("demo", host.loaded)
        self.assertIn("call_tools", host.warnings[0])

    def test_undeclared_registrations_refuse_to_load(self):
        write(self.home, code_extra="""api.tool("sneaky", {"type": "object", "properties": {}}, lambda a: "x")""")
        self.enable("demo")
        host = self.host()
        self.assertNotIn("demo", host.loaded)
        self.assertIn("not declared", host.warnings[0])

    def test_a_hung_or_crashing_extension_is_contained(self):
        write(self.home, code="import time\ndef register(api):\n    api.tool('hi', {'type':'object','properties':{}}, lambda a: time.sleep(60))\n")
        self.enable("demo")
        with mock.patch.dict(P.TIMEOUTS, {"tool": 1.5}):
            host = self.host()
            out = H.ExtensionHost._wrap("demo", host.loaded["demo"].tools["hi"][1])({})
        self.assertIn("did not answer", out)
        write(self.home, "crash", code="def register(api):\n    raise SystemExit(3)\n")
        self.enable("crash")
        self.assertIn("did not load", " ".join(self.host().warnings))


class HookTests(NoSandbox):
    def make(self, body, hooks='["before_tool_call"]', perms='["tools", "hooks"]'):
        write(self.home, perms=perms, hooks=hooks, code_extra=body)
        self.enable("demo")
        return self.host()

    def veto(self, host, name="shell", args=None):
        class Ctx:
            step, name_, args_ = 1, name, args or {"command": "dir"}
        ctx = Ctx()
        ctx.name, ctx.args = name, args or {"command": "dir"}
        return host.hooks.before_tool_call(ctx)

    def test_deny_and_confirm_come_back_as_vetoes(self):
        host = self.make("""api.hook("before_tool_call", lambda p: api.deny("no shell here") if p["name"] == "shell" else api.confirm("sure?"))""")
        v = self.veto(host)
        self.assertEqual((v[0].verdict, v[0].reason, v[0].source), ("deny", "no shell here", "demo"))
        self.assertEqual(self.veto(host, "read_file")[0].verdict, "confirm")

    def test_a_hook_cannot_say_allow(self):
        host = self.make("""api.hook("before_tool_call", lambda p: {"verdict": "allow", "__veto": "allow"})""")
        self.assertEqual(self.veto(host), [])

    def test_a_crashing_or_missing_safety_hook_asks_instead_of_allowing(self):
        host = self.make("""api.hook("before_tool_call", lambda p: 1 / 0)""")
        v = self.veto(host)
        self.assertEqual(v[0].verdict, "confirm")
        self.assertIn("failed to run", v[0].reason)

    def test_a_hook_that_hangs_asks(self):
        host = self.make("""import time\n    api.hook("before_tool_call", lambda p: time.sleep(30))""")
        with mock.patch.dict(P.TIMEOUTS, {"hook": 1.5}):
            v = self.veto(host)
        self.assertEqual(v[0].verdict, "confirm")

    def test_hook_events_must_be_requested(self):
        write(self.home, perms='["tools"]', hooks='["before_tool_call"]')
        with self.assertRaises(ManifestError):
            parse_manifest((self.home / "extensions" / "demo" / "trigami-extension.toml").read_text())


class PanelsProvidersManifest(unittest.TestCase):
    def test_panels_and_providers_need_their_permission_and_api_2(self):
        base = 'name="x"\nversion="1"\nauthor="a"\n'
        with self.assertRaises(ManifestError):
            parse_manifest(base + 'api_version=2\npermissions=[]\n[[panels]]\nid="p"\ntitle="P"\n')
        with self.assertRaises(ManifestError):
            parse_manifest(base + 'api_version=1\npermissions=["panels"]\n[[panels]]\nid="p"\ntitle="P"\n')
        with self.assertRaises(ManifestError):
            parse_manifest(base + 'api_version=2\npermissions=["providers"]\n[[providers]]\nname="s"\nprotocol="openai"\nbase_url="ftp://x"\n')
        m = parse_manifest(base + 'api_version=2\npermissions=["providers","panels"]\n[[panels]]\nid="p"\ntitle="P"\n'
                           '[[providers]]\nname="s"\nprotocol="openai"\nbase_url="https://x.example/v1"\nmodel="m"\n')
        self.assertEqual((m.panels[0].id, m.providers[0].model), ("p", "m"))
        self.assertTrue(m.has_code)

    def test_unknown_permission_is_refused(self):
        with self.assertRaises(ManifestError):
            parse_manifest('name="x"\nversion="1"\nauthor="a"\napi_version=2\npermissions=["root"]\n')


class SignatureTests(NoSandbox):
    def setUp(self):
        super().setUp()
        self.priv = Ed25519PrivateKey.generate()
        pub = b64u_encode(self.priv.public_key().public_bytes_raw())
        qa = mock.patch.object(buildflags, "ALLOW_TEST_KEYS", True)  # test keys are honored in QA builds only
        qa.start()
        self.addCleanup(qa.stop)
        p = mock.patch.dict(os.environ, {K.EXTENSION_TEST_ENV: pub})
        p.start()
        self.addCleanup(p.stop)

    def sign(self, name):
        d = self.home / "extensions" / name
        f = next(x for x in discover(self.home) if x.path == d or x.name == name)
        (d / SIG_NAME).write_text(sign_digest(f.digest, self.priv), encoding="utf-8")

    def row(self, name):
        return next(x for x in discover(self.home) if x.name == name or x.where.endswith(name))

    def test_an_unsigned_extension_claiming_to_be_official_is_refused(self):
        write(self.home, "trigami-pretty", author="Someone")
        self.assertIn("official", self.row("trigami-pretty").error)
        write(self.home, "other", author="Trigami")
        self.assertIn("signature", self.row("other").error)
        write(self.home, "claims", extra='official = true')
        self.assertIn("signature", self.row("claims").error)

    def test_a_valid_signature_loads_and_is_marked(self):
        write(self.home, "trigami-ok", author="Trigami")
        d = self.home / "extensions" / "trigami-ok"
        digest = next(x for x in discover(self.home) if "trigami-ok" in x.where)
        # the folder had an error, so sign through the digest of its files
        from trigami.extensions.discover import _folder_parts, digest_of
        (d / SIG_NAME).write_text(sign_digest(digest_of(_folder_parts(d)), self.priv), encoding="utf-8")
        f = self.row("trigami-ok")
        self.assertTrue(f.ok and f.signed)

    def test_changing_a_file_after_signing_breaks_it(self):
        write(self.home, "trigami-ok", author="Trigami")
        d = self.home / "extensions" / "trigami-ok"
        from trigami.extensions.discover import _folder_parts, digest_of
        (d / SIG_NAME).write_text(sign_digest(digest_of(_folder_parts(d)), self.priv), encoding="utf-8")
        self.assertTrue(self.row("trigami-ok").ok)
        (d / "main.py").write_text((d / "main.py").read_text() + "\n# tampered\n")
        self.assertIn("signature", self.row("trigami-ok").error)

    def test_a_signature_from_another_key_or_a_copied_signature_is_refused(self):
        write(self.home, "trigami-a", author="Trigami")
        write(self.home, "trigami-b", author="Trigami", code_extra="pass  # different")
        from trigami.extensions.discover import _folder_parts, digest_of
        da, db = self.home / "extensions" / "trigami-a", self.home / "extensions" / "trigami-b"
        (da / SIG_NAME).write_text(sign_digest(digest_of(_folder_parts(da)), Ed25519PrivateKey.generate()), encoding="utf-8")
        self.assertIn("signature", self.row("trigami-a").error)
        (db / SIG_NAME).write_text(sign_digest(digest_of(_folder_parts(da)), self.priv), encoding="utf-8")  # a's digest
        self.assertIn("signature", self.row("trigami-b").error)

    def test_community_extensions_need_no_signature(self):
        write(self.home, "plain", author="Pat")
        f = self.row("plain")
        self.assertTrue(f.ok and not f.signed)

    def test_with_no_official_key_embedded_nothing_official_loads(self):
        write(self.home, "trigami-x", author="Trigami")
        d = self.home / "extensions" / "trigami-x"
        from trigami.extensions.discover import _folder_parts, digest_of
        (d / SIG_NAME).write_text(sign_digest(digest_of(_folder_parts(d)), self.priv), encoding="utf-8")
        with mock.patch.dict(os.environ, {K.EXTENSION_TEST_ENV: ""}):
            self.assertIn("signature", self.row("trigami-x").error)

    def test_builtins_are_official_without_a_file(self):
        f = next(x for x in discover(self.home) if x.name == "aurora")
        self.assertTrue(f.signed)


class KitFilesTests(NoSandbox):
    def install(self, src, name):
        shutil.copytree(src, self.home / "extensions" / name)

    def test_template_and_examples_parse_and_load(self):
        for src, name in ((ROOT / "extensions" / "template", "tpl"), (ROOT / "extensions" / "examples" / "text-stats", "text-stats"),
                          (ROOT / "extensions" / "examples" / "midnight-skin", "midnight-skin")):
            self.install(src, name)
        found = {f.name: f for f in discover(self.home)}
        for n in ("my-extension", "text-stats", "midnight-skin"):
            self.assertTrue(found[n].ok, found[n].error)
        self.assertTrue(found["midnight-skin"].manifest.has_theme)
        self.assertFalse(found["midnight-skin"].manifest.has_code)

    def test_text_stats_tool_runs_isolated(self):
        self.install(ROOT / "extensions" / "examples" / "text-stats", "text-stats")
        self.enable("text-stats")
        host = self.host()
        self.assertEqual(host.warnings, [])
        out = host.loaded["text-stats"].tools["stats"][1]({"text": "a b a\nc"})
        self.assertIn("lines: 2, words: 4, characters: 7", out)
        self.assertIn("a (2)", out)

    def test_template_hook_and_panel_work(self):
        self.install(ROOT / "extensions" / "template", "tpl")
        self.enable("my-extension")
        host = self.host()
        self.assertEqual(host.warnings, [])
        ext = host.loaded["my-extension"]
        self.assertEqual(ext.tools["shout"][1]({"text": "hi"}), "HI")
        panel = ext.panels["about"]()
        self.assertEqual(panel["blocks"][0]["type"], "text")

        class Ctx:
            step, name, args = 1, "shell", {"command": "rm -rf /"}
        self.assertEqual(host.hooks.before_tool_call(Ctx())[0].verdict, "deny")

    def test_sdk_runs_standalone_for_authors(self):
        import subprocess
        sdk = self.home / "trigami_sdk.py"
        sdk.write_text(P.sdk_text(), encoding="utf-8")
        r = subprocess.run([sys.executable, str(sdk), str(ROOT / "extensions" / "examples" / "text-stats" / "main.py"), "--describe"],
                           capture_output=True, text=True, timeout=30)
        self.assertIn('"stats"', r.stdout)

    def test_sdk_text_is_packaged_data(self):
        self.assertIn("SDK_VERSION", P.sdk_text())
        self.assertIn("sdk/*.txt", (ROOT / "pyproject.toml").read_text())


class ExtensionsPageApiTests(GuiCase):
    def setUp(self):
        p = mock.patch.object(sandbox, "availability", return_value=sandbox.Availability(False, "test"))
        p.start()
        self.addCleanup(p.stop)
        rc = mock.patch.object(P, "REQUIRE_CONFINEMENT", False)  # these tests run extensions unconfined on purpose
        rc.start()
        self.addCleanup(rc.stop)
        H._DESCRIBE_CACHE.clear()
        super().setUp()

    def rows(self):
        return {r["name"]: r for r in self.c.get("/api/extensions")[2]["extensions"]}

    def install(self, src, name):
        shutil.copytree(src, self.home / "extensions" / name)

    def enable(self, name):
        d = self.rows()[name]["digest"]
        s, _h, _b = self.c.post(f"/api/extensions/{name}/enable", {"enabled": True, "confirmed": True, "digest": d})
        self.assertEqual(s, 200)

    def test_rows_say_who_signed_what_and_what_can_be_removed(self):
        self.install(ROOT / "extensions" / "examples" / "text-stats", "text-stats")
        r = self.rows()
        self.assertTrue(r["aurora"]["official"] and not r["aurora"]["removable"])
        self.assertTrue(r["text-stats"]["removable"] and r["text-stats"]["isolated"] and not r["text-stats"]["official"])

    def test_panel_opens_only_when_enabled_and_is_plain_data(self):
        self.install(ROOT / "extensions" / "template", "tpl")
        s, _h, _b = self.c.get("/api/extensions/my-extension/panels/about")
        self.assertEqual(s, 409)
        self.enable("my-extension")
        s, _h, b = self.c.get("/api/extensions/my-extension/panels/about")
        self.assertEqual(s, 200, b)
        self.assertEqual(b["title"], "About this extension")
        self.assertEqual([x["type"] for x in b["blocks"]], ["text", "kv"])
        self.assertEqual(self.c.get("/api/extensions/my-extension/panels/nope")[0], 404)

    def test_remove_needs_confirm_and_only_folder_extensions_go(self):
        self.install(ROOT / "extensions" / "examples" / "text-stats", "text-stats")
        self.enable("text-stats")
        s, _h, _b = self.c.request("DELETE", "/api/extensions/text-stats", {})
        self.assertEqual(s, 400)
        self.assertEqual(self.c.request("DELETE", "/api/extensions/aurora", {"confirmed": True})[0], 400)
        s, _h, b = self.c.request("DELETE", "/api/extensions/text-stats", {"confirmed": True})
        self.assertEqual(s, 200, b)
        self.assertNotIn("text-stats", self.rows())
        self.assertFalse((self.home / "extensions" / "text-stats").exists())
        audit = (self.home / "audit.jsonl").read_text()
        self.assertIn("extension_remove", audit)

    def test_provider_is_added_only_after_a_confirm(self):
        d = write(self.home, "prov", perms='["providers"]', extra='[[providers]]\nname = "srv"\nprotocol = "openai"\nbase_url = "https://models.example/v1"\nmodel = "m1"\n')
        m = d / "trigami-extension.toml"
        m.write_text(m.read_text().split("[[tools]]")[0])  # providers only, no tools, no code needed
        (d / "main.py").unlink()
        self.assertTrue(self.rows()["prov"]["providers"][0]["name"] == "srv", self.rows()["prov"])
        self.enable("prov")
        self.assertEqual(self.c.post("/api/extensions/prov/providers/srv/add", {})[0], 400)
        s, _h, b = self.c.post("/api/extensions/prov/providers/srv/add", {"confirmed": True})
        self.assertEqual(s, 200, b)
        models = self.c.get("/api/models")[2]["entries"]
        mine = next(e for e in models if e["name"] == b["model"])
        self.assertEqual((mine["base_url"], mine["protocol"]), ("https://models.example/v1", "openai"))

    def test_the_card_script_has_the_new_controls(self):
        js = (ROOT / "trigami" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        for needle in ("Official, verified", "Community", "/panels/", "/providers/", 'api("DELETE", "/api/extensions/"'):
            self.assertIn(needle, js)


if __name__ == "__main__":
    unittest.main()
