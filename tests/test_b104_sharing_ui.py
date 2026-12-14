"""Build 104 (W4): the QuantLink and PC sync routes, the installer page and the help pages. quantlink and pcsync are stubbed here
(they are other workers' modules); no network, no window."""
import json
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from trigami.ui import api, sharing_api
from trigami.ui.store import ApiError

ROOT = Path(__file__).resolve().parent.parent


class Req:
    def __init__(self, body=None, query=None):
        self.body, self.query = body, query or {}


class App:
    home = "H"


def fake_quantlink(share=None, shown=False, region="off", sent=None):
    st = {"share": share, "shown": shown}
    m = types.ModuleType("trigami.quantlink")
    m.calls = []
    m.consent_state = lambda home: {"quantlink_share": st["share"], "quantlink_region_default": region}
    m.needs_notice = lambda home: not st["shown"]
    def mark(home):
        m.calls.append("shown")
        st.update(shown=True)
    m.mark_notice_shown = mark
    m.set_share = lambda home, on, how: (m.calls.append(("share", on, how)), st.update(share="on" if on else "off"))
    m.sent = lambda home: list(sent or [])
    m.delete_sent = lambda home: {"deleted": 3}
    return m


class QuantLinkRoutes(unittest.TestCase):
    def patch(self, m):
        p = mock.patch.dict(sys.modules, {"trigami.quantlink": m})
        p.start()
        self.addCleanup(p.stop)
        import trigami
        q = mock.patch.object(trigami, "quantlink", m, create=True)
        q.start()
        self.addCleanup(q.stop)

    def test_notice_never_enables_sharing(self):
        m = fake_quantlink(region="on"); self.patch(m)
        code, out = sharing_api.post_notice(App, Req({}))
        self.assertEqual((code, out["share"], out["needs_notice"]), (200, None, False))
        self.assertEqual(m.calls, ["shown"])

    def test_notice_leaves_undecided_off(self):
        m = fake_quantlink(region="off"); self.patch(m)
        _, out = sharing_api.post_notice(App, Req({}))
        self.assertIsNone(out["share"])

    def test_notice_keeps_an_earlier_choice(self):
        m = fake_quantlink(share="off", region="on"); self.patch(m)
        _, out = sharing_api.post_notice(App, Req({}))
        self.assertEqual(out["share"], "off")
        self.assertNotIn(("share", True, "notice"), m.calls)

    def test_get_does_not_mark_the_notice(self):
        m = fake_quantlink(); self.patch(m)
        _, out = sharing_api.get_quantlink(App, Req())
        self.assertTrue(out["needs_notice"])
        self.assertEqual(m.calls, [])
        self.assertIn("coming to Pro", out["coming"])

    def test_switch_off_and_on(self):
        m = fake_quantlink(share="on", shown=True); self.patch(m)
        _, out = sharing_api.put_quantlink(App, Req({"share": False}))
        self.assertEqual(out["share"], "off")
        with self.assertRaises(ApiError):
            sharing_api.put_quantlink(App, Req({"share": "yes"}))

    def test_switching_off_never_marks_the_notice_first(self):
        """Review L2: mark_notice_shown would save share=on for an undecided person outside the EU before the off lands."""
        m = fake_quantlink(share=None, region="on"); self.patch(m)
        sharing_api.put_quantlink(App, Req({"share": False}))
        self.assertEqual(m.calls, [("share", False, "settings")])

    def test_sent_list_is_clipped_and_newest_first(self):
        rows = [{"problem": "p%d" % i, "fix": "x" * 5000} for i in range(80)]
        m = fake_quantlink(sent=rows[::-1]); self.patch(m)
        _, out = sharing_api.get_quantlink(App, Req())
        self.assertEqual(out["count"], 80)
        self.assertEqual(len(out["sent"]), sharing_api.SENT_LIMIT)
        self.assertEqual(out["sent"][0]["problem"], "p79")
        self.assertLessEqual(len(out["sent"][0]["fix"]), 400)
        self.assertEqual(out["sent"][-1]["problem"], "p30")

    def test_sent_rows_with_a_tag_list_are_clipped(self):
        """The sent log stores tags as a list since the H2 fix; the route must keep clipping every item of it."""
        rows = [{"problem": "p", "fix": "f", "tags": ["python"] + ["t" * 900] * 30}]
        m = fake_quantlink(sent=rows[::-1]); self.patch(m)
        _, out = sharing_api.get_quantlink(App, Req())
        tags = out["sent"][0]["tags"]
        self.assertEqual(len(tags), 20)
        self.assertTrue(all(len(t) <= 400 for t in tags))

    def test_manual_review_is_host_only(self):
        with mock.patch("trigami.ui.localaccess.physically_remote", return_value=True):
            with self.assertRaises(ApiError) as cm:
                sharing_api.post_review(App, Req({}))
        self.assertEqual(cm.exception.status, 403)

    def test_trusted_home_device_cannot_change_sharing_or_read_history(self):
        from trigami.ui import localaccess
        table = []
        api.load_plugin_routes(("sharing_api",), table)
        checked = 0
        with (mock.patch.object(localaccess, "physically_remote", return_value=True),
              mock.patch.object(localaccess, "switch_on", return_value=True),
              mock.patch.object(localaccess.console_link, "request_on_home_network", return_value=True),
              mock.patch.object(localaccess, "_default_audit"),
              mock.patch.object(sharing_api, "_ql") as client):
            for method, path, handler, _ in table:
                if not path.pattern.startswith("/api/quantlink"):
                    continue
                req = Req({"share": True} if method == "PUT" else {})
                req.path = path.pattern
                with (self.subTest(method=method, path=req.path),
                      mock.patch.object(localaccess.console_link, "request_method", return_value=method),
                      self.assertRaises(ApiError) as error):
                    handler(App, req)
                self.assertEqual(error.exception.status, 403)
                checked += 1
            client.assert_not_called()
        self.assertEqual(checked, 5)

    def test_manual_review_accepts_only_selection_indices(self):
        m = fake_quantlink()
        m.BATCH = 10
        m.share_pending_sync = mock.Mock(return_value={"sent": 1})
        self.patch(m)
        with mock.patch("trigami.ui.localaccess.physically_remote", return_value=False):
            with self.assertRaises(ApiError):
                sharing_api.post_review(App, Req({"lessons": ["arbitrary text"]}))
            _, reply = sharing_api.post_review(App, Req({"digest": "a"*64, "selected": [0]}))
            self.assertEqual(reply["sent"], 1)
            m.share_pending_sync.assert_called_once_with(App.home, approval="a"*64, selected=[0])

    def test_delete(self):
        m = fake_quantlink(share="on", shown=True); self.patch(m)
        _, out = sharing_api.post_delete(App, Req({}))
        self.assertEqual(out["deleted"], 3)

    def test_delete_failure_is_a_plain_error(self):
        m = fake_quantlink(); m.delete_sent = mock.Mock(side_effect=OSError("boom")); self.patch(m)
        with self.assertRaises(ApiError) as cm:
            sharing_api.post_delete(App, Req({}))
        self.assertEqual(cm.exception.status, 502)
        self.assertNotIn("boom", cm.exception.message)

    def test_missing_module_reads_as_not_available(self):
        with mock.patch.object(sharing_api, "_ql", return_value=None):
            _, out = sharing_api.get_quantlink(App, Req())
            self.assertFalse(out["available"])
            self.assertFalse(out["needs_notice"])
            with self.assertRaises(ApiError):
                sharing_api.put_quantlink(App, Req({"share": True}))


class PcSyncRoutes(unittest.TestCase):
    def stub(self):
        s = types.ModuleType("pcsync")
        s.calls = []
        s.status = lambda home: {"folder": "D:/x", "line": "Last sync ok"}
        s.set_folder = lambda home, p: s.calls.append(("folder", p))
        s.sync_now = lambda home: s.calls.append("sync")
        s.disable = lambda home: s.calls.append("off")
        return s

    def test_free_gets_the_pro_line_and_no_writes(self):
        s = self.stub()
        with mock.patch.object(sharing_api, "_sync", return_value=s), mock.patch.object(sharing_api, "_pro", return_value=False):
            _, out = sharing_api.get_pcsync(App, Req())
            self.assertFalse(out["pro"])
            self.assertIn("Pro", out["line"])
            for fn, body in ((sharing_api.post_folder, {"path": "D:/x"}), (sharing_api.post_sync, {}), (sharing_api.delete_pcsync, None)):
                with self.assertRaises(ApiError) as cm:
                    fn(App, Req(body))
                self.assertEqual(cm.exception.status, 403)
            self.assertEqual(s.calls, [])

    def test_pro_paths(self):
        s = self.stub()
        with mock.patch.object(sharing_api, "_sync", return_value=s), mock.patch.object(sharing_api, "_pro", return_value=True):
            _, out = sharing_api.get_pcsync(App, Req())
            self.assertTrue(out["pro"])
            sharing_api.post_folder(App, Req({"path": " D:/x "}))
            sharing_api.post_sync(App, Req({}))
            sharing_api.delete_pcsync(App, Req())
            self.assertEqual(s.calls, [("folder", "D:/x"), "sync", "off"])
            for bad in ({}, {"path": ""}, {"path": "a\x00b"}, {"path": 5}):
                with self.assertRaises(ApiError):
                    sharing_api.post_folder(App, Req(bad))


class Wiring(unittest.TestCase):
    def test_routes_are_registered_local_only(self):
        self.assertIn("sharing_api", api.PLUGIN_MODULES)
        table = []
        api.load_plugin_routes(("sharing_api",), table)
        paths = {(r[0], r[1].pattern) for r in table}
        for want in (("GET", "/api/quantlink"), ("PUT", "/api/quantlink"), ("POST", "/api/quantlink/notice"), ("POST", "/api/quantlink/delete"), ("POST", "/api/quantlink/review"),
                     ("GET", "/api/pcsync"), ("POST", "/api/pcsync/folder"), ("POST", "/api/pcsync/sync"), ("DELETE", "/api/pcsync")):
            self.assertIn(want, paths)

    def test_installer_page(self):
        s = (ROOT / "packaging" / "trigami.iss").read_text(encoding="utf-8")
        self.assertIn("QuantLinkPage.Values[0] := False", s)
        self.assertIn('"explicit_opt_in": true', s)
        self.assertIn("installer-choices.json", s)
        self.assertIn("if WizardSilent then Exit;", s)

    def test_ui_text_and_help_pages(self):
        js = (ROOT / "trigami/ui/static/app.js").read_text(encoding="utf-8")
        for t in ("Share my solutions with QuantLink", "Delete what I sent", "Stop sharing", "What was sent",
                  "QuantLink lessons are coming to Pro; sharing now helps build the library.",
                  "Sharing is off until you choose Yes."):
            self.assertIn(t, js)
        slugs = {e["slug"] for e in json.loads((ROOT / "trigami/ui/help/index.json").read_text(encoding="utf-8"))}
        for slug in ("quantlink", "pc-sync"):
            self.assertIn(slug, slugs)
            self.assertTrue((ROOT / "trigami/ui/help" / f"{slug}.md").is_file())
        self.assertTrue((ROOT / "docs/guide/quantlink-sharing.md").is_file())
        self.assertTrue((ROOT / "docs/guide/pc-sync.md").is_file())


if __name__ == "__main__":
    unittest.main()
