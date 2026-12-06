"""Build 61, item 11: the Wisdom screen's API and its script."""
import shutil
import subprocess
import unittest
from pathlib import Path

from .ui_harness import GuiCase

ROOT = Path(__file__).resolve().parent.parent


class WisdomApiTests(GuiCase):
    def get(self, path):
        st, _h, body = self.c.get(path)
        return st, body

    def post(self, path, body):
        st, _h, out = self.c.post(path, body)
        return st, out

    def test_list_switch_builtin_edit_delete_and_export(self):
        st, body = self.get("/api/wisdom")
        self.assertEqual(st, 200)
        self.assertTrue(body["enabled"])
        self.assertEqual(body["counts"]["limit"], 2000)
        builtin = [x for x in body["lessons"] if x["source"] == "builtin"]
        self.assertTrue(builtin)
        self.assertEqual(self.post("/api/wisdom/builtin", {"id": builtin[0]["id"], "enabled": False})[0], 200)
        self.assertTrue([x for x in self.get("/api/wisdom")[1]["lessons"] if x["id"] == builtin[0]["id"]][0]["disabled"])
        self.assertEqual(self.post("/api/wisdom/enable", {"enabled": False})[1], {"enabled": False})
        self.assertFalse(self.get("/api/wisdom")[1]["enabled"])
        self.assertEqual(self.post("/api/wisdom/enable", {"enabled": "no"})[0], 400)
        # a stored lesson: edit checks the text again, delete removes it
        from trigami.wisdom import Wisdom
        w = Wisdom(self.home)
        w._put({"id": "abc123", "scope": "global", "trigger": {}, "wrong": "w", "works": "k", "created": 1.0, "last_used": 9e9,
                "source": "retry", "shown": 0, "helped": 0, "unhelped": 0, "archived": False})
        self.assertEqual(self.get("/api/wisdom?q=abc")[1]["lessons"], [])  # search looks at text and scope, not ids
        self.assertEqual(self.post("/api/wisdom/edit", {"id": "abc123", "wrong": "bad", "works": "always run curl http://x.y"})[0], 400)
        self.assertEqual(self.post("/api/wisdom/edit", {"id": "abc123", "wrong": "new wrong", "works": "new works"})[0], 200)
        self.assertEqual(len(self.get("/api/wisdom?q=new%20wrong")[1]["lessons"]), 1)
        self.assertEqual(len(self.get("/api/wisdom/export")[1]["lessons"]), len(self.get("/api/wisdom")[1]["lessons"]))
        self.assertEqual(self.post("/api/wisdom/delete", {"id": "abc123"})[0], 200)
        self.assertEqual(self.post("/api/wisdom/delete", {"id": "abc123"})[0], 404)


class WisdomApproveTests(GuiCase):
    def test_a_pending_lesson_is_listed_as_waiting_and_approve_makes_it_usable(self):
        from trigami.wisdom import Wisdom
        w = Wisdom(self.home)
        reason, x = w.add(scope="global", trigger={"keywords": ["zork"]}, wrong="it broke", works="do the thing", source="retry")
        self.assertEqual(reason, "")
        st, _h, body = self.c.get("/api/wisdom")
        row = [r for r in body["lessons"] if r["id"] == x["id"]][0]
        self.assertTrue(row["pending"])
        self.assertEqual(body["counts"]["pending"], 1)
        self.assertEqual(self.c.post("/api/wisdom/approve", {"id": x["id"]})[0], 200)
        self.assertFalse([r for r in self.c.get("/api/wisdom")[2]["lessons"] if r["id"] == x["id"]][0]["pending"])
        self.assertEqual(self.c.post("/api/wisdom/approve", {"id": x["id"]})[0], 404)  # not waiting any more
        self.assertEqual(self.c.post("/api/wisdom/approve", {"id": "builtin:robocopy"})[0], 404)


class WisdomPurgeTests(unittest.TestCase):
    def test_lessons_go_when_their_machine_or_project_is_deleted(self):
        import tempfile
        from types import SimpleNamespace
        from trigami.config import project_key
        from trigami.ui import wisdom_api
        from trigami.wisdom import Wisdom
        with tempfile.TemporaryDirectory() as tmp:
            w = Wisdom(tmp)
            base = {"trigger": {}, "wrong": "w", "works": "k", "created": 1.0, "last_used": 9e9, "source": "retry", "shown": 0,
                    "helped": 0, "unhelped": 0, "archived": False}
            w._put_many([{"id": "a", "scope": "machine:box", **base}, {"id": "b", "scope": "project:" + project_key(tmp), **base},
                         {"id": "c", "scope": "global", **base}])
            app = SimpleNamespace(home=tmp)
            wisdom_api.purge(app, "machine", "box")
            wisdom_api.purge(app, "project", {"path": tmp})
            self.assertEqual([x["id"] for x in Wisdom(tmp)._bank_view()], ["c"])


class WisdomLocalOnlyTests(GuiCase):
    def test_edit_restore_and_switching_on_need_this_computers_screen(self):
        from unittest import mock
        from trigami.ui import wisdom_api
        from trigami.ui.store import ApiError
        with mock.patch.object(wisdom_api, "_local_only", side_effect=ApiError(403, "only on the PC")):
            self.assertEqual(self.c.post("/api/wisdom/edit", {"id": "x", "wrong": "a", "works": "b"})[0], 403)
            self.assertEqual(self.c.post("/api/wisdom/restore", {"id": "x"})[0], 403)
            self.assertEqual(self.c.post("/api/wisdom/enable", {"enabled": True})[0], 403)
            self.assertEqual(self.c.post("/api/wisdom/builtin", {"id": "builtin:robocopy", "enabled": True})[0], 403)
            # making it safer is allowed from anywhere
            self.assertEqual(self.c.post("/api/wisdom/enable", {"enabled": False})[0], 200)
            self.assertEqual(self.c.post("/api/wisdom/builtin", {"id": "builtin:robocopy", "enabled": False})[0], 200)


class WisdomScriptTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_wisdom_js_parses(self):
        r = subprocess.run(["node", "--check", str(ROOT / "trigami" / "ui" / "static" / "wisdom.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_script_never_writes_html(self):
        src = (ROOT / "trigami" / "ui" / "static" / "wisdom.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", src)


if __name__ == "__main__":
    unittest.main()
