"""Build 38a: the signature audit logic (packaging/signature_audit.py) with fake signatures. No PowerShell is run
except through the injected fake runner."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("trigami_sigaudit", ROOT / "packaging" / "signature_audit.py")
sa = importlib.util.module_from_spec(_spec)
sys.modules["trigami_sigaudit"] = sa  # dataclasses look the module up by name
_spec.loader.exec_module(sa)

OURS = 'CN="G3NO SYSTEMS, LLC", O="G3NO SYSTEMS, LLC", L=Piedmont, S=South Carolina, C=US'


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.files = {}

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, label: str, data: bytes = b"MZ-data") -> tuple[str, Path]:
        p = self.dir / label.replace("/", "_")
        p.write_bytes(data)
        self.files[label] = p
        return label, p

    def sigs(self, table: dict) -> dict:
        return {os.path.normcase(str(self.files[l])): s for l, s in table.items()}

    @staticmethod
    def sha(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()


class AuditTests(Fixture):
    def test_our_files_signed_by_our_certificate_pass(self):
        files = [self.add("trigami.exe"), self.add("Trigami-Setup-1.exe")]
        sigs = self.sigs({"trigami.exe": sa.Sig("Valid", OURS), "Trigami-Setup-1.exe": sa.Sig("Valid", OURS)})
        res = sa.audit(files, sigs, [], ours={"trigami.exe", "Trigami-Setup-1.exe"})
        self.assertTrue(res.ok)
        self.assertEqual(res.expected_signer, "G3NO SYSTEMS, LLC")
        self.assertEqual(res.counts()["ours"], 2)

    def test_wrong_signer_on_our_exe_fails(self):
        files = [self.add("trigami.exe")]
        sigs = self.sigs({"trigami.exe": sa.Sig("Valid", 'CN="Somebody Else Inc", O=x')})
        res = sa.audit(files, sigs, [], ours={"trigami.exe"}, expected_signer="G3NO SYSTEMS, LLC")
        self.assertFalse(res.ok)
        self.assertIn("expected", res.failures[0].detail)

    def test_the_installer_must_match_the_exe_signer(self):
        files = [self.add("trigami.exe"), self.add("setup.exe")]
        sigs = self.sigs({"trigami.exe": sa.Sig("Valid", OURS), "setup.exe": sa.Sig("Valid", 'CN="Other"')})
        res = sa.audit(files, sigs, [], ours={"trigami.exe", "setup.exe"})
        self.assertEqual([r.label for r in res.failures], ["setup.exe"])

    def test_our_unsigned_exe_fails_unless_it_is_a_dev_build(self):
        files = [self.add("trigami.exe")]
        sigs = self.sigs({"trigami.exe": sa.Sig("NotSigned")})
        self.assertFalse(sa.audit(files, sigs, [], ours={"trigami.exe"}).ok)
        dev = sa.audit(files, sigs, [], ours={"trigami.exe"}, allow_unsigned_ours=True)
        self.assertTrue(dev.ok)
        self.assertEqual(dev.counts()["unsigned_dev"], 1)

    def test_our_tampered_exe_fails_even_in_a_dev_build(self):
        files = [self.add("trigami.exe")]
        sigs = self.sigs({"trigami.exe": sa.Sig("HashMismatch", OURS)})
        self.assertFalse(sa.audit(files, sigs, [], ours={"trigami.exe"}, allow_unsigned_ours=True).ok)

    def test_vendor_signed_third_party_file_passes(self):
        files = [self.add("tools/mingit/cmd/git.exe")]
        sigs = self.sigs({"tools/mingit/cmd/git.exe": sa.Sig("Valid", "CN=Johannes Schindelin, O=x")})
        res = sa.audit(files, sigs, [], ours=set())
        self.assertTrue(res.ok)
        self.assertEqual(res.rows[0].verdict, "vendor")
        self.assertEqual(res.rows[0].signer, "Johannes Schindelin")

    def test_unsigned_file_not_in_the_allowlist_fails(self):
        files = [self.add("tools/ripgrep/rg.exe")]
        res = sa.audit(files, self.sigs({"tools/ripgrep/rg.exe": sa.Sig("NotSigned")}), [], ours=set())
        self.assertFalse(res.ok)
        self.assertIn("not in the allowlist", res.failures[0].detail)

    def test_allowlisted_hash_passes(self):
        data = b"MZ-rg"
        files = [self.add("tools/ripgrep/rg.exe", data)]
        allow = [sa.Allow("tools/ripgrep/rg.exe", self.sha(data), "ripgrep", "unsigned upstream")]
        res = sa.audit(files, self.sigs({"tools/ripgrep/rg.exe": sa.Sig("NotSigned")}), allow, ours=set())
        self.assertTrue(res.ok)
        self.assertEqual(res.rows[0].verdict, "allowlisted")
        self.assertEqual(res.unused_allowlist, [])

    def test_allowlisted_path_with_a_changed_hash_fails(self):
        files = [self.add("tools/ripgrep/rg.exe", b"MZ-changed")]
        allow = [sa.Allow("tools/ripgrep/rg.exe", self.sha(b"MZ-original"), "ripgrep", "unsigned upstream")]
        res = sa.audit(files, self.sigs({"tools/ripgrep/rg.exe": sa.Sig("NotSigned")}), allow, ours=set())
        self.assertFalse(res.ok)
        self.assertIn("SHA-256 changed", res.failures[0].detail)

    def test_a_pattern_entry_covers_matching_paths_only_with_the_right_hash(self):
        data = b"MZ-x"
        files = [self.add("tools/mingit/usr/bin/a.exe", data), self.add("tools/other/b.exe", data)]
        allow = [sa.Allow("tools/mingit/usr/bin/*.exe", self.sha(data), "Git for Windows", "unsigned")]
        sigs = self.sigs({l: sa.Sig("NotSigned") for l in self.files})
        res = sa.audit(files, sigs, allow, ours=set())
        self.assertEqual([r.label for r in res.failures], ["tools/other/b.exe"])

    def test_a_broken_signature_on_a_third_party_file_is_not_vendor_signed(self):
        files = [self.add("tools/x/y.dll")]
        res = sa.audit(files, self.sigs({"tools/x/y.dll": sa.Sig("HashMismatch", "CN=Vendor")}), [], ours=set())
        self.assertFalse(res.ok)

    def test_unused_allowlist_entries_are_reported(self):
        files = [self.add("trigami.exe")]
        allow = [sa.Allow("tools/gone.exe", "0" * 64, "v", "w")]
        res = sa.audit(files, self.sigs({"trigami.exe": sa.Sig("Valid", OURS)}), allow, ours={"trigami.exe"})
        self.assertEqual(res.unused_allowlist, ["tools/gone.exe"])

    def test_the_report_lists_failures_first_and_the_counts(self):
        files = [self.add("trigami.exe"), self.add("tools/a.exe")]
        sigs = self.sigs({"trigami.exe": sa.Sig("Valid", OURS), "tools/a.exe": sa.Sig("NotSigned")})
        text = sa.format_report(sa.audit(files, sigs, [], ours={"trigami.exe"}))
        self.assertTrue(text.startswith("Signature audit: FAIL"))
        self.assertLess(text.index("tools/a.exe"), text.index("trigami.exe  "))
        self.assertIn("FAILED: 1", text)


class ReadingTests(Fixture):
    def test_common_name_handles_quoted_commas(self):
        self.assertEqual(sa.common_name(OURS), "G3NO SYSTEMS, LLC")
        self.assertEqual(sa.common_name("CN=Johannes Schindelin, O=x"), "Johannes Schindelin")
        self.assertEqual(sa.common_name(""), "")

    def test_read_signatures_parses_the_runner_output_and_sends_one_command(self):
        a, b = self.add("a.exe")[1], self.add("b.dll")[1]
        seen = []

        def runner(argv):
            seen.append(argv)
            return 0, json.dumps([{"Path": str(a), "Status": "Valid", "Subject": OURS},
                                  {"Path": str(b), "Status": "NotSigned", "Subject": ""}])

        sigs = sa.read_signatures([a, b], runner)
        self.assertEqual(len(seen), 1)
        self.assertEqual(sigs[os.path.normcase(str(a))].status, "Valid")
        self.assertEqual(sigs[os.path.normcase(str(b))], sa.Sig("NotSigned", ""))
        self.assertIn("-File", seen[0])

    def test_a_single_object_result_and_a_failing_runner(self):
        a = self.add("a.exe")[1]
        one = sa.read_signatures([a], lambda argv: (0, json.dumps({"Path": str(a), "Status": "Valid", "Subject": ""})))
        self.assertEqual(len(one), 1)
        with self.assertRaises(RuntimeError):
            sa.read_signatures([a], lambda argv: (1, ""))

    def test_collect_finds_program_files_by_extension_and_header(self):
        (self.dir / "bin").mkdir()
        (self.dir / "bin" / "a.exe").write_bytes(b"MZ")
        (self.dir / "bin" / "lib.DLL").write_bytes(b"x")
        (self.dir / "bin" / "noext").write_bytes(b"MZ\x90")
        (self.dir / "bin" / "notes.txt").write_bytes(b"hello")
        got = [l for l, _ in sa.collect(self.dir / "bin", "tools/x")]
        self.assertEqual(got, ["tools/x/a.exe", "tools/x/lib.DLL", "tools/x/noext"])

    def test_run_audit_end_to_end_with_a_fake_runner(self):
        exe = self.add("trigami.exe")
        rg = self.add("tools/ripgrep/rg.exe", b"MZ-rg")
        allow = self.dir / "allow.json"
        allow.write_text(json.dumps({"entries": [{"path": "tools/ripgrep/rg.exe", "sha256": self.sha(b"MZ-rg"),
                                                  "vendor": "ripgrep", "why": "unsigned upstream"}]}), encoding="utf-8")

        def runner(argv):
            return 0, json.dumps([{"Path": str(exe[1]), "Status": "Valid", "Subject": OURS},
                                  {"Path": str(rg[1]), "Status": "NotSigned", "Subject": ""}])

        res = sa.run_audit([exe, rg], {"trigami.exe"}, allowlist_path=allow, runner=runner)
        self.assertTrue(res.ok)
        self.assertEqual(res.counts()["allowlisted"], 1)


class CommittedAllowlistTests(unittest.TestCase):
    def test_the_committed_allowlist_is_well_formed_and_pins_real_hashes(self):
        entries = sa.load_allowlist()
        self.assertGreater(len(entries), 0)
        paths = [e.path for e in entries]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertIn("tools/ripgrep/rg.exe", paths)
        for e in entries:
            self.assertRegex(e.sha256, r"^[0-9a-f]{64}$")
            self.assertTrue(e.path.startswith(("tools/mingit/", "tools/ripgrep/")))

    def test_the_build_audits_the_exe_the_installer_and_the_bundled_tools(self):
        spec = importlib.util.spec_from_file_location("trigami_build3", ROOT / "packaging" / "build.py")
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "mingit" / "cmd").mkdir(parents=True)
            (d / "mingit" / "cmd" / "git.exe").write_bytes(b"MZ")
            (d / "ripgrep").mkdir()
            (d / "ripgrep" / "rg.exe").write_bytes(b"MZ")
            files, ours = build.shipped_files(Path("dist/trigami.exe"), Path("dist/Trigami-Setup-1.exe"), d)
            labels = [l for l, _ in files]
            self.assertEqual(ours, {"trigami.exe", "Trigami-Setup-1.exe"})
            self.assertIn("tools/mingit/cmd/git.exe", labels)
            self.assertIn("tools/ripgrep/rg.exe", labels)
            only_exe, ours2 = build.shipped_files(Path("dist/trigami.exe"), None, None)
            self.assertEqual([l for l, _ in only_exe], ["trigami.exe"])


if __name__ == "__main__":
    unittest.main()
