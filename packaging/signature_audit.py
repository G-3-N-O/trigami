"""Signature audit for the shipped files (build 38a). Called by packaging/build.py after signing; docs/PACKAGING.md.

Every program file the installer ships (trigami.exe, the installer itself, and every .exe/.dll and other PE file
under the bundled tools) must be one of:

  * ours: validly Authenticode-signed by our certificate (the expected signer is TRIGAMI_SIGN_EXPECT_SUBJECT, or
    the signer found on trigami.exe itself, so every file of ours must match the one certificate);
  * a third party's, validly signed by that vendor (any valid signature, shown in the table);
  * a third party's, unsigned, but listed by path pattern AND SHA-256 in the reviewed, committed allowlist
    `packaging/signature_allowlist.json`. A listed path whose bytes changed fails: the allowlist pins exact files.

Anything else fails the build. Signatures are read with PowerShell's Get-AuthenticodeSignature through an
injectable `runner`, so the logic is unit tested with fakes. The uninstaller is embedded in the installer and signed
by Inno Setup (`SignedUninstaller=yes`); it is not a separate file in the build output, so it is not audited here.

CLI:  python packaging/signature_audit.py --check <tools-root> [--expect-subject "G3NO SYSTEMS, LLC"]
      python packaging/signature_audit.py --generate-allowlist [<tools-root>]   (draft; review the diff)
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ALLOWLIST = HERE / "signature_allowlist.json"
PE_EXTENSIONS = frozenset({".exe", ".dll", ".sys", ".ocx", ".pyd", ".cpl", ".scr", ".efi", ".msi"})
SIGNED = "Valid"
NOT_SIGNED = "NotSigned"


# ---- finding the files ----------------------------------------------------------------------------------------------

def is_pe(path: Path) -> bool:
    """A program file: by extension, or by the 'MZ' header for files named anything else."""
    if path.suffix.lower() in PE_EXTENSIONS:
        return True
    try:
        with path.open("rb") as f:
            return f.read(2) == b"MZ"
    except OSError:
        return False


def collect(root: Path, prefix: str = "") -> list[tuple[str, Path]]:
    """(label, path) for every program file under `root`; the label is the POSIX path under `prefix`
    (for example `tools/mingit/cmd/git.exe`)."""
    root = Path(root)
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and is_pe(p):
            out.append(((prefix.rstrip("/") + "/" if prefix else "") + p.relative_to(root).as_posix(), p))
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---- reading signatures ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Sig:
    status: str          # Get-AuthenticodeSignature Status: Valid, NotSigned, HashMismatch, NotTrusted, ...
    subject: str = ""    # the certificate subject, e.g. CN="G3NO SYSTEMS, LLC", O=...


_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$rows = foreach ($p in [System.IO.File]::ReadAllLines($args[0], [System.Text.Encoding]::UTF8)) {
  if ($p -eq '') { continue }
  $s = Get-AuthenticodeSignature -LiteralPath $p
  $sub = ''
  if ($s.SignerCertificate) { $sub = $s.SignerCertificate.Subject }
  [pscustomobject]@{ Path = $p; Status = $s.Status.ToString(); Subject = $sub }
}
ConvertTo-Json -InputObject @($rows) -Compress
"""


def default_runner(argv: list[str]) -> tuple[int, str]:
    """Run a command and return (exit code, stdout). PSModulePath is dropped: a PowerShell 7 parent leaves a module
    path that Windows PowerShell 5.1 cannot load Microsoft.PowerShell.Security from."""
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    proc = subprocess.run(argv, capture_output=True, env=env, timeout=1800)
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def powershell_exe(env: dict | None = None) -> str:
    env = os.environ if env is None else env
    root = env.get("SystemRoot") or env.get("SYSTEMROOT") or r"C:\Windows"
    return str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def read_signatures(paths: list[Path], runner=default_runner) -> dict[str, Sig]:
    """Signature of each file, keyed by os.path.normcase of the path. One PowerShell run for the whole list."""
    if not paths:
        return {}
    tmp = Path(tempfile.mkdtemp(prefix="trigami-sigaudit-"))
    try:
        lst = tmp / "files.txt"
        lst.write_text("\n".join(str(p) for p in paths) + "\n", encoding="utf-8")
        script = tmp / "audit.ps1"
        script.write_text(_PS_SCRIPT, encoding="utf-8")
        code, out = runner([powershell_exe(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(script), str(lst)])
    finally:
        for f in tmp.glob("*"):
            f.unlink(missing_ok=True)
        tmp.rmdir()
    if code != 0:
        raise RuntimeError("reading signatures failed (exit %s)" % code)
    data = json.loads(out.strip() or "[]")
    if isinstance(data, dict):
        data = [data]
    return {os.path.normcase(r["Path"]): Sig(r.get("Status", ""), r.get("Subject") or "") for r in data}


def common_name(subject: str) -> str:
    """The CN of a certificate subject: `CN="G3NO SYSTEMS, LLC", O=...` -> `G3NO SYSTEMS, LLC`."""
    m = re.search(r'(?:^|,\s*)CN=("(?:[^"]|"")*"|[^,]*)', subject or "")
    if not m:
        return ""
    v = m.group(1).strip()
    return v[1:-1].replace('""', '"') if v.startswith('"') else v


# ---- the allowlist --------------------------------------------------------------------------------------------------

@dataclass
class Allow:
    path: str      # fnmatch pattern on the label, case-insensitive
    sha256: str
    vendor: str
    why: str


def load_allowlist(path: Path = ALLOWLIST) -> list[Allow]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out = []
    for e in data.get("entries", []):
        for key in ("path", "sha256", "vendor", "why"):
            if not e.get(key):
                raise ValueError("allowlist entry without %r: %r" % (key, e))
        out.append(Allow(e["path"], e["sha256"].lower(), e["vendor"], e["why"]))
    return out


def _matches(pattern: str, label: str) -> bool:
    return fnmatch.fnmatchcase(label.lower(), pattern.lower())


# ---- the verdict ----------------------------------------------------------------------------------------------------

@dataclass
class Row:
    label: str
    status: str
    signer: str        # CN of the signer, or '' when unsigned
    verdict: str       # "ours", "vendor", "allowlisted", "unsigned (dev build)" or "FAIL"
    sha256: str
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.verdict != "FAIL"


@dataclass
class Result:
    rows: list[Row] = field(default_factory=list)
    expected_signer: str = ""
    unused_allowlist: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.rows)

    @property
    def failures(self) -> list[Row]:
        return [r for r in self.rows if not r.ok]

    def counts(self) -> dict:
        c = {"files": len(self.rows), "ours": 0, "vendor": 0, "allowlisted": 0, "unsigned_dev": 0, "failed": 0}
        for r in self.rows:
            if r.verdict == "ours":
                c["ours"] += 1
            elif r.verdict == "vendor":
                c["vendor"] += 1
            elif r.verdict == "allowlisted":
                c["allowlisted"] += 1
            elif r.verdict.startswith("unsigned"):
                c["unsigned_dev"] += 1
            else:
                c["failed"] += 1
        return c


def audit(files: list[tuple[str, Path]], sigs: dict[str, Sig], allowlist: list[Allow], *, ours: set[str],
          expected_signer: str = "", allow_unsigned_ours: bool = False, hashes: dict[str, str] | None = None) -> Result:
    """Judge every file. `files` is [(label, path)], `ours` the labels that are our own files, `expected_signer` the
    CN our files must carry (when empty it is taken from the first of our files that is validly signed). With
    `allow_unsigned_ours` (a development build with no certificate configured) our unsigned files are reported but
    do not fail; third-party files are judged the same way in every build."""
    res = Result()
    if not expected_signer:
        for label, p in files:
            s = sigs.get(os.path.normcase(str(p)))
            if label in ours and s and s.status == SIGNED:
                expected_signer = common_name(s.subject)
                break
    res.expected_signer = expected_signer
    used: set[int] = set()
    for label, p in files:
        s = sigs.get(os.path.normcase(str(p))) or Sig("Unknown")
        sha = (hashes or {}).get(label) or sha256_file(p)
        signer = common_name(s.subject)
        if label in ours:
            if s.status == SIGNED:
                if expected_signer and signer.lower() != expected_signer.lower():
                    res.rows.append(Row(label, s.status, signer, "FAIL", sha,
                                        "signed by %r, expected %r" % (signer, expected_signer)))
                else:
                    res.rows.append(Row(label, s.status, signer, "ours", sha))
            elif allow_unsigned_ours and s.status == NOT_SIGNED:
                res.rows.append(Row(label, s.status, "", "unsigned (dev build)", sha, "no certificate configured"))
            else:
                res.rows.append(Row(label, s.status, signer, "FAIL", sha, "our file is not validly signed (%s)" % s.status))
            continue
        if s.status == SIGNED:
            res.rows.append(Row(label, s.status, signer, "vendor", sha))
            continue
        hits = [(i, a) for i, a in enumerate(allowlist) if _matches(a.path, label)]
        exact = [(i, a) for i, a in hits if a.sha256 == sha.lower()]
        if exact:
            i, a = exact[0]
            used.add(i)
            res.rows.append(Row(label, s.status, signer, "allowlisted", sha, "%s: %s" % (a.vendor, a.why)))
        elif hits:
            used.update(i for i, _ in hits)
            res.rows.append(Row(label, s.status, signer, "FAIL", sha,
                                "listed in the allowlist but the SHA-256 changed (the file is not the reviewed one)"))
        else:
            res.rows.append(Row(label, s.status, signer, "FAIL", sha,
                                "%s and not in the allowlist" % ("unsigned" if s.status == NOT_SIGNED else "signature " + s.status)))
    res.unused_allowlist = [a.path for i, a in enumerate(allowlist) if i not in used]
    return res


def format_report(res: Result, *, title: str = "Signature audit") -> str:
    """The table written to the build log and dist/SIGNATURE-AUDIT.txt (failures first)."""
    c = res.counts()
    lines = ["%s: %s" % (title, "PASS" if res.ok else "FAIL"),
             "expected signer of our files: %s" % (res.expected_signer or "(none; development build)"),
             "files: %(files)d  ours: %(ours)d  vendor-signed: %(vendor)d  allowlisted: %(allowlisted)d  "
             "unsigned-dev: %(unsigned_dev)d  FAILED: %(failed)d" % c, ""]
    width = max([len(r.label) for r in res.rows] + [4])
    lines.append("%-*s  %-12s  %-11s  %-34s  %s" % (width, "file", "status", "verdict", "signed by", "sha256"))
    for r in sorted(res.rows, key=lambda r: (r.ok, r.label)):
        lines.append("%-*s  %-12s  %-11s  %-34s  %s%s" % (width, r.label, r.status, r.verdict, r.signer[:34],
                                                         r.sha256[:12], ("  <- " + r.detail) if r.detail else ""))
    if res.unused_allowlist:
        lines += ["", "allowlist entries that matched no shipped file (remove them if the tool changed): "
                  + ", ".join(res.unused_allowlist[:20]) + (" ..." if len(res.unused_allowlist) > 20 else "")]
    return "\n".join(lines) + "\n"


def run_audit(files: list[tuple[str, Path]], ours: set[str], *, allowlist_path: Path = ALLOWLIST, expected_signer: str = "",
              allow_unsigned_ours: bool = False, runner=default_runner) -> Result:
    sigs = read_signatures([p for _, p in files], runner)
    return audit(files, sigs, load_allowlist(allowlist_path), ours=ours, expected_signer=expected_signer,
                 allow_unsigned_ours=allow_unsigned_ours)


# ---- the allowlist draft --------------------------------------------------------------------------------------------

VENDORS = {"tools/mingit/": ("Git for Windows project", "unsigned file of the pinned MinGit release"),
           "tools/ripgrep/": ("ripgrep (BurntSushi)", "ripgrep publishes rg.exe unsigned; pinned release")}


def generate_allowlist(files: list[tuple[str, Path]], sigs: dict[str, Sig], notes: dict | None = None) -> dict:
    """A draft allowlist from the files that are not validly signed. REVIEW the result before committing it."""
    entries = []
    for label, p in files:
        s = sigs.get(os.path.normcase(str(p))) or Sig("Unknown")
        if s.status == SIGNED:
            continue
        vendor, why = next((v for k, v in VENDORS.items() if label.startswith(k)), ("unknown", "unsigned"))
        entries.append({"path": label, "sha256": sha256_file(p), "vendor": vendor, "why": why})
    return {"version": 1,
            "comment": "Third-party files that ship unsigned, pinned by exact path and SHA-256. A changed file fails the "
                       "build. Regenerate with `python packaging/signature_audit.py --generate-allowlist` when a "
                       "bundled tool's pin changes, and review the diff.",
            "pinned": notes or {}, "entries": entries}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Audit Authenticode signatures of bundled third-party files.")
    ap.add_argument("--check", metavar="TOOLS_ROOT", help="audit the files under this folder as tools/<name>/... (third-party rules)")
    ap.add_argument("--generate-allowlist", nargs="?", const="", metavar="TOOLS_ROOT",
                    help="write a draft signature_allowlist.json from packaging/tools/bundled (or TOOLS_ROOT)")
    ap.add_argument("--expect-subject", default=os.environ.get("TRIGAMI_SIGN_EXPECT_SUBJECT", ""))
    args = ap.parse_args(argv)
    if args.generate_allowlist is not None:
        sys.path.insert(0, str(HERE))
        import bundled_tools
        root = Path(args.generate_allowlist) if args.generate_allowlist else bundled_tools.BUNDLED_DIR
        files = []
        for pin in bundled_tools.PINS:
            files += collect(root / pin["name"], "tools/" + pin["name"])
        sigs = read_signatures([p for _, p in files])
        data = generate_allowlist(files, sigs, {p["name"]: {"version": p["version"], "sha256": p["sha256"]}
                                                for p in bundled_tools.PINS})
        ALLOWLIST.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print("wrote %s: %d entries" % (ALLOWLIST, len(data["entries"])))
        return 0
    if args.check:
        files = collect(Path(args.check), "tools")
        res = run_audit(files, set(), expected_signer=args.expect_subject)
        print(format_report(res))
        return 0 if res.ok else 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
