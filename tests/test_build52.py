"""Build 52: the easy browser-extension setup. The pairing link, the setup wizard's API (an armed code turns browsers on, a plain code
never does), the address the wizard picks, the default browser profile for a project nobody set (an explicit choice wins), the ids
the extension may have once a store assigns its own, the store package, the popup's paste box and the Quick start help."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from trigami import brand, extbridge
from trigami.ui import ext_api, projects
from trigami.ui.store import ApiError

from .test_build51 import ServerTests
from .ui_harness import GuiCase
from ._pro import needs_pro

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "trigami" / "browser_ext"


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class PairingLinkTests(unittest.TestCase):
    def test_a_link_round_trips_and_is_strict(self):
        link = extbridge.make_pairing_link("http://127.0.0.1:55321", "abcd-efgh")
        self.assertEqual(link, "trigami-pair:ABCD-EFGH@http://127.0.0.1:55321")
        self.assertEqual(extbridge.parse_pairing_link(link), ("http://127.0.0.1:55321", "ABCDEFGH"))
        self.assertEqual(extbridge.parse_pairing_link("  trigami-pair:ABCDEFGH@https://testbox.example-tailnet.ts.net:8780  "),
                         ("https://testbox.example-tailnet.ts.net:8780", "ABCDEFGH"))

    def test_an_address_that_is_not_allowed_is_refused(self):
        for bad in ("trigami-pair:ABCD-EFGH@http://10.0.0.5:8780",          # plain http off this computer
                    "trigami-pair:ABCD-EFGH@http://evil.example.com",
                    "trigami-pair:ABCD-EFGH@https://user:pw@host:1",         # credentials in the address
                    "trigami-pair:ABCD-EFGH@https://host/path",              # more than an origin
                    "trigami-pair:ABCD-EFGH@ftp://host", "trigami-pair:ABC@https://host", "ABCD-EFGH", "", None, 5,
                    "trigami-pair:ABCD-EFGH@https://host:8780 and more"):
            self.assertIsNone(extbridge.parse_pairing_link(bad), bad)

    def test_the_popup_parser_applies_the_same_rules(self):
        js = (EXT / "popup.js").read_text(encoding="utf-8")
        m = re.search(r"function parseLink[\s\S]*?\n}\n", js)
        self.assertIsNotNone(m)
        self.assertIn("trigami-pair:", m.group(0))
        self.assertIn("originOf(m[2])", m.group(0))                          # the typed-field address rule, so a link can't widen it
        self.assertIn("origin === m[2]", m.group(0))
        # a paste box exists, the separate fields moved under "More options"
        html = (EXT / "popup.html").read_text(encoding="utf-8")
        self.assertIn('id="link"', html)
        self.assertLess(html.index('id="link"'), html.index("<details>"))
        self.assertLess(html.index("<details>"), html.index('id="server"'))
        self.assertIn("More options", html)

    def test_the_popup_asks_the_browser_before_any_other_await(self):
        js = (EXT / "popup.js").read_text(encoding="utf-8")
        body = js[js.index("async function doPair"):]
        body = re.sub(r"//[^\n]*", "", body[:body.index("\n}\n")])
        first_await = body.index("await")
        self.assertEqual(body.index("await chrome.permissions.request"), first_await)

    def test_node_agrees_with_python_on_the_parser(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        js = (EXT / "popup.js").read_text(encoding="utf-8")
        helpers = js[js.index("function originOf"):js.index("// \"example.com\" is that one host")]
        cases = ["trigami-pair:ABCD-EFGH@http://127.0.0.1:55321", "trigami-pair:ABCD-EFGH@https://x.ts.net:8780",
                 "trigami-pair:ABCD-EFGH@http://10.0.0.5:1", "trigami-pair:ABCD-EFGH@https://u:p@x:1", "nonsense"]
        script = helpers + "\nfor (const c of %s) console.log(JSON.stringify(parseLink(c)));" % json.dumps(cases)
        p = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        got = [json.loads(x) for x in p.stdout.strip().splitlines()]
        want = []
        for c in cases:
            r = extbridge.parse_pairing_link(c)
            want.append({"origin": r[0], "code": r[1]} if r else None)
        self.assertEqual(got, want)


class ArmedCodeTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.p = extbridge.ExtPairing(self.clock)

    def test_an_armed_code_reports_it_once_and_a_plain_one_never_does(self):
        code, _ = self.p.create(armed=True)
        self.assertEqual(self.p.consume_armed(code), (True, True))
        self.assertEqual(self.p.consume_armed(code), (False, False))        # used
        code, _ = self.p.create()
        self.assertEqual(self.p.consume_armed(code), (True, False))

    def test_cancel_a_new_code_expiry_and_wrong_guesses_disarm(self):
        code, _ = self.p.create(armed=True)
        self.p.cancel()
        self.assertEqual(self.p.consume_armed(code), (False, False))
        self.p.create(armed=True)
        code, _ = self.p.create()                                           # a new, plain code replaces the armed one
        self.assertEqual(self.p.consume_armed(code), (True, False))
        code, _ = self.p.create(armed=True)
        self.clock.t += extbridge.PAIRING_TTL_S + 1
        self.assertEqual(self.p.consume_armed(code), (False, False))
        code, _ = self.p.create(armed=True)
        for _i in range(extbridge.MAX_FAILS):
            self.p.consume_armed("WRONGCODE")
        self.assertEqual(self.p.consume_armed(code), (False, False))
        self.assertEqual(self.p.remaining(), 0)


class AddressPickTests(unittest.TestCase):
    A = {"same_pc": "http://127.0.0.1:55321", "network": "https://pc.tail1.ts.net:8780", "network_kind": "https", "network_note": ""}

    def test_same_computer_uses_the_loopback_address(self):
        self.assertEqual(ext_api.pick_address(self.A, "same")["origin"], "http://127.0.0.1:55321")

    def test_another_computer_prefers_the_trusted_tailscale_address(self):
        r = ext_api.pick_address(self.A, "other")
        self.assertEqual((r["origin"], r["kind"], r["note"]), ("https://pc.tail1.ts.net:8780", "tailscale", ""))

    def test_a_lan_address_comes_with_a_certificate_note(self):
        r = ext_api.pick_address({**self.A, "network": "https://192.0.2.30:8780", "network_kind": "local-https"}, "other")
        self.assertEqual(r["kind"], "lan")
        self.assertIn("certificate", r["note"])

    def test_no_loopback_address_falls_back_to_the_network_one(self):
        r = ext_api.pick_address({**self.A, "same_pc": ""}, "same")
        self.assertEqual(r["origin"], "https://pc.tail1.ts.net:8780")

    def test_plain_http_on_the_network_is_never_offered(self):
        r = ext_api.pick_address({"same_pc": "http://127.0.0.1:1", "network": "http://10.0.0.5:8780", "network_kind": "http"}, "other")
        self.assertEqual(r["origin"], "")
        self.assertTrue(r["note"])
        self.assertEqual(ext_api.pick_address({"same_pc": "", "network": "", "network_kind": ""}, "same")["origin"], "")


class WizardApiTests(GuiCase):
    gui = ServerTests.gui
    plain = ServerTests.plain

    def begin(self, **body):
        st, b = self.gui("POST", "/api/browsers/pair", body)
        return st, b

    @needs_pro
    def test_the_wizard_returns_the_link_with_the_code_and_the_right_address(self):
        st, b = self.begin(turn_on=True, confirmed=True)
        self.assertEqual(st, 200, b)
        self.assertTrue(b["turn_on"])
        origin, code = extbridge.parse_pairing_link(b["link"])
        self.assertEqual(origin, b["address"])
        self.assertEqual(b["address_kind"], "same_pc")
        self.assertTrue(b["address"].startswith("http://127.0.0.1:"))
        self.assertEqual(code, b["code"].replace("-", ""))

    @needs_pro
    def test_turning_on_needs_the_confirm(self):
        self.assertEqual(self.begin(turn_on=True)[0], 400)
        self.assertFalse(self.gui("GET", "/api/browsers")[1]["enabled"])

    @needs_pro
    def test_pairing_with_the_wizards_code_turns_browsers_on(self):
        _st, b = self.begin(turn_on=True, confirmed=True)
        st, got = self.plain("POST", "/api/ext/pair", {"code": b["code"], "name": "Edge", "browser": "Edge", "version": "1.9.1"})
        self.assertEqual(st, 200, got)
        self.assertTrue(got["enabled"])
        self.assertTrue(self.gui("GET", "/api/browsers/status")[1]["enabled"])
        self.assertEqual(self.plain("POST", "/api/ext/pair", {"code": b["code"]})[0], 401)   # single use
        self.assertTrue(any(r.get("tool") == "browser_ext_on" for r in self.audit_rows()))

    @needs_pro
    def test_only_the_wizards_pairing_becomes_the_default_and_switching_off_ends_it(self):
        store = self.inst.app.__dict__.get("_ext_hub") or ext_api.hub(self.inst.app)
        _st, b = self.begin()
        plain = self.plain("POST", "/api/ext/pair", {"code": b["code"], "name": "A"})[1]["device"]
        self.assertEqual(ext_api.hub(self.inst.app).store.default_device(), "")
        _st, b = self.begin(turn_on=True, confirmed=True)
        wiz = self.plain("POST", "/api/ext/pair", {"code": b["code"], "name": "B"})[1]["device"]
        hub = ext_api.hub(self.inst.app)
        self.assertEqual(hub.store.default_device(), wiz)
        self.assertNotEqual(plain, wiz)
        self.assertEqual(self.gui("PUT", "/api/browsers", {"enabled": False})[0], 200)
        self.assertEqual(hub.store.default_device(), "")

    @needs_pro
    def test_removing_the_default_browser_ends_the_default(self):
        _st, b = self.begin(turn_on=True, confirmed=True)
        dev = self.plain("POST", "/api/ext/pair", {"code": b["code"], "name": "B"})[1]["device"]
        self.assertEqual(self.gui("DELETE", "/api/browsers/" + dev)[0], 200)
        self.assertEqual(ext_api.hub(self.inst.app).store.default_device(), "")

    @needs_pro
    def test_a_plain_code_never_turns_anything_on(self):
        _st, b = self.begin()
        self.assertFalse(b["turn_on"])
        st, got = self.plain("POST", "/api/ext/pair", {"code": b["code"], "name": "Edge"})
        self.assertEqual(st, 200)
        self.assertFalse(got["enabled"])
        self.assertFalse(self.gui("GET", "/api/browsers/status")[1]["enabled"])

    @needs_pro
    def test_cancel_or_a_new_plain_code_disarms_the_wizards_code(self):
        _st, b = self.begin(turn_on=True, confirmed=True)
        self.gui("DELETE", "/api/browsers/pair")
        self.assertEqual(self.plain("POST", "/api/ext/pair", {"code": b["code"]})[0], 401)
        _st, b1 = self.begin(turn_on=True, confirmed=True)
        _st, b2 = self.begin()
        self.assertEqual(self.plain("POST", "/api/ext/pair", {"code": b1["code"]})[0], 401)
        st, got = self.plain("POST", "/api/ext/pair", {"code": b2["code"], "name": "Edge"})
        self.assertEqual(st, 200)
        self.assertFalse(got["enabled"])

    @needs_pro
    def test_the_status_route_is_cheap_and_shows_a_new_browser(self):
        st, s = self.gui("GET", "/api/browsers/status")
        self.assertEqual((st, s["browsers"]), (200, []))
        self.assertNotIn("addresses", s)
        _st, b = self.begin(turn_on=True, confirmed=True)
        self.plain("POST", "/api/ext/pair", {"code": b["code"], "name": "Edge", "browser": "Edge"})
        self.assertEqual(len(self.gui("GET", "/api/browsers/status")[1]["browsers"]), 1)

    def test_a_remote_window_cannot_start_it_and_the_plan_gate_blocks_it(self):
        with mock.patch.object(ext_api, "_local_only", side_effect=ApiError(403, "only on the PC")):
            with self.assertRaises(ApiError) as ctx:
                ext_api.post_pair(self.inst.app, None, {"turn_on": True, "confirmed": True})
            self.assertEqual(ctx.exception.status, 403)
        with mock.patch("trigami.licensing.allows", lambda f: f != "browse_full"):
            st, _b = self.begin(turn_on=True, confirmed=True)
            self.assertEqual(st, 409)

    def test_the_store_urls_slot_is_empty_until_set(self):
        self.assertEqual(self.gui("GET", "/api/browsers")[1]["store_urls"], {})
        with mock.patch.dict(extbridge.STORE_URLS, {"edge": "https://microsoftedge.microsoft.com/addons/detail/x"}):
            self.assertEqual(list(self.gui("GET", "/api/browsers")[1]["store_urls"]), ["edge"])

    def audit_rows(self):
        from trigami.config import audit_log_path
        path = audit_log_path(self.inst.app.home)
        rows = []
        if Path(path).exists():
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
        return rows


class ExtensionIdTests(GuiCase):
    gui = ServerTests.gui
    plain = ServerTests.plain
    STORE_ID = "a" * 32

    def test_only_listed_ids_are_accepted_and_the_list_is_not_reachable_from_outside(self):
        self.assertEqual(extbridge.extension_ids(), (extbridge.extension_id(),))
        self.assertTrue(extbridge.origin_allowed("chrome-extension://" + extbridge.extension_id()))
        self.assertFalse(extbridge.origin_allowed("chrome-extension://" + self.STORE_ID))
        with mock.patch.object(extbridge, "STORE_EXTENSION_IDS", (self.STORE_ID, "not-an-id")):
            self.assertEqual(extbridge.extension_ids(), (extbridge.extension_id(), self.STORE_ID))
            self.assertTrue(extbridge.origin_allowed("chrome-extension://" + self.STORE_ID))
            self.assertFalse(extbridge.origin_allowed("chrome-extension://" + "b" * 32))
            self.assertFalse(extbridge.origin_allowed("https://evil.example"))
        with mock.patch.dict("os.environ", {"TRIGAMI_EXTENSION_IDS": "c" * 32 + ", junk"}):
            self.assertIn("c" * 32, extbridge.extension_ids())

    @needs_pro
    def test_the_server_accepts_a_store_id_as_origin_and_still_refuses_a_stranger(self):
        _st, b = self.gui("POST", "/api/browsers/pair", {})
        body = {"code": b["code"], "name": "Edge"}
        st, _ = self.plain("POST", "/api/ext/pair", body, {"Origin": "chrome-extension://" + self.STORE_ID})
        self.assertEqual(st, 403)
        with mock.patch.object(extbridge, "STORE_EXTENSION_IDS", (self.STORE_ID,)):
            st, got = self.plain("POST", "/api/ext/pair", body, {"Origin": "chrome-extension://" + self.STORE_ID})
            self.assertEqual(st, 200, got)


class DefaultProfileTests(unittest.TestCase):
    class Hub:
        def __init__(self, enabled=True, rows=(), default="ab12cd34"):
            self._e, self._rows = enabled, list(rows)
            self.store = type("S", (), {"default_device": staticmethod(lambda: default)})()

        def enabled(self):
            return self._e

        def connected(self):
            return self._rows

    DEV = "ab12cd34"

    def hub(self, **kw):
        return self.Hub(rows=[{"id": self.DEV, "connected": True}], **kw)

    def proj(self, **kw):
        return {"id": "a" * 12, "browser_profile": "own", **kw}

    @needs_pro
    def test_a_project_nobody_set_uses_the_paired_connected_browser(self):
        self.assertEqual(projects.effective_browser_profile(self.proj(), self.hub()), ("ext:" + self.DEV, True))

    def test_only_the_browser_the_wizard_paired_is_the_default(self):
        self.assertEqual(projects.effective_browser_profile(self.proj(), self.Hub(rows=[{"id": self.DEV, "connected": True}], default="")), ("own", False))
        self.assertEqual(projects.effective_browser_profile(self.proj(), self.Hub(rows=[{"id": "ffffffff", "connected": True}])), ("own", False))

    def test_an_explicit_choice_wins_including_an_explicit_own(self):
        self.assertEqual(projects.effective_browser_profile(self.proj(browser_profile_set=True), self.hub()), ("own", False))
        self.assertEqual(projects.effective_browser_profile(self.proj(browser_profile="edge"), self.hub()), ("edge", False))
        other = "ext:" + "ff" * 4
        self.assertEqual(projects.effective_browser_profile(self.proj(browser_profile=other), self.hub()), (other, False))

    def test_no_default_without_a_connected_browser_the_switch_or_the_plan(self):
        self.assertEqual(projects.effective_browser_profile(self.proj(), None), ("own", False))
        self.assertEqual(projects.effective_browser_profile(self.proj(), self.Hub()), ("own", False))                     # none paired
        self.assertEqual(projects.effective_browser_profile(self.proj(), self.Hub(rows=[{"id": self.DEV, "connected": False}])), ("own", False))
        self.assertEqual(projects.effective_browser_profile(self.proj(), self.hub(enabled=False)), ("own", False))
        with mock.patch("trigami.licensing.allows", lambda f: False):
            self.assertEqual(projects.effective_browser_profile(self.proj(), self.hub()), ("own", False))

    def test_the_flag_is_kept_in_the_store_and_the_default_is_never_written(self):
        from trigami.ui.projects import ProjectStore
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "home"
            home.mkdir()
            folder = Path(d) / "proj"
            folder.mkdir()
            store = ProjectStore(home)
            p = store.add("P", str(folder))
            self.assertFalse(p["browser_profile_set"])
            self.assertEqual(p["browser_profile"], "own")                 # the default is resolved on read, never saved
            p = store.update(p["id"], browser_profile="own", browser_profile_set=True)
            self.assertTrue(p["browser_profile_set"])
            self.assertTrue(store.get(p["id"])["browser_profile_set"])
            self.assertEqual(projects.effective_browser_profile(store.get(p["id"]), self.hub()), ("own", False))

    def test_workers_and_mcp_still_need_an_explicit_ext_choice(self):
        for rel in ("trigami/ui/worker_browse.py", "trigami/mcpserver/engine.py"):
            self.assertNotIn("effective_browser_profile", (ROOT / rel).read_text(encoding="utf-8"), rel)
        self.assertIn("effective_browser_profile", (ROOT / "trigami" / "session.py").read_text(encoding="utf-8"))

    def test_the_project_row_says_when_the_choice_is_automatic(self):
        text = (ROOT / "trigami" / "ui" / "api.py").read_text(encoding="utf-8")
        self.assertIn('fields["browser_profile_set"] = True', text)
        self.assertIn("browser_profile_is_default", text)


class StorePackageTests(unittest.TestCase):
    def test_the_store_zip_has_no_key_and_the_unpacked_one_keeps_it(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("build_extension", ROOT / "tools" / "build_extension.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with mock.patch.object(mod, "ROOT", Path(tempfile.mkdtemp())):
            store = mod.make_store_zip()
            plain = mod.make_zip()
        with zipfile.ZipFile(store) as z:
            names = z.namelist()
            m = json.loads(z.read("manifest.json"))
        self.assertNotIn("key", m)
        self.assertEqual(m["name"], "Trigami")
        self.assertIn("background.js", names)
        self.assertIn("icons/icon128.png", names)
        self.assertEqual(m["version"], json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))["version"])
        with zipfile.ZipFile(plain) as z:
            self.assertIn("key", json.loads(z.read("manifest.json")))

    def test_the_version_everywhere_is_1_9_1_build_52(self):
        from trigami import __version__
        self.assertEqual((__version__, brand.BUILD), ("2.0.1", "106"))
        m = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((m["version"], m["version_name"]), ("2.0.1", "2.0.1 (build 106)"))
        self.assertIn('version = "2.0.1"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertLessEqual(len(m["description"]), 132)                      # the Chrome Web Store limit

    def test_the_listing_document_covers_what_the_stores_ask(self):
        t = (ROOT / "docs" / "STORE_LISTING_EXTENSION.md").read_text(encoding="utf-8")
        for need in ("Single purpose", "Permission justifications", "scripting", "tabGroups", "alarms", "storage", "<all_urls>",
                     "Privacy practices", "Screenshots", "STORE_EXTENSION_IDS", "Remote code"):
            self.assertIn(need, t)


class PairingDefaultsTests(unittest.TestCase):
    def test_the_extension_is_on_right_after_pairing_and_screenshots_stay_off(self):
        js = (EXT / "background.js").read_text(encoding="utf-8")
        i = js.index("case 'pair':")
        block = js[i:js.index("case 'enable':")]
        self.assertIn("enabled: true, shots: false", block)
        self.assertIn("loop();", block)

    def test_safety_rules_are_untouched(self):
        from trigami.ui import broker
        self.assertIn("browse.ext_sensitive", broker.NEVER_AUTO_RULES)
        self.assertIn("exfil.after_read", broker.NEVER_AUTO_RULES)
        m = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(m["permissions"]), ["alarms", "scripting", "storage", "tabGroups"])
        self.assertNotIn("host_permissions", m)


class HelpTests(unittest.TestCase):
    def test_quick_start_is_first_and_short_and_the_security_detail_moved_down(self):
        t = (ROOT / "trigami" / "ui" / "help" / "browser-extension.md").read_text(encoding="utf-8")
        self.assertLess(t.index("## Quick start"), t.index("## How it keeps you safe"))
        self.assertEqual(t.index("## Quick start"), t.index("\n## ") + 1)             # the first section
        quick = t[t.index("## Quick start"):t.index("## What it is")]
        self.assertLessEqual(len(re.findall(r"(?m)^\d\. ", quick)), 5)
        self.assertIn("Set up my browser", quick)
        self.assertIn("never reads or types a password", t.lower())
        g = (ROOT / "trigami" / "ui" / "help" / "getting-started.md").read_text(encoding="utf-8")
        self.assertIn("Set up my browser", g)


class BasaltVisionProbeTests(unittest.TestCase):
    """Basalt's /props has no `modalities`; /v1/models carries `architecture.input_modalities` and /health `images` (read from a live
    Basalt on DEVBOX, 2026-11-06). The probe says yes or no only when the server says so."""
    PROPS = {"default_generation_settings": {"n_ctx": 65536, "params": {}}, "model_alias": "qwen3.8-flash-next", "total_slots": 1}

    def probe(self, routes):
        from trigami import tuning

        def fake_get(client, url, headers):
            for path, body in routes.items():
                if url.endswith(path):
                    return body
            return None
        with mock.patch.object(tuning, "_get", fake_get):
            return tuning.probe_llamacpp(None, "http://127.0.0.1:8090", {})

    def models(self, mods, ident="qwen3.8-flash-next"):
        return {"data": [{"id": ident, "architecture": {"input_modalities": mods, "output_modalities": ["text"]}}]}

    def test_basalt_models_list_says_the_model_reads_images(self):
        self.assertIs(self.probe({"/props": self.PROPS, "/v1/models": self.models(["text", "image"])}).vision, True)

    def test_a_text_only_list_is_a_no(self):
        self.assertIs(self.probe({"/props": self.PROPS, "/v1/models": self.models(["text"])}).vision, False)

    def test_health_images_flag_is_used_for_basalt_when_models_is_silent(self):
        r = {"/props": self.PROPS, "/health": {"service": "basalt", "images": True}}
        self.assertIs(self.probe(r).vision, True)
        r["/health"] = {"service": "other", "images": True}          # only Basalt's own health answer counts
        self.assertIsNone(self.probe(r).vision)

    def test_silence_stays_unknown_and_llamacpp_modalities_still_win(self):
        self.assertIsNone(self.probe({"/props": self.PROPS}).vision)
        self.assertIsNone(self.probe({"/props": self.PROPS, "/v1/models": {"data": [{"id": "a"}, {"id": "b"}]}}).vision)
        two = {"data": [{"id": "a", "architecture": {"input_modalities": ["text", "image"]}}, {"id": "b", "architecture": {"input_modalities": ["text"]}}]}
        self.assertIsNone(self.probe({"/props": self.PROPS, "/v1/models": two}).vision)         # several models, none is the served alias
        props = {**self.PROPS, "modalities": {"vision": False}}
        self.assertIs(self.probe({"/props": props, "/v1/models": self.models(["text", "image"])}).vision, False)


if __name__ == "__main__":
    unittest.main()
