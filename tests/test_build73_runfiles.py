"""Build 73 (item 135): files a run made. The change walk, the strict resolver, the two routes and their headers."""
import ctypes
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from trigami import runfiles
from trigami.ui import api, runfiles_api, projectfiles_api
from trigami.ui.store import ApiError

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
PDF = b"%PDF-1.4\n%%EOF"


def make_app(ws: Path, home: Path):
    return SimpleNamespace(workspace=ws, home=home, registry_path=lambda: None)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TRIGAMI_TEST_TMP") or None)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.ws = self.base / "proj"
        self.home = self.base / "home"
        self.ws.mkdir()
        self.home.mkdir()
        self.app = make_app(self.ws, self.home)
        projectfiles_api._GUARDS.clear()

    def put(self, rel, data=b"hello"):
        p = self.ws.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def get(self, rel, inline=False):
        q = {"path": rel}
        if inline:
            q["inline"] = "1"
        return runfiles_api.get_download(self.app, api.Request("GET", "/api/files/download", q))

    def refused(self, rel):
        target, why = runfiles.resolve(self.ws, rel, projectfiles_api._guard(self.app))
        self.assertIsNone(target, f"{rel!r} should be refused")
        return why


class TestResolver(Base):
    def test_an_ordinary_file_is_accepted(self):
        self.put("sub/Essay.docx")
        target, why = runfiles.resolve(self.ws, "sub/Essay.docx", projectfiles_api._guard(self.app))
        self.assertEqual((target, why), (self.ws / "sub" / "Essay.docx", ""))

    def test_backslashes_are_read_as_slashes(self):
        self.put("sub/a.txt")
        self.assertIsNotNone(runfiles.resolve(self.ws, "sub\\a.txt")[0])

    def test_path_tricks_are_refused(self):
        self.put("a.txt")
        for rel in ["", "/a.txt", "\\a.txt", "//host/share/a.txt", "\\\\host\\share\\a.txt", "../a.txt", "sub/../a.txt", "./a.txt",
                    "C:/a.txt", "C:a.txt", str(self.ws / "a.txt"), "a.txt:evil", "a.txt::$DATA", "a.txt:stream:$DATA",
                    "a.txt.", "a.txt ", " a.txt", "a.txt/", "x//a.txt", "a\x00.txt", "a\n.txt", "a<b.txt", "a?.txt", "a*.txt",
                    "x" * 400, None, 5, ["a.txt"]]:
            self.refused(rel)

    def test_device_names_are_refused(self):
        for name in ["CON", "nul", "AUX.txt", "prn.docx", "COM1", "com9.txt", "LPT1", "lpt9.pdf", "CONIN$", "sub/NUL.txt", "con.txt.txt"]:
            self.refused(name)

    def test_a_folder_is_not_a_file(self):
        (self.ws / "folder").mkdir()
        self.assertEqual(self.refused("folder"), "that is not a file")
        self.refused("missing.txt")

    def test_secrets_and_private_folders_are_refused(self):
        for rel in [".env", ".env.local", "key.pem", "a/b/server.key", "id_rsa", "id_rsa.pub", "id_rsa_old", "id_ed25519", "cert.pfx", "vault.kdbx",
                    ".npmrc", ".netrc", ".git-credentials", "secrets.json", "credentials.json", "my-token.txt", "password.txt", "api_key.yaml",
                    ".git/config", ".trigami/state.json", "sub/.trigami/x.txt", ".ssh/known_hosts", "terraform.tfstate", "models.toml", "config.toml"]:
            self.put(rel)
            self.refused(rel)

    def test_a_report_with_a_secret_word_in_its_name_is_fine(self):
        self.put("Password_Security_Essay.docx")
        self.assertIsNotNone(runfiles.resolve(self.ws, "Password_Security_Essay.docx")[0])

    def test_trigamis_own_folders_are_refused(self):
        guard_home = self.ws / "hidden-home"
        guard_home.mkdir()
        app = make_app(self.ws, guard_home)
        projectfiles_api._GUARDS.clear()
        (guard_home / "gui.json").write_text("{}")
        target, why = runfiles.resolve(self.ws, "hidden-home/gui.json", projectfiles_api._guard(app))
        self.assertIsNone(target, why)

    def test_a_file_symlink_is_refused(self):
        outside = self.base / "outside.txt"
        outside.write_text("secret")
        link = self.ws / "link.txt"
        try:
            os.symlink(outside, link)
        except OSError:
            self.skipTest("symlinks are not allowed here")
        self.assertIn("link", self.refused("link.txt"))

    def test_a_junction_on_the_way_is_refused(self):
        if os.name != "nt":
            self.skipTest("junctions are Windows only")
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "a.txt").write_text("outside")
        link = self.ws / "jn"
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True, text=True)
        if done.returncode != 0:
            self.skipTest("could not make a junction: " + done.stderr)
        self.addCleanup(lambda: os.path.isdir(link) and os.rmdir(link))  # removes the junction only, never the target
        self.assertTrue((link / "a.txt").exists())
        self.assertIn("link", self.refused("jn/a.txt"))
        with self.assertRaises(ApiError) as cm:
            self.get("jn/a.txt")
        self.assertEqual(cm.exception.status, 404)

    def test_a_short_name_is_not_the_same_path(self):
        if os.name != "nt":
            self.skipTest("short names are Windows only")
        self.put("A Long Folder Name/Some Long File Name.txt")
        buf = ctypes.create_unicode_buffer(400)
        ctypes.windll.kernel32.GetShortPathNameW(str(self.ws / "A Long Folder Name" / "Some Long File Name.txt"), buf, 400)
        short = Path(buf.value)
        tail = short.parts[-2:] if buf.value else ()
        if not tail or not any("~" in p for p in tail):
            self.skipTest("short names are off on this drive")
        rel = "/".join(tail)  # the workspace's own path may itself be short, so only the last two parts are compared
        self.assertEqual(self.refused(rel), "that path leads somewhere else")

    def test_case_tricks_do_not_matter_but_only_real_files_are_found(self):
        self.put("Doc.txt")
        self.assertIsNotNone(runfiles.resolve(self.ws, "Doc.txt")[0])
        self.refused("Doc.txt.bak")


class TestRoutes(Base):
    def test_the_routes_are_registered_and_open_to_a_signed_in_remote(self):
        self.assertIn("/api/files/download", api.ROUTE_PATHS_FOR_TESTS)
        self.assertIn("/api/files/list", api.ROUTE_PATHS_FOR_TESTS)
        handlers = {p.pattern: fn for _m, p, fn, _n in api.ROUTES}
        self.assertIs(handlers["/api/files/download"], runfiles_api.get_download)  # not wrapped by the local-only check
        self.assertIs(handlers["/api/files/list"], runfiles_api.get_list)

    def test_a_download_has_the_right_headers(self):
        self.put("AI_Dangers_Essay.docx", b"PK\x03\x04docx")
        r = self.get("AI_Dangers_Essay.docx")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.data, b"PK\x03\x04docx")
        self.assertEqual(r.ctype, "application/octet-stream")
        self.assertEqual(r.extra["X-Content-Type-Options"], "nosniff")
        self.assertEqual(r.extra["Content-Disposition"],
                         "attachment; filename=\"AI_Dangers_Essay.docx\"; filename*=UTF-8''AI_Dangers_Essay.docx")
        self.assertNotIn("Content-Type", r.extra)
        self.assertNotIn("Content-Security-Policy", r.extra)

    def test_a_download_name_with_odd_letters_is_encoded(self):
        name = "R\u00e9sum\u00e9 \u00fc';x.txt"
        self.put(name)
        r = self.get(name)
        d = r.extra["Content-Disposition"]
        self.assertIn('filename="R_sum_ ___x.txt"', d)
        self.assertIn("filename*=UTF-8''R%C3%A9sum%C3%A9%20%C3%BC%27%3Bx.txt", d)
        d.encode("ascii")

    def test_a_pdf_and_a_picture_open_in_the_tab(self):
        self.put("e.pdf", PDF)
        self.put("p.png", PNG)
        r = self.get("e.pdf", inline=True)
        self.assertEqual(r.ctype, "application/pdf")
        self.assertTrue(r.extra["Content-Disposition"].startswith("inline;"))
        self.assertEqual(r.extra["Content-Security-Policy"], "sandbox")
        self.assertEqual(r.extra["X-Content-Type-Options"], "nosniff")
        r = self.get("p.png", inline=True)
        self.assertEqual(r.ctype, "image/png")
        self.assertEqual(r.extra["Content-Security-Policy"], "sandbox")

    def test_inline_off_means_a_download_even_for_a_pdf(self):
        self.put("e.pdf", PDF)
        r = self.get("e.pdf")
        self.assertEqual(r.ctype, "application/octet-stream")
        self.assertTrue(r.extra["Content-Disposition"].startswith("attachment;"))

    def test_html_svg_and_scripts_are_never_inline(self):
        for name, data in [("a.html", b"<script>alert(1)</script>"), ("a.htm", b"<b>x"), ("a.svg", b"<svg onload=alert(1)>"),
                           ("a.js", b"alert(1)"), ("a.xml", b"<x/>"), ("a.txt", b"hi"), ("a.mhtml", b"x"), ("a.xhtml", b"<x/>")]:
            self.put(name, data)
            r = self.get(name, inline=True)
            self.assertEqual(r.ctype, "application/octet-stream", name)
            self.assertTrue(r.extra["Content-Disposition"].startswith("attachment;"), name)
            self.assertNotIn("Content-Security-Policy", r.extra)

    def test_a_disguised_file_is_not_shown_inline(self):
        self.put("fake.pdf", b"<html><script>alert(1)</script>")
        self.put("fake.png", b"<svg onload=alert(1)>")
        self.assertEqual(self.get("fake.pdf", inline=True).ctype, "application/octet-stream")
        self.assertEqual(self.get("fake.png", inline=True).ctype, "application/octet-stream")

    def test_a_refusal_is_a_plain_404(self):
        self.put(".env", b"KEY=1")
        for rel in [".env", "../x", "nope.txt", "C:/Windows/win.ini"]:
            with self.assertRaises(ApiError) as cm:
                self.get(rel)
            self.assertEqual((cm.exception.status, cm.exception.message), (404, "not found"))
        with self.assertRaises(ApiError) as cm:
            runfiles_api.get_download(self.app, api.Request("GET", "/api/files/download", {}))
        self.assertEqual(cm.exception.status, 400)

    def test_the_size_cap_gives_a_clear_message(self):
        self.put("big.bin", b"x" * 2000)
        with self.assertRaises(runfiles.RunFileError) as cm:
            runfiles.read(self.ws / "big.bin", cap=1000)
        self.assertEqual(cm.exception.status, 413)
        self.assertIn("too big", cm.exception.message)

    def test_the_route_applies_the_cap(self):
        self.put("big.bin", b"x" * 2000)
        real = runfiles.open_download
        with mock.patch.object(runfiles, "open_download", lambda p, **k: real(p, cap=1000, **k)):
            with self.assertRaises(ApiError) as cm:
                self.get("big.bin")
        self.assertEqual(cm.exception.status, 413)
        self.assertIn("larger than", cm.exception.message)

    def test_a_file_that_grows_past_the_cap_is_cut_off(self):
        p = self.put("grow.bin", b"x" * 900)

        class Grow:
            def __init__(self, f): self.f = f
            def __enter__(self): return self
            def __exit__(self, *a): return self.f.__exit__(*a)
            def fileno(self): return self.f.fileno()
            def read(self, n):
                self.f.close()
                return b"x" * n  # more than the cap, whatever the first look said
        real_open = open
        with mock.patch("trigami.runfiles.open", lambda *a, **k: Grow(real_open(*a, **k)), create=True):
            with self.assertRaises(runfiles.RunFileError) as cm:
                runfiles.read(p, cap=1000)
        self.assertEqual(cm.exception.status, 413)

    def test_downloads_are_audited(self):
        self.put("a.txt", b"12345")
        seen = []
        with mock.patch("trigami.audit.AuditLog.record", lambda self, tool, args, **kw: seen.append((tool, args, kw)) or True):
            self.get("a.txt")
            with self.assertRaises(ApiError):
                self.get(".env")
        self.assertEqual(seen[0][0], "file_download")
        self.assertEqual(seen[0][1], {"path": "a.txt", "bytes": 5})
        self.assertEqual(seen[0][2]["verdict"], "allow")
        self.assertEqual(seen[1][2]["verdict"], "deny")

    def test_the_list_is_newest_first_and_leaves_out_what_would_be_refused(self):
        old = self.put("old.txt")
        os.utime(old, (1_000_000_000, 1_000_000_000))
        self.put("new.pdf", PDF)
        self.put(".env")
        self.put("node_modules/x/y.js")
        self.put(".trigami/z.txt")
        code, body = runfiles_api.get_list(self.app, api.Request("GET", "/api/files/list"))
        self.assertEqual(code, 200)
        self.assertEqual([r["path"] for r in body["items"]], ["new.pdf", "old.txt"])
        self.assertEqual(body["root"], str(self.ws))
        self.assertTrue(body["items"][0]["open"])
        self.assertFalse(body["items"][1]["open"])
        self.assertEqual(set(body["items"][0]), {"path", "name", "size", "mtime", "open"})
        json.dumps(body)


class TestChangeWalk(Base):
    def start(self):
        before = runfiles.snapshot(self.ws)
        return before, time.time_ns()

    def test_created_and_modified_files_are_reported_and_untouched_ones_are_not(self):
        keep = self.put("keep.txt", b"same")
        edit = self.put("edit.txt", b"one")
        old = time.time() - 3600
        os.utime(keep, (old, old))
        os.utime(edit, (old, old))
        before, t0 = self.start()
        self.put("AI_Dangers_Essay.docx", b"PK")
        self.put("sub/AI_Dangers_Essay.pdf", PDF)
        edit.write_bytes(b"two!")
        got = runfiles.changed(self.ws, before, t0)
        self.assertEqual(sorted(r["path"] for r in got["items"]), ["AI_Dangers_Essay.docx", "edit.txt", "sub/AI_Dangers_Essay.pdf"])
        self.assertEqual(got["more"], 0)
        self.assertTrue(got["complete"])
        self.assertEqual(got["root"], str(self.ws))
        pdf = next(r for r in got["items"] if r["path"].endswith(".pdf"))
        self.assertTrue(pdf["open"])
        self.assertEqual(pdf["size"], len(PDF))

    def test_skipped_folders_and_refused_files_are_not_reported(self):
        before, t0 = self.start()
        for rel in ["node_modules/a.js", ".git/x", "__pycache__/a.pyc", ".venv/a.py", ".trigami/pages/p.png", ".env", "id_rsa", "ok.txt"]:
            self.put(rel)
        got = runfiles.changed(self.ws, before, t0)
        self.assertEqual([r["path"] for r in got["items"]], ["ok.txt"])

    def test_newest_first_and_rows_are_capped_with_a_count(self):
        before, t0 = self.start()
        for i in range(8):
            p = self.put(f"f{i}.txt")
            os.utime(p, (time.time() + i, time.time() + i))
        got = runfiles.changed(self.ws, before, t0, limit=5)
        self.assertEqual([r["path"] for r in got["items"]], ["f7.txt", "f6.txt", "f5.txt", "f4.txt", "f3.txt"])
        self.assertEqual(got["more"], 3)

    def test_the_file_limit_is_respected_and_old_files_are_not_reported_as_new(self):
        old = time.time() - 7200
        for i in range(12):
            p = self.put(f"old{i:02d}.txt")
            os.utime(p, (old, old))
        with mock.patch.object(runfiles.evidence, "SNAPSHOT_FILE_LIMIT", 5):
            before = runfiles.snapshot(self.ws)
            self.assertFalse(before[1])
            self.assertEqual(len(before[0]), 5)
            t0 = time.time_ns()
            self.put("made.txt")
            got = runfiles.changed(self.ws, before, t0)
        names = [r["path"] for r in got["items"]]
        self.assertNotIn("old11.txt", names)  # seen only at the end, but not modified during the run
        self.assertFalse(got["complete"])

    def test_the_depth_and_folder_limits_hold(self):
        p = self.ws
        for i in range(6):
            p = p / f"d{i}"
        p.mkdir(parents=True)
        (p / "deep.txt").write_text("x")
        with mock.patch.object(runfiles.evidence, "SNAPSHOT_DEPTH_LIMIT", 2):
            snap, complete = runfiles.snapshot(self.ws)
        self.assertNotIn("d0/d1/d2/d3/d4/d5/deep.txt", snap)
        self.assertFalse(complete)
        with mock.patch.object(runfiles.evidence, "SNAPSHOT_FOLDER_LIMIT", 2):
            self.assertFalse(runfiles.snapshot(self.ws)[1])

    def test_the_documented_bounds(self):
        self.assertEqual((runfiles.FILE_LIMIT, runfiles.FOLDER_LIMIT), (5000, 2000))
        self.assertTrue({".trigami", ".git", "node_modules", "__pycache__", ".venv"} <= set(runfiles.SKIP_DIRS))

    def test_what_the_write_tools_wrote_is_added(self):
        before, t0 = self.start()
        agent = SimpleNamespace(_written={("report.md", "h", False), (str(self.ws / "abs.md"), "h", False), ("../outside.md", "h", False)},
                                gate=SimpleNamespace(written={"gate.md"}))
        for n in ("report.md", "abs.md", "gate.md"):
            self.put(n)
        (self.base / "outside.md").write_text("x")
        got = runfiles.changed(self.ws, before, t0, runfiles.written_by_tools(agent))
        self.assertEqual(sorted(r["path"] for r in got["items"]), ["abs.md", "gate.md", "report.md"])

    def test_a_missing_start_snapshot_still_reports_files_made_during_the_run(self):
        t0 = time.time_ns()
        self.put("made.txt")
        got = runfiles.changed(self.ws, None, t0)
        self.assertEqual([r["path"] for r in got["items"]], ["made.txt"])
        self.assertFalse(got["complete"])

    def test_links_inside_the_project_are_not_followed_by_the_walk(self):
        outside = self.base / "out"
        outside.mkdir()
        (outside / "x.txt").write_text("x")
        if os.name == "nt":
            done = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.ws / "jn"), str(outside)], capture_output=True, text=True)
            if done.returncode != 0:
                self.skipTest("no junction")
            self.addCleanup(lambda: os.path.isdir(self.ws / "jn") and os.rmdir(self.ws / "jn"))
        else:
            os.symlink(outside, self.ws / "jn")
        snap, _ = runfiles.snapshot(self.ws)
        self.assertEqual([k for k in snap if k.startswith("jn")], [])


class TestRunnerHook(Base):
    def test_files_end_returns_the_summary_block_or_none(self):
        from trigami.ui.runner import Runner
        r = Runner.__new__(Runner)
        r.app = self.app
        before, t0 = r._files_start(self.ws)
        self.assertGreater(t0, 0)
        self.put("done.pdf", PDF)
        got = r._files_end(self.ws, before, t0, SimpleNamespace(_written=set(), gate=None))
        self.assertEqual([x["path"] for x in got["items"]], ["done.pdf"])
        json.dumps(got)
        self.assertIsNone(r._files_end(self.ws, before, 0, None))
        before2, t2 = r._files_start(self.ws)
        self.assertIsNone(r._files_end(self.ws, before2, t2, None))  # nothing new: no block

    def test_a_broken_walk_never_breaks_the_run_end(self):
        from trigami.ui.runner import Runner
        r = Runner.__new__(Runner)
        r.app = self.app
        with mock.patch.object(runfiles, "snapshot", side_effect=RuntimeError("boom")):
            self.assertEqual(r._files_start(self.ws), (None, 0))
            self.assertIsNone(r._files_end(self.ws, None, 5, None))


class TestPage(unittest.TestCase):
    def test_the_page_loads_the_script_and_the_server_serves_it(self):
        from trigami.ui.server import STATIC_FILES
        static = Path(runfiles_api.__file__).parent / "static"
        self.assertIn("runfiles.js", STATIC_FILES)
        self.assertTrue((static / "runfiles.js").is_file())
        index = (static / "index.html").read_text(encoding="utf-8")
        self.assertIn('src="/runfiles.js"', index)
        self.assertIn('id="btn-files"', index)
        self.assertIn("window.TrigamiRunFiles.node(p.files, S.fileDelta)", (static / "app.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
