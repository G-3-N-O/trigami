"""Build 65 (1.12.0), worker D: the Skills routes, the Skills tab, /skill, Save as skill and the help page.

Local versus remote is the same test the Wisdom edit routes use: a request from this computer's own screen is local; the tests make
the server look remote with a LAN bind address (as the build 62 and 64 tests do). The test key comes from tests/conftest.py. A fake
phone stands in; no real phone or model is used."""
import base64
import io
import json
import re
import threading
import unittest
import zipfile
from pathlib import Path

from trigami.remote.store import write_wisdom_setting
from trigami.skills import SkillStore

from .test_remote_setup import FakePhone
from .ui_harness import GuiCase, OPENAI_PATH, oa_text, wait_for
from ._pro import needs_pro

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "trigami" / "ui" / "static"
HELP = ROOT / "trigami" / "ui" / "help"
BODY = "When to use: the log folder grows large.\n\nSteps\n1. Open the log folder.\n2. Move the old files into an archive folder.\n\nHow to check: the folder is smaller.\n"
SKILL_MD = '---\nname: {name}\ndescription: "{desc}"\n---\n\n' + BODY


def make_zip(files: dict, name="imp-skill") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, text in files.items():
            zf.writestr(rel, text)
    return buf.getvalue()


def text_zip(name="imp-skill") -> bytes:
    return make_zip({"SKILL.md": SKILL_MD.format(name=name, desc="Rotate the log folder")})


class Base(GuiCase):
    def setUp(self):
        super().setUp()
        self.inst.app._phone = FakePhone()

    def remote(self):
        self.inst.app.bind_host = "0.0.0.0"
        self.addCleanup(setattr, self.inst.app, "bind_host", "127.0.0.1")

    def local(self):
        self.inst.app.bind_host = "127.0.0.1"

    def store(self):
        return SkillStore(self.home)

    def post(self, path, body=None):
        st, _h, out = self.c.post(path, body)
        return st, out

    def get(self, path):
        st, _h, out = self.c.get(path)
        return st, out

    def text_skill(self, name="rotate-logs", local=True):
        ok, why = self.store().add_user(name, "Rotate the log folder", BODY, "logs", local=local)
        self.assertTrue(ok, why)
        return name

    def code_skill(self, name="runs-a-script", local=True):
        ok, why = self.store().add_user(name, "Runs a helper", BODY, "", files={"scripts/run.py": "print('hi')\n"}, local=local)
        self.assertTrue(ok, why)
        return name

    def imported_text_skill(self, name="imp-skill"):
        d = self.dir / "imp"
        d.mkdir(exist_ok=True)
        (d / "SKILL.md").write_text(SKILL_MD.format(name=name, desc="Rotate the log folder"), encoding="utf-8")
        ok, why, got = self.store().import_path(d)
        self.assertTrue(ok, why)
        return got

    def status(self, name):
        return self.store().get(name)["status"]

    def audit_lines(self):
        p = self.home / "audit.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


# ---- reading --------------------------------------------------------------------------------------------------------------
class ReadTests(Base):
    def test_list_and_open_show_the_live_marks(self):
        self.text_skill()
        self.code_skill()
        st, out = self.get("/api/skills")
        self.assertEqual(st, 200, out)
        by = {x["name"]: x for x in out["skills"]}
        self.assertFalse(by["rotate-logs"]["has_code"])
        self.assertTrue(by["runs-a-script"]["has_code"])
        self.assertTrue(by["runs-a-script"]["has_scripts"] or by["runs-a-script"]["has_commands"])
        self.assertEqual(by["rotate-logs"]["status"], "verified")
        self.assertEqual(by["runs-a-script"]["status"], "pending")  # scripts always wait for the Approve click
        for x in out["skills"]:
            self.assertNotIn("approval", x)
        st, d = self.get("/api/skills/runs-a-script")
        self.assertEqual(st, 200, d)
        self.assertIn("scripts/run.py", [f["path"] for f in d["files"]])
        self.assertIn("approve only after reading", d["note"])
        self.assertTrue(d["hash"])
        self.assertIn("Steps", d["body"])

    def test_unknown_skill_is_404_and_file_paths_are_checked(self):
        self.text_skill()
        self.assertEqual(self.get("/api/skills/nope")[0], 404)
        self.assertEqual(self.get("/api/skills/rotate-logs/file?path=SKILL.md")[0], 200)
        for bad in ("../../audit.jsonl", "..%2F..%2Faudit.jsonl", "C:/Windows/win.ini", "/etc/passwd", "scripts/../../x", "nothere.md"):
            self.assertNotEqual(self.get("/api/skills/rotate-logs/file?path=" + bad)[0], 200, bad)

    def test_file_text_is_json_plain_text_that_the_page_sets_with_textcontent(self):
        evil = '<script>alert(1)</script><img src=x onerror=alert(2)>'
        self.text_skill()
        folder = self.home / "lessons" / "skills" / "rotate-logs"
        (folder / "references").mkdir()
        (folder / "references" / "a.md").write_text(evil, encoding="utf-8")
        st, h, out = self.c.get("/api/skills/rotate-logs/file?path=references/a.md")
        self.assertEqual(st, 200, out)
        self.assertIn("application/json", h.get("Content-Type", ""))
        self.assertEqual(out["text"], evil)  # returned as is, as data; the page never turns it into markup
        js = (STATIC / "skillsui.js").read_text(encoding="utf-8")
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "srcdoc", "DOMParser", "marked.parse", "TrigamiMarkdown", "showdown"):
            self.assertNotIn(banned, js, banned)
        self.assertIn("viewer.textContent", js)
        self.assertIn("plain text", js)


# ---- every write route: this computer versus another device -------------------------------------------------------------------
class WriteRouteTests(Base):
    @needs_pro
    def test_edit_retire_delete_pin_import_restore_undo_are_refused_from_another_device(self):
        name = self.text_skill()
        self.remote()
        calls = [("edit", {"name": name, "body": "x " * 20}), ("retire", {"name": name}), ("delete", {"name": name, "confirm": True}),
                 ("pin", {"name": name, "on": True}), ("import", {"zip_b64": base64.b64encode(text_zip()).decode()}),
                 ("import", {"path": str(self.dir)}), ("restore", {"name": name}), ("undo", {"id": 1})]
        for verb, body in calls:
            st, out = self.post(f"/api/skills/{verb}", body)
            self.assertEqual(st, 403, (verb, out))
        s = self.store().get(name)
        self.assertEqual((s["status"], s["pinned"]), ("verified", False))
        self.assertIsNone(self.store().get("imp-skill"))
        self.assertEqual(sum(1 for a in self.audit_lines() if a["verdict"] == "deny" and a["tool"].startswith("mcp_skill_")), 7 + 1)

    def test_the_same_calls_work_on_this_computer(self):
        name = self.text_skill()
        self.assertEqual(self.post("/api/skills/pin", {"name": name, "on": True})[0], 200)
        self.assertTrue(self.store().get(name)["pinned"])
        self.assertEqual(self.post("/api/skills/pin", {"name": name, "on": "yes"})[0], 400)
        st, out = self.post("/api/skills/edit", {"name": name, "body": BODY + "\n3. Check the disk.\n", "description": "Rotate the logs"})
        self.assertEqual(st, 200, out)
        self.assertTrue(out["verified"])  # a local edit of a text-only skill is signed again
        self.assertEqual(self.post("/api/skills/retire", {"name": name})[0], 200)
        self.assertEqual(self.status(name), "retired")
        ch = self.get("/api/skills/changes")[1]["changes"]
        self.assertEqual(ch[0]["kind"], "retire")
        self.assertEqual(self.post("/api/skills/undo", {"id": ch[0]["id"]})[0], 200)
        self.assertEqual(self.status(name), "verified")
        self.assertEqual(self.post("/api/skills/undo", {"id": ch[0]["id"]})[0], 404)
        self.assertEqual(self.post("/api/skills/undo", {"id": "1"})[0], 400)
        self.assertEqual(self.post("/api/skills/delete", {"name": name})[0], 400)  # needs confirm: true
        self.assertEqual(self.post("/api/skills/delete", {"name": name, "confirm": True})[0], 200)
        self.assertIsNone(self.store().get(name))
        self.assertFalse((self.home / "lessons" / "skills" / name).exists())
        self.assertEqual(self.post("/api/skills/retire", {"name": name})[0], 404)

    def test_restore_brings_an_archived_skill_back(self):
        name = self.text_skill()
        self.assertTrue(self.store().archive(name, "test")[0])
        self.assertEqual(self.get("/api/skills")[1]["skills"], [])
        self.assertEqual([x["name"] for x in self.get("/api/skills?archived=1")[1]["skills"]], [name])
        self.assertEqual(self.post("/api/skills/restore", {"name": name})[0], 200)
        self.assertEqual(self.status(name), "verified")
        self.assertEqual(self.post("/api/skills/restore", {"name": name})[0], 400)

    def test_bad_names_and_bodies(self):
        for body in ({}, {"name": 5}, {"name": "../x"}, {"name": "a b"}, {"name": ""}):
            self.assertEqual(self.post("/api/skills/retire", body)[0], 400, body)
        self.assertEqual(self.post("/api/skills/edit", {"name": "nothere", "body": "x"})[0], 400)
        self.assertEqual(self.post("/api/skills/edit", {"name": "nothere"})[0], 400)

    @needs_pro
    def test_add_is_verified_here_and_waits_from_another_device(self):
        st, out = self.post("/api/skills/add", {"name": "Local-One", "description": "Rotate the log folder", "body": BODY})
        self.assertEqual(st, 200, out)
        self.assertTrue(out["verified"] and not out["pending"])
        self.assertEqual(self.status("local-one"), "verified")
        self.remote()
        st, out = self.post("/api/skills/add", {"name": "remote-one", "description": "Rotate the log folder", "body": BODY})
        self.assertEqual(st, 200, out)
        self.assertTrue(out["pending"] and not out["verified"])
        self.assertEqual(self.status("remote-one"), "pending")
        self.assertIn("waiting", out["message"])

    def test_add_validation_and_a_code_skill_from_this_screen_still_waits(self):
        for body in ({}, {"name": "x"}, {"name": "ok-name", "description": "d", "body": 4}, {"name": "A B", "description": "d", "body": BODY},
                     {"name": "ok-name", "description": "d", "body": "x" * 30000}, {"text": "no colon here"}, {"text": "name: only the first line"}):
            self.assertEqual(self.post("/api/skills/add", body)[0], 400, body)
        st, out = self.post("/api/skills/add", {"name": "has-code", "description": "Has a block", "body": "Steps\n```\nrm -rf build\n```\n"})
        self.assertEqual(st, 200, out)
        self.assertTrue(out["pending"])  # commands need the explicit Approve click
        self.assertEqual(self.post("/api/skills/add", {"name": "has-code", "description": "again", "body": BODY})[0], 400)  # exists

    def test_the_command_text_form_splits_name_description_and_steps(self):
        st, out = self.post("/api/skills/add", {"text": "Tidy-Logs: Rotate the log folder\n1. Open it.\n2. Move old files.\n"})
        self.assertEqual(st, 200, out)
        x = self.store().get("tidy-logs")
        self.assertEqual(x["description"], "Rotate the log folder")
        self.assertEqual(x["status"], "verified")
        self.assertIn("Move old files", self.store().read_file("tidy-logs", "SKILL.md"))


# ---- approval ---------------------------------------------------------------------------------------------------------------
class ApproveTests(Base):
    def hash(self, name):
        return self.get(f"/api/skills/{name}")[1]["hash"]

    def allow(self):
        write_wisdom_setting(self.home, True)

    def answer_when_pending(self, approve=True, by="phone"):
        out = {}

        def go():
            payload = wait_for(lambda: next(iter(self.inst.app.broker.pending_payloads()), None))
            out["payload"] = payload
            self.inst.app.broker.answer(payload["id"], approve, by=by)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t, out

    def test_local_approval_of_a_text_skill_and_of_a_code_skill(self):
        a = self.text_skill("waits-text", local=False)
        b = self.code_skill("waits-code", local=False)
        self.assertEqual(self.post("/api/skills/approve", {"name": a, "hash": self.hash(a)})[0], 200)
        self.assertEqual(self.post("/api/skills/approve", {"name": b, "hash": self.hash(b)})[0], 200)  # at this computer, after reading
        self.assertEqual((self.status(a), self.status(b)), ("verified", "verified"))
        self.assertEqual(self.store().get(b)["approved_how"], "local")
        self.assertEqual(self.post("/api/skills/approve", {"name": "nothere"})[0], 404)

    def test_a_stale_hash_is_refused(self):
        a = self.text_skill("waits-text", local=False)
        self.assertEqual(self.post("/api/skills/approve", {"name": a, "hash": "0" * 64})[0], 409)
        self.assertEqual(self.post("/api/skills/approve", {"name": a, "hash": "short"})[0], 400)
        self.assertEqual(self.status(a), "pending")

    @needs_pro
    def test_a_code_skill_cannot_be_approved_from_another_device_even_with_everything_on(self):
        b = self.code_skill("waits-code", local=False)
        h = self.hash(b)
        self.allow()
        self.remote()
        st, out = self.post("/api/skills/approve", {"name": b, "hash": h})
        self.assertEqual(st, 403)
        self.assertIn("Approve this at the computer Trigami runs on", out["error"])
        self.assertEqual(list(self.inst.app.broker.pending_payloads()), [])  # the phone was never even asked
        self.assertEqual(self.status(b), "pending")
        self.assertTrue(any(a["tool"] == "skill_approve" and a["verdict"] == "deny" for a in self.audit_lines()))

    def test_the_store_refuses_a_phone_approval_of_code_too(self):
        b = self.code_skill("waits-code", local=False)
        ok, why = self.store().approve(b, how="phone")
        self.assertFalse(ok)
        self.assertIn("computer", why)
        self.assertEqual(self.status(b), "pending")

    @needs_pro
    def test_an_imported_skill_cannot_be_approved_from_another_device(self):
        n = self.imported_text_skill()
        h = self.hash(n)
        self.allow()
        self.remote()
        st, out = self.post("/api/skills/approve", {"name": n, "hash": h})
        self.assertEqual(st, 403)
        self.assertIn("Approve this at the computer Trigami runs on", out["error"])
        self.assertEqual(self.status(n), "pending")
        self.local()
        self.assertEqual(self.post("/api/skills/approve", {"name": n, "hash": h})[0], 200)  # here it can be, after reading
        self.assertEqual(self.store().get(n)["approved_how"], "local")

    @needs_pro
    def test_a_text_skill_from_another_device_needs_the_setting_and_a_phone_tap(self):
        a = self.text_skill("waits-text", local=False)
        h = self.hash(a)
        self.remote()
        self.assertEqual(self.post("/api/skills/approve", {"name": a, "hash": h})[0], 403)  # setting off
        self.assertEqual(list(self.inst.app.broker.pending_payloads()), [])
        self.allow()
        self.inst.app._phone = FakePhone(active=False)
        self.assertEqual(self.post("/api/skills/approve", {"name": a, "hash": h})[0], 409)  # no phone
        self.inst.app._phone = FakePhone()
        self.assertEqual(self.post("/api/skills/approve", {"name": a})[0], 400)  # the hash the page showed is required
        self.assertEqual(self.post("/api/skills/approve", {"name": a, "hash": "0" * 64})[0], 409)
        t, seen = self.answer_when_pending(False, "phone")
        self.assertEqual(self.post("/api/skills/approve", {"name": a, "hash": h})[0], 403)  # the phone said no
        t.join(5)
        self.assertEqual(self.status(a), "pending")
        t, seen = self.answer_when_pending(True, "gui")  # an answer from a screen, not the phone, is no
        self.assertEqual(self.post("/api/skills/approve", {"name": a, "hash": h})[0], 403)
        t.join(5)
        self.assertEqual(self.status(a), "pending")
        t, seen = self.answer_when_pending(True, "phone")
        st, out = self.post("/api/skills/approve", {"name": a, "hash": h})
        t.join(5)
        self.assertEqual(st, 200, out)
        self.assertEqual(self.status(a), "verified")
        self.assertEqual(self.store().get(a)["approved_how"], "phone")
        card = seen["payload"]["args_text"]
        self.assertIn("waits-text", card)
        self.assertIn("Move the old files", card)  # the card shows the whole text the approval covers

    def test_a_skill_with_other_files_is_not_phone_approved(self):
        ok, why = self.store().add_user("two-files", "Has a notes file", BODY, "", files={"references/notes.md": "Plain notes about the folder.\n"}, local=False)
        self.assertTrue(ok, why)
        h = self.hash("two-files")
        self.allow()
        self.remote()
        st, out = self.post("/api/skills/approve", {"name": "two-files", "hash": h})
        self.assertEqual(st, 403)
        self.assertEqual(self.status("two-files"), "pending")


# ---- import and export ------------------------------------------------------------------------------------------------------
class ImportExportTests(Base):
    def incoming(self):
        d = self.home / "lessons" / "skills" / ".incoming"
        return sorted(p.name for p in d.iterdir()) if d.exists() else []

    def test_import_an_uploaded_zip_arrives_waiting_marked_imported_and_leaves_nothing_behind(self):
        st, out = self.post("/api/skills/import", {"zip_b64": base64.b64encode(text_zip()).decode()})
        self.assertEqual(st, 200, out)
        self.assertEqual(out["name"], "imp-skill")
        x = self.store().get("imp-skill")
        self.assertEqual((x["status"], x["source"], x["trust"]), ("pending", "imported", "imported"))
        self.assertEqual([n for n in self.incoming() if n.endswith(".zip")], [])
        self.assertEqual(self.incoming(), [])
        self.assertEqual(self.post("/api/skills/import", {"zip_b64": base64.b64encode(text_zip()).decode()})[0], 400)  # the name is taken
        self.assertEqual([n for n in self.incoming() if n.endswith(".zip")], [])

    def test_bad_uploads_are_refused_and_cleaned_up(self):
        for body in ({}, {"zip_b64": ""}, {"zip_b64": "not base64 !!"}, {"zip_b64": base64.b64encode(b"not a zip").decode()}, {"zip_b64": 5}, {"path": ""},
                     {"path": "https://example.com/skill.zip"}, {"path": str(self.dir / "does-not-exist")}):
            self.assertEqual(self.post("/api/skills/import", body)[0], 400, body)
        evil = make_zip({"SKILL.md": SKILL_MD.format(name="evil-one", desc="x"), "../../escape.txt": "x"})
        st, out = self.post("/api/skills/import", {"zip_b64": base64.b64encode(evil).decode()})
        self.assertEqual(st, 400, out)
        self.assertFalse((self.home / "escape.txt").exists())
        self.assertIsNone(self.store().get("evil-one"))
        self.assertEqual(self.incoming(), [])

    def test_a_zip_over_4_mb_is_refused(self):
        big = bytes(range(256)) * (4 * 1024 * 1024 // 256 + 400)
        st, out = self.post("/api/skills/import", {"zip_b64": base64.b64encode(big).decode()})  # about 5.6 MB of request, past the 1 MB general limit
        self.assertEqual(st, 400, out)
        self.assertIn("4 MB", out["error"])
        self.assertEqual(self.incoming(), [])

    def test_other_routes_still_have_the_one_megabyte_limit(self):
        st, _h, _out = self.c.post("/api/skills/pin", {"name": "x" * 1_200_000, "on": True})
        self.assertEqual(st, 413)

    def test_import_from_a_folder_path_typed_at_this_computer(self):
        d = self.dir / "typed"
        d.mkdir()
        (d / "SKILL.md").write_text(SKILL_MD.format(name="typed-skill", desc="From a folder"), encoding="utf-8")
        st, out = self.post("/api/skills/import", {"path": str(d)})
        self.assertEqual(st, 200, out)
        self.assertEqual(self.store().get("typed-skill")["source"], "imported")

    def test_export_round_trip(self):
        name = self.code_skill("round-trip", local=False)
        st, h, data = self.c.get("/api/skills/round-trip/export")
        self.assertEqual(st, 200)
        self.assertIn("zip", h.get("Content-Type", ""))
        self.assertIn("round-trip.zip", h.get("Content-Disposition", ""))
        zf = zipfile.ZipFile(io.BytesIO(data))
        self.assertEqual(zf.namelist()[0], "SKILL.md")
        self.assertEqual(sorted(zf.namelist()), ["SKILL.md", "scripts/run.py"])
        self.assertEqual(self.get("/api/skills/nope/export")[0], 404)
        self.assertTrue(self.post("/api/skills/delete", {"name": name, "confirm": True})[0] == 200)
        st, out = self.post("/api/skills/import", {"zip_b64": base64.b64encode(data).decode()})
        self.assertEqual(st, 200, out)
        x = self.store().get("runs-a-script") or self.store().get("round-trip")
        self.assertTrue(x["has_code"])
        self.assertEqual(x["status"], "pending")
        self.assertEqual(x["source"], "imported")
        self.assertEqual((self.home / "lessons" / "skills" / x["name"] / "scripts" / "run.py").read_text(), "print('hi')\n")

    @needs_pro
    def test_export_is_readable_from_another_device(self):
        name = self.text_skill()
        self.remote()
        st, _h, data = self.c.get(f"/api/skills/{name}/export")
        self.assertEqual(st, 200)
        self.assertEqual(zipfile.ZipFile(io.BytesIO(data)).namelist(), ["SKILL.md"])


# ---- the commands -------------------------------------------------------------------------------------------------------------
class CommandTests(Base):
    def test_skill_is_never_parsed_from_api_run(self):
        self.stub.queue(OPENAI_PATH, oa_text("ok"))
        self.run_task("/skill sneaky-one: A description\nStep one\nStep two")
        self.finish_run()
        self.assertIsNone(self.store().get("sneaky-one"))  # /api/run does not know /skill
        self.assertEqual(self.store().list(), [])

    def test_the_chat_box_and_the_terminal_view_intercept_it_before_the_run(self):
        app = (STATIC / "app.js").read_text(encoding="utf-8")
        i = app.index("window.TrigamiSkills.isSlash(task)")
        self.assertLess(i, app.index('withCostlyConfirm(function (conf) { return api("POST", "/api/run", conf ?', i))
        self.assertIn("return;", app[i:i + 400])
        js = (STATIC / "skillsui.js").read_text(encoding="utf-8")
        self.assertIn("/api/skills/add", js)
        self.assertNotIn("/api/run", js)
        from trigami.tui.core import COMMANDS, find_command
        self.assertIsNotNone(find_command("skill"))
        self.assertIn("skill", [c.name for c in COMMANDS])
        tui = (ROOT / "trigami" / "tui" / "app.py").read_text(encoding="utf-8")
        self.assertIn("def _cmd_skill", tui)
        body = tui[tui.index("def _cmd_skill"):tui.index("def _cmd_machines")]
        self.assertIn("/api/skills/add", body)
        self.assertNotIn("start_run", body)

    def test_the_slash_helper_in_the_page_matches_only_skill(self):
        js = (STATIC / "skillsui.js").read_text(encoding="utf-8")
        m = re.search(r"var SKILL = /(.+)/i;", js)
        self.assertIsNotNone(m)
        rx = re.compile(m.group(1).replace("\\/", "/"), re.I)
        self.assertTrue(rx.match("/skill my-one"))
        self.assertTrue(rx.match("/skill my-one: desc\nstep"))
        self.assertTrue(rx.match("/skill"))
        self.assertFalse(rx.match("/skills"))
        self.assertFalse(rx.match("/skillful"))
        self.assertFalse(rx.match("please /skill x"))


# ---- static: the tab, the files, the help ---------------------------------------------------------------------------------------
class StaticTests(Base):
    def test_the_tab_the_script_and_the_allowlist(self):
        w = (STATIC / "wisdom.js").read_text(encoding="utf-8")
        self.assertIn('["skills", "Skills"]', w)
        self.assertIn("TrigamiSkills.paint", w)
        self.assertIn("Save as skill", w)
        self.assertIn('<script src="/skillsui.js" defer></script>', (STATIC / "index.html").read_text(encoding="utf-8"))
        st, h, body = self.c.get("/skillsui.js")
        self.assertEqual(st, 200)
        self.assertIn("javascript", h.get("Content-Type", ""))

    def test_the_tab_has_every_action_and_the_notes(self):
        js = (STATIC / "skillsui.js").read_text(encoding="utf-8")
        for word in ("Contains scripts", "Contains commands", "Approve", "Edit SKILL.md", "Retire", "Delete", "Export zip", "Import a zip", "Import from path",
                     "Restore", "Undo", "Pin", "approve only after reading them", "Approve this at the computer Trigami runs on", "Really delete",
                     "/api/skills/approve", "/api/skills/edit", "/api/skills/retire", "/api/skills/delete", "/api/skills/pin", "/api/skills/import",
                     "/api/skills/restore", "/api/skills/undo", "/export", "/file?path=", "Save as skill", "never runs"):
            self.assertIn(word, js, word)

    def test_save_as_skill_passes_the_task_and_the_tools(self):
        app = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("addFeedbackBar(t.run_id, { task: t.task", app)
        self.assertIn("addFeedbackBar(p.run, liveInfo())", app)
        self.assertIn("S.runTask = String(p.task", app)

    def test_phone_width_rules_exist(self):
        css = (STATIC / "app.css").read_text(encoding="utf-8")
        for rule in (".skill-text", "overflow-wrap: anywhere", ".skill-item", ".skill-import .row input"):
            self.assertIn(rule, css)
        block = css[css.index(".skill-item, .skill-detail"):]
        self.assertIn("max-width: 100%", block)
        self.assertIn("@media (max-width: 600px)", block)

    def test_the_help_page_and_index(self):
        md = (HELP / "skills.md").read_text(encoding="utf-8")
        for word in ("never runs them", "Contains scripts", "/skill", "Save as skill", "Approve this at the computer Trigami runs on", "Import", "Export zip",
                     "14 days", "30 days", "Nothing is ever deleted", "imported", "Undo", "Restore"):
            self.assertIn(word, md, word)
        idx = json.loads((HELP / "index.json").read_text(encoding="utf-8"))
        entry = next(e for e in idx if e["slug"] == "skills")
        self.assertTrue(entry["title"])
        for banned in ("colour", "behaviour", "organis", "cancelled", "licence", "catalogue", "centre"):
            self.assertNotIn(banned, md.lower())
        st, _h, out = self.c.get("/api/help/skills")
        self.assertEqual(st, 200)
        self.assertIn(b"Skills", out)

    def test_nothing_in_the_new_page_code_is_british_or_runs_a_script(self):
        js = (STATIC / "skillsui.js").read_text(encoding="utf-8") + (ROOT / "trigami" / "ui" / "skills_api.py").read_text(encoding="utf-8")
        for banned in ("colour", "behaviour", "organis", "cancelled", "subprocess", "os.system", "Popen"):
            self.assertNotIn(banned, js)


class ParseTests(unittest.TestCase):
    def test_parse_command(self):
        from trigami.ui.skills_api import parse_command
        from trigami.ui.store import ApiError
        self.assertEqual(parse_command("Name-One: Does a thing\n1. a\n2. b"), ("name-one", "Does a thing", "1. a\n2. b"))
        self.assertEqual(parse_command("n: d: with colon\nbody")[1], "d: with colon")
        for bad in ("", "no colon\nbody", "name: desc", "name: desc\n   \n"):
            with self.assertRaises(ApiError):
                parse_command(bad)


class ToolSwitchTests(unittest.TestCase):
    def test_a_users_tool_switch_for_skill_propose_switches_the_draft_pass_off(self):
        # build 66: skill_propose is never offered to the model; the user's switch for it now turns the draft pass off
        import tempfile
        from types import SimpleNamespace
        from trigami import skills_learn
        for off, expect in (((), False), (("skill_propose",), True)):
            with tempfile.TemporaryDirectory() as td:
                run = SimpleNamespace(w=SimpleNamespace(enabled=True), private=False, caps={}, learn=None, project="")
                session = SimpleNamespace(toolbox=SimpleNamespace(specs={}), home=Path(td), tools_off=off, skills_ok=True)
                skills_learn.attach(session, run, "ui")
                self.assertNotIn("skill_propose", session.toolbox.specs)
                self.assertEqual(run.learn.pass_off, expect, off)


if __name__ == "__main__":
    unittest.main()
