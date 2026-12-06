"""Open core (2.0): the public harness runs cleanly as Free without the private Pro package (trigami_pro), and with it the Pro
features work as before. "Without" is forced with tests/_pro.hidden() (the import fails and trigami.pro_hook finds nothing),
never assumed. A fresh interpreter also imports the GUI, the browser and the admin helper with the package blocked."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from trigami import adminhelper, licensing, pro_hook
from trigami import browser as B
from trigami.ui import console_link
from trigami.ui.store import ApiError

from ._pro import HAVE_PRO, hidden, needs_pro
from .test_build36_browsing import PLAIN, Base
from .ui_harness import GuiCase

ROOT = Path(__file__).resolve().parents[1]


class FakeDeps(adminhelper.Deps):
    """Nothing real: no service, no prompt, no pipe."""

    def __init__(self):
        super().__init__(run=lambda argv, t: (1, ""), read_text=lambda p: None, program_files=lambda: "C:/PF",
                         source_exe=lambda: None, elevate=mock.Mock(return_value=(True, 0, "")),
                         pipe=mock.Mock(return_value=("OK 0", "")), packaged=lambda: False, is_file=lambda p: False)


# ---- Free: the package is hidden ------------------------------------------------------------------------------------------
class FreeUnits(unittest.TestCase):
    def setUp(self):
        cm = hidden()
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        p = mock.patch.object(licensing, "allows", lambda feature: True)  # even a license that says yes cannot turn Pro on
        p.start()
        self.addCleanup(p.stop)

    def test_the_hook_finds_nothing(self):
        self.assertFalse(pro_hook.available())
        self.assertIsNone(pro_hook.module("browse_full"))
        with self.assertRaises(ImportError):
            import trigami_pro  # noqa: F401

    def test_admin_helper_install_and_requests_say_pro_and_touch_nothing(self):
        deps = FakeDeps()
        ok, why = adminhelper.install(deps)
        self.assertFalse(ok)
        self.assertRegex(why, "Pro feature|Trigami Pro")
        deps.elevate.assert_not_called()
        r = adminhelper.request(adminhelper.ALLOWED_IDS[0], deps)
        self.assertFalse(r.ok)
        self.assertTrue(r.unreachable)  # stack.py then falls back to the normal install card
        deps.pipe.assert_not_called()
        self.assertFalse(adminhelper.usable_for(adminhelper.ALLOWED_IDS[0], deps))
        self.assertFalse(adminhelper.parse_reply("OK 0").ok)
        self.assertEqual(adminhelper._pipe_exchange("INSTALL x y", 1.0, 1)[0], "")
        self.assertFalse(adminhelper.pro_available())

    def test_admin_helper_removal_still_works_on_free(self):
        ok, msg = adminhelper.remove(FakeDeps())  # no program in this fake: a plain answer, never "Pro"
        self.assertFalse(ok)
        self.assertNotIn("Pro", msg)

    def test_no_pairing_code_is_made_or_accepted(self):
        app = mock.Mock()
        codes = console_link.codes(app)
        self.assertFalse(codes.consume("anything"))
        self.assertEqual(codes.remaining(), 0)
        with self.assertRaises(ApiError) as e:
            console_link.start_pairing(app)
        self.assertEqual(e.exception.status, 403)
        self.assertRegex(console_link.blocked_reason(app), "Pro feature|Trigami Pro")
        with self.assertRaises(AttributeError):
            console_link.PairingCodes  # noqa: B018

    def test_the_real_browser_refuses_the_full_actions(self):
        b = B.Browser.__new__(B.Browser)
        for call in (lambda: b.click_tag("c1", "s"), lambda: b.fill_tag("f1", "x", "s"), lambda: b.submit_tag("c1", "s"),
                     lambda: b.download("https://x.example.com/a", Path("."), 1)):
            with self.assertRaises(B.BrowserError) as e:
                call()
            self.assertRegex(str(e.exception), "Pro feature|Trigami Pro")


class FreeBrowseTool(Base):
    def setUp(self):
        super().setUp()
        cm = hidden()
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)

    def test_full_actions_are_not_offered_and_refuse_plainly(self):
        tb = self.toolbox("full")
        enum = tb.specs["browse"].parameters["properties"]["action"]["enum"]
        self.assertEqual(sorted(enum), sorted(B.LOOK_ACTIONS))
        self.assertNotIn("control", tb.specs["browse"].parameters["properties"])
        self.open(tb, PLAIN)  # reading still works
        for args in ({"action": "fill", "field": 1, "text": "a@b.c"}, {"action": "click", "control": 1},
                     {"action": "submit", "control": 1}, {"action": "download", "url": PLAIN + "f.txt"}, {"action": "login"}):
            out = tb.browser.browse(args)
            self.assertTrue(out.startswith("error: Full web browsing is a Pro feature"), out)
        self.assertEqual(self.made[0][2].did, [])  # nothing was clicked, typed, sent or saved
        self.assertTrue(tb.browser._fill({"action": "fill", "field": 1, "text": "x"}).startswith("error: Full web browsing"))


class FreeGui(GuiCase):
    def setUp(self):
        cm = hidden()
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        super().setUp()

    def test_routes_answer_cleanly(self):
        st, _h, body = self.c.request("GET", "/api/adminhelper")
        self.assertEqual(st, 200, body)
        self.assertFalse(body["pro"])
        self.assertFalse(body["available"])
        self.assertRegex(body["pro_message"], "Pro feature|Trigami Pro")
        st, _h, body = self.c.request("POST", "/api/adminhelper/install", {"confirmed": True})
        self.assertEqual(st, 403, body)
        self.assertRegex(body["error"], "Pro feature|Trigami Pro")
        st, _h, body = self.c.request("GET", "/api/phone/console")
        self.assertEqual(st, 200, body)
        self.assertFalse(body["pro"])
        self.assertRegex(body["blocked"], "Pro feature|Trigami Pro")
        self.assertEqual(body["pairing_seconds"], 0)
        st, _h, body = self.c.request("POST", "/api/phone/console/pair", {})
        self.assertIn(st, (403, 409), body)
        self.assertRegex(body["error"], "Pro feature|Trigami Pro")
        self.assertEqual(self.c.request("DELETE", "/api/phone/console/pair")[0], 200)
        self.assertEqual(self.c.request("GET", "/api/catalog/state")[0], 200)  # skill and lesson packs stay free

    def test_another_computer_is_free_and_the_phone_console_is_refused(self):
        fwd = {"X-Forwarded-For": "100.64.9.9"}
        with mock.patch.object(licensing, "allows", lambda feature: False):  # the installed license manager says no without the package
            st, _h, body = self.c.request("GET", "/api/state", headers=fwd)
            self.assertEqual(st, 200, body)  # opening Trigami from another computer is Free (2.0.0 build 103)
            st, _h, body = self.c.request("POST", "/api/phone/console/pair", {}, headers=fwd)
            self.assertEqual(st, 403, body)
            self.assertRegex(body["error"], "Pro feature|Trigami Pro")
        self.assertEqual(self.c.request("GET", "/api/state")[0], 200)  # this computer's own window is never affected


class FreeFreshInterpreter(unittest.TestCase):
    def test_public_modules_import_and_answer_with_the_package_blocked(self):
        code = (
            "import sys, json\n"
            "sys.modules['trigami_pro'] = None\n"
            "from trigami import adminhelper, browser, pro_hook\n"
            "from trigami.ui import api, server, console_link, adminhelper_api, catalog_api, ext_api, phone_api\n"
            "assert not pro_hook.available()\n"
            "out = {'install': adminhelper.install()[1], 'codes': console_link.codes(None).consume('x'),\n"
            "       'pro_in_modules': [m for m in sys.modules if m.startswith('trigami_pro.')]}\n"
            "print(json.dumps(out))\n")
        env = {k: v for k, v in __import__("os").environ.items() if k != "PYTHONPATH"}
        done = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        out = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertRegex(out["install"], "Pro feature|Trigami Pro")
        self.assertFalse(out["codes"])
        self.assertEqual(out["pro_in_modules"], [])


# ---- Pro: the package is present ------------------------------------------------------------------------------------------
@needs_pro
class ProPresent(Base):
    def test_the_hook_finds_the_package(self):
        self.assertTrue(HAVE_PRO)
        self.assertTrue(pro_hook.available())
        self.assertIsNotNone(pro_hook.module("browse_full"))
        self.assertIsNotNone(pro_hook.module("console"))
        self.assertIsNotNone(pro_hook.module("adminhelper"))

    def test_full_browsing_works_as_before(self):
        tb = self.toolbox("full")
        self.assertIn("fill", tb.specs["browse"].parameters["properties"]["action"]["enum"])
        self.open(tb, PLAIN)
        self.assertTrue(tb.browser.browse({"action": "fill", "field": 1, "text": "a@b.c"}).startswith("Filled in field 1"))
        out = tb.browser.browse({"action": "download", "url": PLAIN + "f.txt"})
        self.assertTrue(out.startswith("Saved downloads/"), out)
        self.assertTrue((self.root / "downloads").is_dir())

    def test_pairing_codes_are_single_use(self):
        app = mock.Mock()
        app.lock = __import__("threading").Lock()
        app._pair_codes = None
        code, _ttl = console_link.codes(app).create()
        self.assertTrue(console_link.codes(app).consume(code))
        self.assertFalse(console_link.codes(app).consume(code))
        self.assertIs(console_link.PairingCodes, pro_hook.module("console").PairingCodes)

    def test_admin_helper_request_reaches_the_pipe(self):
        deps = FakeDeps()
        sid = "S-1-5-21-1-2-3-1001"
        folder = "C:/PF/" + adminhelper.FOLDER

        def run(argv, t):
            if argv[-1] == adminhelper.SERVICE_NAME:
                return 0, "STATE : 4 RUNNING\nPID : 42\n"
            return 0, f'"me","{sid}"'
        deps.run = run
        deps.read_text = lambda p: {str(Path(folder) / "version.txt"): "1.0", str(Path(folder) / "installer-sid.txt"): sid}.get(str(Path(p)))
        deps.nonce = lambda: "0" * 32
        with mock.patch.object(licensing, "allows", lambda f: True):
            r = adminhelper.request(adminhelper.ALLOWED_IDS[0], deps)
        self.assertTrue(r.ok, r.why)
        deps.pipe.assert_called_once()
        self.assertTrue(deps.pipe.call_args[0][0].startswith("INSTALL " + adminhelper.ALLOWED_IDS[0]))


class PackagingWiresPro(unittest.TestCase):
    def test_the_nuitka_build_compiles_the_pro_package_in(self):
        sys.path.insert(0, str(ROOT / "packaging"))
        try:
            import build
        finally:
            sys.path.remove(str(ROOT / "packaging"))
        cmd = build.nuitka_command("py", "2.0.0", "1", Path("out"), "abc123", pro=True)
        self.assertIn("--include-package=trigami_pro", cmd)
        self.assertNotIn("--include-package=trigami_pro", build.nuitka_command("py", "2.0.0", "1", Path("out"), "abc123"))
        self.assertIn("--collect-all", build.pyinstaller_command("py", Path("o"), Path("w"), pro=True))
        with mock.patch.object(build, "PRIVATE", Path("Z:/nowhere")):
            self.assertIsNone(build.pro_source())
        seen = []
        with mock.patch.object(build, "pro_source", lambda private=None: None),                 mock.patch.object(build, "_build", side_effect=lambda a, qa: seen.append(a.free) or 0),                 mock.patch.object(build, "licensing_problems", lambda **kw: []),                 mock.patch.object(build.sys, "platform", "win32"):
            self.assertEqual(build.main([]), 1)  # a release build without private/trigami_pro is refused
            self.assertEqual(build.main(["--free"]), 0)  # a Free-only exe is an explicit choice
        self.assertEqual(seen, [True])
        if HAVE_PRO:
            self.assertEqual(build.pro_source(), ROOT / "private" / "trigami_pro")
            self.assertNotEqual(build.source_hash(), build.source_hash(extra=build.pro_source()))


if __name__ == "__main__":
    unittest.main()
