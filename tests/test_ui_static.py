"""Static checks for the GUI front end (trigami/ui/static and trigami/ui/help).

No browser needed: these guard the security rules (no inline script, no HTML sinks outside
help.js), the offline-asset rules and the file inventory. Stdlib only.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from importlib import resources

UI = resources.files("trigami").joinpath("ui")
STATIC = UI.joinpath("static")
HELP = UI.joinpath("help")

# innerHTML and friends may appear nowhere in the UI except the help renderer.
FORBIDDEN = [
    r"\binnerHTML\b", r"\bouterHTML\b", r"\binsertAdjacentHTML\b", r"\bdocument\s*\.\s*write(ln)?\b",
    r"\beval\s*\(", r"\bnew\s+Function\b", r"\bsetTimeout\s*\(\s*['\"`]", r"\bsetInterval\s*\(\s*['\"`]",
    r"\bsrcdoc\b", r"setAttribute\s*\(\s*['\"]style['\"]",
]
HTML_SINK_EXEMPT = {"help.js"}

PALETTE = {
    "--bg": "#0b1020", "--accent": "#8396ff", "--teal": "#4fe3d0", "--alarm": "#c8202b",
}


def text(res) -> str:
    return res.read_text(encoding="utf-8")


class _Refs(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []
        self.inline_scripts = 0
        self.handlers: list[str] = []
        self.style_attrs = 0
        self.metas: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            if a.get("src"):
                self.refs.append(a["src"])
            else:
                self.inline_scripts += 1
        elif tag == "link" and a.get("href"):
            self.refs.append(a["href"])
        elif tag in ("img", "source") and a.get("src"):
            self.refs.append(a["src"])
        elif tag == "meta" and a.get("name"):
            self.metas[a["name"]] = a.get("content", "")
        for k in a:
            if k.startswith("on"):
                self.handlers.append(k)
            if k == "style":
                self.style_attrs += 1

    def handle_data(self, data):
        pass


def _parse_index() -> _Refs:
    p = _Refs()
    p.feed(text(STATIC.joinpath("index.html")))
    return p


class IndexHtmlTests(unittest.TestCase):
    def test_referenced_files_exist(self):
        refs = _parse_index().refs
        self.assertTrue(refs)
        for ref in refs:
            self.assertTrue(ref.startswith("/"), ref)
            self.assertNotIn("//", ref[1:], ref)
            self.assertFalse(ref.startswith(("http:", "https:", "//")), ref)
            node = STATIC
            for part in ref.lstrip("/").split("/"):
                node = node.joinpath(part)
            self.assertTrue(node.is_file(), f"missing {ref}")

    def test_token_placeholder(self):
        p = _parse_index()
        self.assertEqual(p.metas.get("sh-token"), "{{TOKEN}}")
        self.assertEqual(text(STATIC.joinpath("index.html")).count("{{TOKEN}}"), 1)

    def test_no_inline_script_handlers_or_style(self):
        p = _parse_index()
        self.assertEqual(p.inline_scripts, 0)
        self.assertEqual(p.handlers, [])
        self.assertEqual(p.style_attrs, 0)
        self.assertNotIn("<style", text(STATIC.joinpath("index.html")).lower())

    def test_no_external_urls_in_assets(self):
        for name in ("index.html", "app.css"):
            body = text(STATIC.joinpath(name))
            for m in re.finditer(r"https?://[^\s\"')]+", body):
                self.assertTrue(m.group(0).startswith("http://www.w3.org/"), f"{name} references {m.group(0)}")
        for name in ("app.js", "help.js"):
            body = text(STATIC.joinpath(name))
            self.assertNotIn("127.0.0.1:8080", body)
            self.assertIsNone(re.search(r"fetch\s*\(\s*['\"]https?:", body))

    def test_only_served_static_routes(self):
        allowed = {"index.html", "app.js", "app.css", "help.js", "markdown.js", "rig.js", "basalt.js", "admin.js", "adminhelper.js", "eyes.js", "usage.js", "welcome.js", "meters.js", "ctxbreakdown.js", "projtokens.js", "wake.js", "pause.js", "activity.js", "topsearch.js", "notifyui.js", "machinesetup.js", "wisdom.js", "skillsui.js", "tripwire.js", "update.js", "diag.js", "offers.js", "schedule.js", "undo.js", "voice.js", "vault.js", "desktop.js", "graph.js", "office.js", "catalog.js", "projectfiles.js", "runfiles.js", "shelf.js", "copy.js", "fonts", "trigami.ico",
                   "logo-mark-32.png", "logo-mark-64.png", "logo-mark-128.png", "logo-mark-256.png",
                   "manifest.webmanifest", "sw.js", "logo-mark-192.png", "logo-mark-512.png", "notify.html", "notify.js", "notify.css",
                   "firstrun.js", "firstrun.css"}
        found = {c.name for c in STATIC.iterdir() if c.name != "__pycache__"}
        self.assertTrue(found <= allowed, f"unexpected static entries: {found - allowed}")


class ForbiddenApiTests(unittest.TestCase):
    def test_no_html_sinks_or_eval(self):
        checked = 0
        for f in STATIC.iterdir():
            if not f.name.endswith((".js", ".html", ".css")):
                continue
            checked += 1
            body = text(f)
            for pat in FORBIDDEN:
                if f.name in HTML_SINK_EXEMPT and pat in FORBIDDEN[:3]:
                    continue
                self.assertIsNone(re.search(pat, body), f"{f.name} matches {pat}")
        self.assertGreaterEqual(checked, 4)

    def test_only_app_js_and_help_js(self):
        js = sorted(f.name for f in STATIC.iterdir() if f.name.endswith(".js"))
        self.assertEqual(js, sorted(["activity.js", "admin.js", "adminhelper.js", "app.js", "basalt.js", "catalog.js", "copy.js", "ctxbreakdown.js", "desktop.js", "diag.js", "eyes.js", "firstrun.js", "graph.js", "office.js", "help.js", "machinesetup.js", "markdown.js", "meters.js", "notify.js", "notifyui.js", "offers.js", "pause.js", "projectfiles.js", "projtokens.js", "rig.js", "runfiles.js", "schedule.js", "shelf.js", "skillsui.js", "sw.js", "topsearch.js", "tripwire.js", "undo.js", "update.js", "usage.js", "vault.js", "voice.js", "wake.js", "welcome.js", "wisdom.js"]))

    def test_token_header_sent_on_writes(self):
        body = text(STATIC.joinpath("app.js"))
        self.assertIn("X-Trigami-Token", body)
        self.assertIn("EventSource", body)

    def test_js_parses(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        for name in ("activity.js", "admin.js", "adminhelper.js", "app.js", "basalt.js", "ctxbreakdown.js", "projtokens.js", "eyes.js", "firstrun.js", "help.js", "machinesetup.js", "markdown.js", "meters.js", "notifyui.js", "pause.js", "rig.js", "topsearch.js", "usage.js", "welcome.js", "wisdom.js", "skillsui.js"):
            with tempfile.TemporaryDirectory() as td:
                path = f"{td}/{name}"
                with open(path, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(text(STATIC.joinpath(name)))
                r = subprocess.run([node, "--check", path], capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, f"{name}: {r.stderr}")


class CssTests(unittest.TestCase):
    def test_both_themes_and_palette(self):
        css = text(STATIC.joinpath("app.css"))
        self.assertIn("light-dark(", css)
        self.assertIn('[data-theme="dark"]', css)
        self.assertIn('[data-theme="light"]', css)
        for var, value in PALETTE.items():
            m = re.search(re.escape(var) + r"\s*:([^;]+);", css)
            self.assertIsNotNone(m, var)
            self.assertIn(value, m.group(1).lower(), var)
        for var in ("--surface", "--text", "--muted", "--coral", "--line", "--on-accent", "--grad", "--radius", "--s4"):
            self.assertIn(var + ":", css)

    def test_motion_and_phone_rules(self):
        css = text(STATIC.joinpath("app.css"))
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("max-width: 720px", css)

    def test_red_is_banner_and_braveheart_marker_only(self):
        css = text(STATIC.joinpath("app.css"))
        uses = [m.start() for m in re.finditer(r"var\(--alarm\)|var\(--on-alarm\)", css)]
        self.assertTrue(uses)
        for pos in uses:
            start = css.rfind("}", 0, pos) + 1
            selector = css[start:css.find("{", start)]
            self.assertTrue(".banner" in selector or ".bh-" in selector, selector)  # the banner and the Braveheart marker

    def test_no_external_font_or_import(self):
        css = text(STATIC.joinpath("app.css"))
        self.assertNotIn("@import", css)
        for m in re.finditer(r"url\(([^)]+)\)", css):
            u = m.group(1).strip("\"'")
            self.assertTrue(u.startswith(("/fonts/", "data:")), u)


class FontTests(unittest.TestCase):
    def test_fonts_listed_in_notice(self):
        fonts = STATIC.joinpath("fonts")
        notice = text(fonts.joinpath("NOTICE.md"))
        woffs = [f.name for f in fonts.iterdir() if f.name.endswith(".woff2")]
        self.assertTrue(woffs)
        for name in woffs:
            self.assertIn(name, notice)
            data = fonts.joinpath(name).read_bytes()
            self.assertEqual(data[:4], b"wOF2", name)
            import hashlib
            self.assertIn(hashlib.sha256(data).hexdigest(), notice, name)
        self.assertIn("SIL OPEN FONT LICENSE", notice.upper())
        self.assertIn("github.com/rsms/inter", notice)
        self.assertIn("github.com/JetBrains/JetBrainsMono", notice)

    def test_css_fonts_exist(self):
        css = text(STATIC.joinpath("app.css"))
        for m in re.finditer(r'url\("/fonts/([^"]+)"\)', css):
            self.assertTrue(STATIC.joinpath("fonts").joinpath(m.group(1)).is_file(), m.group(1))


class HelpTests(unittest.TestCase):
    def test_index_matches_files(self):
        index = json.loads(text(HELP.joinpath("index.json")))
        slugs = [p["slug"] for p in index]
        self.assertEqual(len(slugs), len(set(slugs)))
        for page in index:
            self.assertEqual(set(page), {"slug", "title", "order"})
            self.assertTrue(HELP.joinpath(page["slug"] + ".md").is_file(), page["slug"])
        on_disk = {f.name[:-3] for f in HELP.iterdir() if f.name.endswith(".md")}
        self.assertEqual(on_disk, set(slugs))
        for required in ("getting-started", "models", "safety", "shortcuts", "troubleshooting"):
            self.assertIn(required, slugs)

    def test_pages_are_plain_markdown_and_american(self):
        british = re.compile(r"\b(colour|behaviour|organis|cancell|favourite|licence|centre|grey|travell)", re.I)
        for f in HELP.iterdir():
            if not f.name.endswith(".md"):
                continue
            body = text(f)
            self.assertTrue(body.startswith("# "), f.name)
            self.assertNotIn("<", body.replace("<=", ""), f.name)
            self.assertIsNone(british.search(body), f.name)

    def test_safety_page_covers_braveheart(self):
        body = text(HELP.joinpath("safety.md")).lower()
        for word in ("braveheart", "rw", "ro", "profile", "risk"):
            self.assertIn(word, body)


if __name__ == "__main__":
    unittest.main()


class SafetySaveReadsEveryFieldTests(unittest.TestCase):
    """Settings > Safety: the Save button must read every control the tab draws (a control that is drawn but not read
    would look saved and silently keep its old value)."""

    def test_save_reads_every_safety_control(self):
        js = STATIC.joinpath("app.js").read_text(encoding="utf-8")
        start = js.index("function secSafety(")
        end = js.index("/* ---- advanced ---- */")
        body = js[start:end]
        save_at = body.index('save.addEventListener("click"')
        save = body[save_at:body.index('return h("div", { cls: "row" }, save, msg)')]
        drawn = re.findall(r"var (\w+) = (?:selectField|switchRow)\(", body)
        drawn = [n for n in drawn if n != "r"]  # "r" is the loop variable of the Risky switches, read as autos[k]
        drawn += ["ckMin", "privWords", "browseCap"]  # plain inputs made with h()
        self.assertGreaterEqual(len(drawn), 12, drawn)
        missing = [name for name in sorted(set(drawn)) if not re.search(r"\b" + name + r"\.(control|value)\b", save)]
        self.assertEqual(missing, [], "controls drawn in Settings > Safety but not read by Save")
        self.assertIn("autos[k].checked", save, "the Risky switches are read too")
        for key in ("profile", "shell", "web", "sandbox", "sandbox_network", "web_methods", "local_network",
                    "ask_on_folder_change", "private_mode", "job_checkins", "job_checkin_minutes", "remote_allow_auto",
                    "private_words", "auto_allow", "browse_level", "browse_engine", "browse_page_cap"):
            self.assertIn("next." + key, save, key)
