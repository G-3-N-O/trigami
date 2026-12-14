"""The public export (docs/release/make_public_export.py): private material stays out, and nothing personal is left in it.

It builds the export of the working tree into a temp folder (no commit, no remote, no network), then checks it twice:
the script's own leftover scan must find nothing, and an independent scan here (its own patterns, written with split
words so this file does not trip the scan it runs) must find nothing outside a short, explicit allowlist.
In the public export itself the script is absent, so this module skips there.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "docs" / "release" / "make_public_export.py"

# Split so the words below never appear whole in this file.
OWNER = "Sa" + "m"
SURNAME = "Gen" + "ovese"
LABS = ["SAND" + "BOX2?", "QUAN" + "TUM(-SERVER|-L)?", "Sa" + "mBook", "RS" + "90"]
LABS_ANY_CASE = ["sand" + "box2", "quan" + "tum"]
QUANT_ACCOUNT = "qu" + "ant"

PATTERNS = {
    "owner name": r"\b" + OWNER + r"\b|" + SURNAME,
    "lab machine name": r"\b(" + "|".join(LABS) + r")\b|(?i:\b(" + "|".join(LABS_ANY_CASE) + r")\b)",
    "quant account path": r"Users[\x5c/]+" + QUANT_ACCOUNT + r"\b|\x5c+" + QUANT_ACCOUNT + r"\b",
    "test agent name": r"(?<![A-Za-z_])" + QUANT_ACCOUNT + r"'s\b|\b(on|for|to) " + QUANT_ACCOUNT + r"\b",
    "private address": r"\b(10[.]\d{1,3}[.]\d{1,3}[.]\d{1,3}|192[.]168[.]\d{1,3}[.]\d{1,3}|172[.](1[6-9]|2\d|3[01])[.]\d{1,3}[.]\d{1,3})\b",
    "home path": r"[A-Za-z]:[\x5c/]+Users[\x5c/]+(?!(?i:you|user|alex|public|default|name|username|me|x|u|a|test|dana|someone|pat|n|kim|golden|trigami-ro)\b|[%<${*])[A-Za-z0-9_]",
}
TEXT_EXT = {".md", ".py", ".js", ".mjs", ".json", ".toml", ".txt", ".ps1", ".iss", ".css", ".html", ".svg", ".cfg", ".yml", ".yaml", ".jsonl", ""}

# (path, regex the line must match, why). Anything else that matches is a failure.
ALLOW = [
    ("LICENSE", r"^Copyright \(c\) 2026 G3NO SYSTEMS, LLC$", "the copyright holder line is the publisher company"),
]
EXCLUDED_PATHS = [
    "HANDOFF_FOR_CHATGPT.md", "DASHBOARD_PREVIEW.html", "tests/_scratch66", ".venv",
    "tools/compare_ql_local.py", "tools/compare_replays_local.py", "tools/check_dashboard_flow.py",
    "docs/NEXT_BUILD.md", "docs/plans", "docs/designs", "docs/research", "docs/matrix", "docs/measurements", "docs/builds",
    "bench", "docs/release", "supabase", "tools/licensing", "packaging/lab", "packaging/clean_pc", "ARCHITECTURE.md",
    "tests/golden/commands/audit_private.jsonl", "tests/test_licensing_functions.py", "tests/test_scoreboard_extend.py",
    "tests/js/licensing.test.mjs", "tests/js/make_vectors.mjs", "tests/js/memstore.mjs",
]


def _load_script():
    spec = importlib.util.spec_from_file_location("make_public_export_t", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(SCRIPT.exists() and (ROOT / ".git").exists(), "needs the repository (the export script is not part of the public tree)")
class PublicExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="trigami-export-")
        cls.out = Path(cls._tmp.name) / "export"
        cls.proc = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(ROOT), "--worktree", "--out", str(cls.out)],
                                  capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        cls.mod = _load_script()

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_the_export_is_built_and_the_scripts_own_scan_is_clean(self):
        self.assertTrue((self.out / "trigami").is_dir(), self.proc.stdout[-1500:] + self.proc.stderr[-1500:])
        self.assertTrue((self.out / "README.md").is_file())
        self.assertIn("0 line(s) matched", self.proc.stdout, self.proc.stdout[-3000:])
        self.assertEqual(self.proc.returncode, 0, self.proc.stdout[-3000:] + self.proc.stderr[-1000:])

    def test_private_folders_and_files_are_not_in_the_export(self):
        for rel in EXCLUDED_PATHS:
            self.assertFalse((self.out / rel).exists(), rel + " must not be exported")
        # Derived from the script's own EXCLUDE so it cannot drift: every single-file entry is absent, and no exported file matches any pattern.
        for pat in self.mod.EXCLUDE:
            if not any(c in pat for c in "*?["):
                self.assertFalse((self.out / pat).exists(), pat + " is in EXCLUDE and must not be exported")
        for rel in ("tests/js/make_vectors.mjs", "tests/js/memstore.mjs", "tests/js/licensing.test.mjs"):
            self.assertFalse((self.out / rel).exists(), rel + " must not be exported")
        leaked = [p.relative_to(self.out).as_posix() for p in self.out.rglob("*")
                  if p.is_file() and ".git" not in p.relative_to(self.out).parts
                  and self.mod.excluded(p.relative_to(self.out).as_posix(), False)]
        self.assertEqual(leaked, [], "files matching the script's EXCLUDE are in the export")
        self.assertEqual(sorted(p.name for p in (self.out / "tests").glob("real_*.py")), [], "tests/real_*.py need real machines")
        self.assertFalse((self.out / "tests" / "golden" / "commands" / "audit_private.jsonl").exists())

    def test_nothing_personal_is_left_outside_the_allowlist(self):
        allowed_addresses = self.mod.ALLOWED_ADDRESSES
        hits = []
        for p in sorted(self.out.rglob("*")):
            if not p.is_file() or ".git" in p.relative_to(self.out).parts or p.suffix.lower() not in TEXT_EXT:
                continue
            rel = p.relative_to(self.out).as_posix()
            try:
                lines = p.read_text(encoding="utf-8").splitlines()
            except (UnicodeDecodeError, OSError):
                continue
            for n, line in enumerate(lines, 1):
                for label, pat in PATTERNS.items():
                    ms = list(re.finditer(pat, line))
                    if not ms:
                        continue
                    if label == "private address" and all(m.group(0) in allowed_addresses for m in ms):
                        continue
                    if any(rel == path and re.search(rx, line.strip()) for path, rx, _why in ALLOW):
                        continue
                    hits.append("%s:%d [%s] %s" % (rel, n, label, line.strip()[:100]))
        self.assertEqual(hits, [], "personal or lab text left in the public export:\n" + "\n".join(hits[:40]))

    def test_the_allowlist_is_only_the_license_line(self):
        self.assertEqual([a[0] for a in ALLOW], ["LICENSE"])
        self.assertEqual([a[0] for a in self.mod.ALLOWLIST], ["LICENSE"])


if __name__ == "__main__":
    unittest.main()
